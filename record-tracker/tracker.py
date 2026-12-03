"""Sessions: one per load of a record into Marva, and what is gathered around it.

  load      (LOAD_FROM_LCCN)      -> read the record's MARC from FOLIO: the "before"
  post      (util /publish)       -> keep the BIBFRAME that was posted and its MARC conversion
  follow-up (an hour after that)  -> read the MARC from FOLIO again: what the record became
                                     once it was imported and anyone touched it there

The records themselves are gzipped files under the data directory; a session's document in
Mongo says which files it has and what was learned at each step. The FOLIO reads are jobs
kept in that document, so a restart loses nothing that was waiting.
"""
import gzip
import hashlib
import json
import os
import sys
import threading
import time
import traceback
import zlib
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from dateutil import parser as dateparser
from pymongo import ASCENDING, DESCENDING, ReturnDocument

import bf
import settings

# the events util-service forwards (POST /events in util, logEvent in the editor)
LOAD_EVENTS = ("LOAD_FROM_LCCN", "LOAD_FROM_COPYCAT", "CREATED_RECORD")
BEFORE_EVENT = "LOAD_FROM_LCCN"      # the only load of a record that is already in FOLIO
LCAP_EVENT = "CLICKED_OPEN_LCAP"     # "Open in LCAP" after a post: the import follows it


def utcnow():
    return datetime.now(timezone.utc)


def aware(value):
    """A datetime with a timezone, or None, from what Mongo hands back (no timezone, UTC) or
    what FOLIO sends: an ISO string from most endpoints, epoch milliseconds from the source
    record stream."""
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("-").isdigit():
            value = int(text)
        else:
            try:
                value = dateparser.parse(text)
            except (ValueError, OverflowError):
                return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000 if abs(value) > 1e11 else value, timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def parse_eid(raw):
    """'e1772907836100' or 1772907836100 -> 1772907836100 (as util-service's event log has it)."""
    if raw is None:
        return None
    text = str(raw).strip().lstrip("eE")
    return int(text) if text.isdigit() else None


def sampled(eid):
    if settings.SAMPLE_PERCENT >= 100:
        return True
    return zlib.crc32(str(eid).encode()) % 10000 < settings.SAMPLE_PERCENT * 100


def snapshot_meta(snapshot):
    """What a FOLIO read says about the record, for the session document."""
    instance = snapshot.get("instance") or {}
    source = snapshot.get("sourceRecord") or {}
    content = (source.get("parsedRecord") or {}).get("content")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            pass
    sha = None
    if content is not None:
        sha = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":"),
                                        ensure_ascii=False).encode()).hexdigest()
    instance_meta = instance.get("metadata") or {}
    source_meta = source.get("metadata") or {}
    return {
        "instanceId": instance.get("id"),
        # FOLIO counts the instance's version up on every change to it
        "instanceVersion": instance.get("_version"),
        "instanceUpdatedDate": aware(instance_meta.get("updatedDate")),
        "srsId": source.get("recordId") or source.get("id"),
        "srsEndpoint": snapshot.get("sourceRecordEndpoint"),
        # the data import job that wrote this version of the MARC
        "srsSnapshotId": source.get("snapshotId"),
        # only some FOLIO endpoints say which generation a source record is
        "generation": source.get("generation"),
        "updatedDate": aware(source_meta.get("updatedDate")) or aware(instance_meta.get("updatedDate")),
        "updatedByUserId": source_meta.get("updatedByUserId") or instance_meta.get("updatedByUserId"),
        "hasMarc": content is not None,
        "marcSha256": sha,
    }


class Tracker:
    def __init__(self, collection, folio, converter, data_dir=None, now=utcnow):
        self.sessions = collection
        self.folio = folio
        self.converter = converter
        self.data_dir = data_dir or settings.DATA_DIR
        self.now = now
        self._wake = threading.Semaphore(0)
        self._stop = threading.Event()
        self._last_requeue = 0.0

    def ensure_indexes(self):
        self.sessions.create_index([("eId", ASCENDING), ("createdAt", DESCENDING)], name="eid_created")
        self.sessions.create_index([("hrid", ASCENDING)], name="hrid")
        self.sessions.create_index([("before.status", ASCENDING), ("before.nextAt", ASCENDING)], name="before_job")
        self.sessions.create_index([("followUp.status", ASCENDING), ("followUp.dueAt", ASCENDING)], name="followup_job")

    # ---- files ------------------------------------------------------------------------------
    def write(self, session, name, data):
        """Gzip one record into the session's directory; -> its path under the data directory."""
        rel = os.path.join(session["dir"], name + ".gz")
        path = os.path.join(self.data_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(gzip.compress(data, mtime=0))
        os.replace(tmp, path)
        return rel

    def write_snapshot(self, session, name, snapshot):
        return self.write(session, name, json.dumps(snapshot, ensure_ascii=False, indent=1).encode())

    # ---- sessions ---------------------------------------------------------------------------
    def latest(self, eid):
        return self.sessions.find_one({"eId": eid}, sort=[("createdAt", DESCENDING)])

    def _new_session(self, eid, origin, hrid=None, lccn=None, user=None, region=None, loaded=False):
        now = self.now()
        oid = ObjectId()
        return {
            "_id": oid,
            "eId": eid,
            "hrid": hrid,
            "lccn": lccn,
            "user": user,
            "region": region,
            "origin": origin,
            "createdAt": now,
            "loadedAt": now if loaded else None,
            "dir": f"{now:%Y/%m/%d}/e{eid}-{oid}",
            "before": {"status": "none"},
            "posts": [],
            "lcapClicks": [],
            "checks": [],
            "followUp": {"status": "none"},
        }

    def handle_event(self, event):
        """A load or an "Open in LCAP" click, as util-service logged it."""
        etype = event.get("eventType")
        if etype not in LOAD_EVENTS and etype != LCAP_EVENT:
            return {"status": "ignored", "reason": f"event type {etype!r} is not tracked"}
        eid = parse_eid(event.get("eId"))
        if eid is None:
            return {"status": "ignored", "reason": "no eId"}
        if not sampled(eid):
            return {"status": "ignored", "reason": "not in the sample"}

        if etype == LCAP_EVENT:
            return self._lcap_click(eid)

        # every load starts a new session, also of a record that was loaded before
        lccn = event.get("lccn")
        session = self._new_session(eid, etype, hrid=bf.hrid_from(event.get("instanceId")),
                                    lccn=str(lccn).strip() if lccn not in (None, "") else None,
                                    user=event.get("username"), region=event.get("region"), loaded=True)
        if etype == BEFORE_EVENT and session["hrid"]:
            session["before"] = {"status": "pending", "attempts": 0, "nextAt": session["createdAt"]}
        else:
            session["before"] = {"status": "none", "reason": "no HRID in the load event" if etype == BEFORE_EVENT
                                 else "the record was not loaded from FOLIO"}
        self.sessions.insert_one(session)
        self._wake.release()
        return {"status": "tracked", "session": str(session["_id"]), "before": session["before"]["status"]}

    def _lcap_click(self, eid):
        session = self.latest(eid)
        if session is None or not session.get("posts"):
            return {"status": "ignored", "reason": "no tracked post for this eId"}
        now = self.now()
        self.sessions.update_one({"_id": session["_id"]}, {"$push": {"lcapClicks": now}})
        # the import into FOLIO comes after this click, so the wait starts over from here
        moved = self.sessions.update_one(
            {"_id": session["_id"], "followUp.status": "pending", "followUp.attempts": 0},
            {"$set": {"followUp.dueAt": now + timedelta(minutes=settings.FOLLOWUP_MINUTES)}})
        return {"status": "tracked", "session": str(session["_id"]), "followUpMoved": bool(moved.modified_count)}

    def handle_publish(self, payload):
        """A record util-service has just posted: keep the BIBFRAME and its MARC, and line up
        the read of FOLIO that follows."""
        rdfxml = payload.get("rdfxml")
        if not rdfxml or not isinstance(rdfxml, str):
            raise ValueError("give the posted record as \"rdfxml\"")
        ids = bf.identifiers(rdfxml)
        eid = parse_eid(payload.get("eId") if payload.get("eId") is not None else payload.get("eid"))
        if eid is None:
            eid = parse_eid(ids["eId"])
        if eid is None:
            raise ValueError("no eId, neither in the request nor in the record")
        if ids["instanceUri"] is None:
            return {"status": "ignored", "reason": "the record has no bf:Instance"}
        if not sampled(eid):
            return {"status": "ignored", "reason": "not in the sample"}

        session = self.latest(eid)
        if session is None:
            # posted without a load we saw (the tracker was off, or the record was reopened from
            # the saved ones): there is no "before", the post and the follow-up are still worth having
            session = self._new_session(eid, "PUBLISH", hrid=ids["hrid"], lccn=ids["lccn"],
                                        user=payload.get("username"), region=payload.get("region"))
            session["before"] = {"status": "none", "reason": "no load was tracked for this eId"}
            self.sessions.insert_one(session)

        now = self.now()
        n = len(session.get("posts") or []) + 1
        hrid = ids["hrid"] or session.get("hrid")
        post = {
            "n": n,
            "postedAt": now,
            "user": payload.get("username"),
            "hrid": hrid,
            "lccn": ids["lccn"],
            "folioInstanceId": ids["folioInstanceId"],
            "bf": self.write(session, f"post-{n}.bf.xml", rdfxml.encode("utf-8")),
            "marc": None,
        }
        try:
            marcxml, version = self.converter.convert(rdfxml)
            post["marc"] = self.write(session, f"post-{n}.marc.xml", marcxml)
            post["bf2marc"] = version
        except bf.ConversionError as e:
            post["marcError"] = str(e)

        if hrid:
            follow_up = {"status": "pending", "attempts": 0, "post": n,
                         "dueAt": now + timedelta(minutes=settings.FOLLOWUP_MINUTES)}
        else:
            follow_up = {"status": "skipped", "post": n, "reason": "the posted record has no HRID to find it in FOLIO by"}
        update = {"$push": {"posts": post}, "$set": {"followUp": follow_up}}
        if not session.get("hrid") and hrid:
            update["$set"]["hrid"] = hrid
        if not session.get("lccn") and ids["lccn"]:
            update["$set"]["lccn"] = ids["lccn"]
        self.sessions.update_one({"_id": session["_id"]}, update)
        return {"status": "tracked", "session": str(session["_id"]), "post": n, "hrid": hrid,
                "marc": post["marc"] is not None, "followUp": follow_up["status"]}

    # ---- jobs -------------------------------------------------------------------------------
    def _claim(self, job, due_field):
        now = self.now()
        return self.sessions.find_one_and_update(
            {f"{job}.status": "pending", f"{job}.{due_field}": {"$lte": now}},
            {"$set": {f"{job}.status": "running", f"{job}.startedAt": now}},
            sort=[(f"{job}.{due_field}", ASCENDING)], return_document=ReturnDocument.AFTER)

    def _requeue_stale(self):
        cutoff = self.now() - timedelta(seconds=settings.STALE_SECONDS)
        for job in ("before", "followUp"):
            self.sessions.update_many({f"{job}.status": "running", f"{job}.startedAt": {"$lt": cutoff}},
                                      {"$set": {f"{job}.status": "pending"}})

    def run_one(self):
        """Do one waiting FOLIO read, a "before" first (it has to beat the edit). -> did one."""
        if time.monotonic() - self._last_requeue > 60:
            self._last_requeue = time.monotonic()
            self._requeue_stale()
        session = self._claim("before", "nextAt")
        if session is not None:
            self._do_before(session)
            return True
        session = self._claim("followUp", "dueAt")
        if session is not None:
            self._do_follow_up(session)
            return True
        return False

    def run_due(self):
        count = 0
        while self.run_one():
            count += 1
        return count

    def _do_before(self, session):
        now = self.now()
        attempts = (session["before"].get("attempts") or 0) + 1
        try:
            snapshot = self.folio.fetch(session["hrid"])
            if snapshot is None:
                before = {"status": "not_found", "attempts": attempts, "fetchedAt": now}
            else:
                before = {"status": "ok", "attempts": attempts, "fetchedAt": now,
                          "file": self.write_snapshot(session, "before.folio.json", snapshot),
                          **snapshot_meta(snapshot)}
        except Exception as e:
            message = str(e) or type(e).__name__
            if attempts < settings.BEFORE_ATTEMPTS:
                before = {"status": "pending", "attempts": attempts, "message": message,
                          "nextAt": now + timedelta(seconds=settings.BEFORE_RETRY_SECONDS)}
            else:
                before = {"status": "error", "attempts": attempts, "message": message}
            self.sessions.update_one({"_id": session["_id"]}, {"$set": {"before": before}})
            log(f"before eId={session['eId']} hrid={session['hrid']}: attempt {attempts} failed"
                f"{', will retry' if before['status'] == 'pending' else ', gave up'}: {message}")
            return
        # a read that only got through after the record was posted may not be a "before" any more
        current = self.sessions.find_one({"_id": session["_id"]}, {"posts": 1}) or {}
        if current.get("posts"):
            before["fetchedAfterPost"] = True
        self.sessions.update_one({"_id": session["_id"]}, {"$set": {"before": before}})
        log(f"before eId={session['eId']} hrid={session['hrid']}: {before['status']}"
            + (" (read after the post)" if before.get("fetchedAfterPost") else ""))

    @staticmethod
    def _landed(session, post, meta):
        """Has FOLIO's record changed since the post? (The import is done by hand, so an hour
        on it may not have happened yet.)"""
        updated, posted = aware(meta.get("updatedDate")), aware(post.get("postedAt"))
        if updated is not None and posted is not None:
            return updated > posted
        before_sha = (session.get("before") or {}).get("marcSha256")
        if before_sha:
            return meta.get("marcSha256") != before_sha
        return True

    def _do_follow_up(self, session):
        now = self.now()
        follow_up = session["followUp"]
        attempts = (follow_up.get("attempts") or 0) + 1
        posts = session.get("posts") or []
        post = posts[-1] if posts else {}
        hrid = post.get("hrid") or session.get("hrid")
        check = {"at": now, "attempt": attempts, "post": post.get("n")}
        try:
            snapshot = self.folio.fetch(hrid)
            if snapshot is None:
                outcome = "not_found"
                check.update(status="not_found")
            else:
                meta = snapshot_meta(snapshot)
                landed = self._landed(session, post, meta)
                before_sha = (session.get("before") or {}).get("marcSha256")
                same = {"marcSameAsBefore": meta["marcSha256"] == before_sha} if before_sha and meta["marcSha256"] else {}
                # the same MARC as the last look is not written out twice
                previous = next((c for c in reversed(session.get("checks") or [])
                                 if c.get("file") and c.get("marcSha256") == meta["marcSha256"]
                                 and c.get("instanceVersion") == meta["instanceVersion"]), None)
                file = previous["file"] if previous else self.write_snapshot(
                    session, f"after-{attempts}.folio.json", snapshot)
                outcome = "done" if landed else "not_landed"
                check.update(status="ok", landed=landed, file=file, **same, **meta)
        except Exception as e:
            outcome = "error"
            check.update(status="error", message=str(e) or type(e).__name__)

        final = outcome == "done" or attempts >= settings.FOLLOWUP_ATTEMPTS
        new_state = {"status": outcome if final else "pending", "attempts": attempts, "post": post.get("n"),
                     "lastOutcome": outcome}
        if final:
            new_state["finishedAt"] = now
        else:
            new_state["dueAt"] = now + timedelta(minutes=settings.FOLLOWUP_MINUTES)
        update = {"$push": {"checks": check}}
        # a post that came in while FOLIO was being read set its own follow-up: leave that one be
        result = self.sessions.update_one(
            {"_id": session["_id"], "followUp.status": "running", "followUp.post": follow_up.get("post")},
            {**update, "$set": {"followUp": new_state}})
        if not result.modified_count:
            self.sessions.update_one({"_id": session["_id"]}, update)
        said = {"done": "FOLIO changed after the post", "not_landed": "FOLIO has not changed since the post",
                "not_found": "not in FOLIO", "error": f"failed: {check.get('message')}"}[outcome]
        log(f"follow-up eId={session['eId']} hrid={hrid} look {attempts} of {settings.FOLLOWUP_ATTEMPTS}: {said}"
            + ("" if final else f", looking again in {settings.FOLLOWUP_MINUTES:g} min"))

    # ---- the workers ------------------------------------------------------------------------
    def _work(self):
        while not self._stop.is_set():
            try:
                did = self.run_one()
            except Exception:
                traceback.print_exc()
                did = False
                self._stop.wait(5)
            if not did:
                self._wake.acquire(timeout=settings.POLL_SECONDS)

    def start(self):
        for i in range(settings.WORKERS):
            threading.Thread(target=self._work, name=f"folio-{i}", daemon=True).start()

    def stop(self):
        self._stop.set()
        for _ in range(settings.WORKERS):
            self._wake.release()

    # ---- looking in ---------------------------------------------------------------------------
    def counts(self):
        def n(query):
            return self.sessions.count_documents(query)
        return {
            "sessions": n({}),
            "posted": n({"posts.0": {"$exists": True}}),
            "beforeWaiting": n({"before.status": {"$in": ["pending", "running"]}}),
            "followUpWaiting": n({"followUp.status": {"$in": ["pending", "running"]}}),
            "followUpDone": n({"followUp.status": "done"}),
            "followUpNotLanded": n({"followUp.status": "not_landed"}),
        }

    def recent(self, eid=None, hrid=None, limit=20):
        query = {}
        if eid is not None:
            query["eId"] = eid
        if hrid:
            query["hrid"] = hrid
        return list(self.sessions.find(query, sort=[("createdAt", DESCENDING)], limit=max(1, min(limit, 200))))


def log(message):
    sys.stderr.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")
    sys.stderr.flush()

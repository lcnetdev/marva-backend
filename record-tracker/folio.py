"""Read one bib record out of production FOLIO: the instance, and its MARC source record.

Read only. Two GETs, the ones foliar makes:
  1. /instance-storage/instances?query=hrid=="…"      -> the instance (UUID, version, dates)
  2. /source-storage/stream/source-records?instanceId= -> the MARC, as JSON in parsedRecord.content

To try the connection by hand, with any HRID that is in FOLIO:
    docker exec record-tracker python folio.py 23841762 [--full]
which is GET /folio/test?hrid=23841762 on the service (see diagnose below).
"""
import json
import sys
import threading
import time
from datetime import datetime, timezone

import settings


class FolioError(Exception):
    pass


# the stream endpoint is the one foliar uses; the plain one answers the same question as a
# collection and is tried when the stream gives nothing usable
SOURCE_RECORD_PATHS = (
    ("/source-storage/stream/source-records", None),
    ("/source-storage/source-records", "sourceRecords"),
)


def _records(response):
    """folio_get hands back a dict (one record), a list, or None; make it a list of records."""
    if isinstance(response, dict):
        if isinstance(response.get("sourceRecords"), list):
            return response["sourceRecords"]
        return [response] if response.get("parsedRecord") or response.get("recordId") else []
    if isinstance(response, list):
        return [r for r in response if isinstance(r, dict)]
    return []


def pick_source_record(records):
    """The current MARC bib record of an instance. FOLIO sends one; should there be more, a
    deleted one comes last, and where the state and generation are given (not every endpoint
    gives them) ACTUAL and the highest generation come first."""
    if not records:
        return None
    return sorted(records, key=lambda r: (not r.get("deleted"), r.get("state") in (None, "ACTUAL"),
                                          r.get("generation") or 0))[-1]


def new_client():
    """A FolioClient; it logs in as it is made."""
    if not Folio.configured():
        raise FolioError("FOLIO_PRODUCTION_URL / _TENANT / _USERNAME / _PASSWORD are not all set")
    from folioclient import FolioClient
    return FolioClient(settings.FOLIO_URL, settings.FOLIO_TENANT, settings.FOLIO_USERNAME,
                       settings.FOLIO_PASSWORD, timeout=settings.FOLIO_TIMEOUT)


def get_instances(client, hrid):
    return client.folio_get("/instance-storage/instances", "instances",
                            query_params={"query": f'hrid=="{hrid}"', "limit": 2}) or []


def get_source_records(client, path, instance_id):
    return _records(client.folio_get(path, query_params={
        "instanceId": instance_id, "recordType": "MARC_BIB", "limit": 5}))


def describe_error(e):
    """An exception as one line someone can act on: FOLIO's status and what it said, if it said anything."""
    text = f"{type(e).__name__}: {e}"
    response = getattr(e, "response", None)
    if response is not None:
        try:
            body = (response.text or "").strip().replace("\n", " ")[:300]
            text = f"{type(e).__name__}: HTTP {response.status_code}" + (f": {body}" if body else "")
        except Exception:
            pass
    return text


class Folio:
    def __init__(self):
        self._local = threading.local()

    @staticmethod
    def configured():
        return all((settings.FOLIO_URL, settings.FOLIO_TENANT, settings.FOLIO_USERNAME, settings.FOLIO_PASSWORD))

    def _client(self):
        # one client per worker thread; it logs in when it is made and refreshes its own token
        client = getattr(self._local, "client", None)
        if client is None:
            client = self._local.client = new_client()
        return client

    def _drop_client(self):
        client = getattr(self._local, "client", None)
        self._local.client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def fetch(self, hrid):
        """-> {"hrid", "fetchedAt", "instance", "sourceRecord"}, or None if FOLIO has no
        instance with that HRID. sourceRecord is None for an instance without MARC.
        Raises FolioError when FOLIO cannot be asked."""
        try:
            client = self._client()
            instances = get_instances(client, hrid)
            if not instances:
                return None
            instance = instances[0]

            source, endpoint, last_error = None, None, None
            for path, _key in SOURCE_RECORD_PATHS:
                try:
                    records = get_source_records(client, path, instance["id"])
                except Exception as e:  # no permission for this one, or it is not there: try the other
                    last_error = e
                    continue
                source = pick_source_record(records)
                if source is not None:
                    endpoint = path
                    break
            if source is None and last_error is not None and instance.get("source") in (None, "MARC"):
                raise last_error
        except FolioError:
            raise
        except Exception as e:
            # a client that failed may hold a dead session; start clean next time
            self._drop_client()
            raise FolioError(describe_error(e)) from e

        return {
            "hrid": hrid,
            "fetchedAt": datetime.now(timezone.utc).isoformat(),
            "instance": instance,
            # the two endpoints give the same record a different recordId (and date format),
            # so which one answered is kept with it
            "sourceRecordEndpoint": endpoint,
            "sourceRecord": source,
        }


def _iso(value):
    from tracker import aware
    moment = aware(value)
    return moment.isoformat() if moment else None


def _summary(record):
    """The few things that show a source record is the right one, without the whole record."""
    content = (record.get("parsedRecord") or {}).get("content")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            content = None
    fields = content.get("fields", []) if isinstance(content, dict) else []
    first = {}
    for field in fields:
        for tag, value in field.items():
            if tag in ("001", "010", "245") and tag not in first:
                first[tag] = value if isinstance(value, str) else " ".join(
                    f"${code} {text}" for sub in value.get("subfields", []) for code, text in sub.items())
    metadata = record.get("metadata") or {}
    return {
        # what FOLIO sent, by name: the two endpoints do not send the same things
        "keys": sorted(record),
        "recordId": record.get("recordId"),
        "id": record.get("id"),
        "snapshotId": record.get("snapshotId"),
        "deleted": record.get("deleted"),
        "state": record.get("state"),
        "generation": record.get("generation"),
        # as FOLIO sent it (the stream endpoint sends epoch milliseconds), and as the tracker reads it
        "updatedDateRaw": metadata.get("updatedDate"),
        "updatedDate": _iso(metadata.get("updatedDate")),
        "updatedByUserId": metadata.get("updatedByUserId"),
        "hasMarc": isinstance(content, dict),
        "fieldCount": len(fields),
        "leader": content.get("leader") if isinstance(content, dict) else None,
        "fields": first,
    }


def diagnose(hrid, full=False):
    """Try the FOLIO connection one step at a time for one HRID and say what each step did:
    the login, the instance lookup, and BOTH source record endpoints (the tracker needs only
    one of them to work). Nothing is stored. With full, the record the tracker would keep is
    included as "snapshot".

    "status": ok | not_found (no instance with that HRID) | no_marc (instance, but no MARC
    source record came back) | error (a step failed; see its "error")."""
    report = {
        "status": "error",
        "hrid": hrid,
        "folio": {"url": settings.FOLIO_URL, "tenant": settings.FOLIO_TENANT,
                  "configured": Folio.configured(), "timeoutSeconds": settings.FOLIO_TIMEOUT},
        "steps": [],
    }

    def step(name, fn, **extra):
        entry = {"step": name, **extra}
        started = time.monotonic()
        try:
            value = fn()
            entry["ok"] = True
        except Exception as e:
            value = None
            entry.update(ok=False, error=describe_error(e))
        entry["seconds"] = round(time.monotonic() - started, 2)
        report["steps"].append(entry)
        return value, entry

    client, _ = step("login", new_client, endpoint="/authn/login-with-expiry")
    if client is None:
        return report
    try:
        instances, entry = step("instance", lambda: get_instances(client, hrid),
                                endpoint="/instance-storage/instances", query=f'hrid=="{hrid}"')
        if instances is None:
            return report
        entry["found"] = len(instances)
        if not instances:
            report["status"] = "not_found"
            return report
        instance = instances[0]
        entry["instance"] = {"id": instance.get("id"), "hrid": instance.get("hrid"), "title": instance.get("title"),
                             "source": instance.get("source"), "version": instance.get("_version"),
                             "updatedDate": (instance.get("metadata") or {}).get("updatedDate")}

        source, used = None, None
        for path, _key in SOURCE_RECORD_PATHS:
            records, entry = step("sourceRecord", lambda path=path: get_source_records(client, path, instance["id"]),
                                  endpoint=path, instanceId=instance.get("id"))
            if records is None:
                continue
            entry["found"] = len(records)
            picked = pick_source_record(records)
            if picked is not None:
                entry["record"] = _summary(picked)
                # the tracker uses the first endpoint that gives it a record
                if source is None:
                    source, used = picked, path
                    entry["used"] = True
        report["status"] = "ok" if source is not None else "no_marc"
        if full:
            report["snapshot"] = {"hrid": hrid, "fetchedAt": datetime.now(timezone.utc).isoformat(),
                                  "instance": instance, "sourceRecordEndpoint": used, "sourceRecord": source}
        return report
    finally:
        try:
            client.close()
        except Exception:
            pass


if __name__ == "__main__":
    import bf
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    wanted = bf.hrid_from(args[0]) if args else None
    if not wanted:
        sys.exit("usage: python folio.py HRID [--full]     (an HRID is digits, or \"in\" and digits)")
    result = diagnose(wanted, full="--full" in sys.argv)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["status"] == "ok" else 1)

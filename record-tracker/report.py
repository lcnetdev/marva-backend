"""What changed in FOLIO after Marva, added up over a range of dates.

For every post in the range whose record FOLIO was read back for, compare.py says how FOLIO's
MARC differs from the MARC the conversion made of the post. This puts those differences in
groups (category, tag, kind of change) and counts the sessions, fields and catalogers in each.
Nothing is stored and nothing is sampled: the same range, filters and rules give the same report.

    docker exec record-tracker python report.py --last 7d
    docker exec record-tracker python report.py --from 2026-12-03 --to 2026-12-05 --version 3.3.0
    docker exec record-tracker python report.py --last 30d --tag 300 --examples 5
    docker exec record-tracker python report.py --session e1796265815132

The same over HTTP: GET /report?last=7d&version=3.3.0[&format=text]. Away from the server,
--export DIR reads a copy instead: DIR/recordTracker.jsonl (mongoexport) and DIR/data.
"""
import argparse
import gzip
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

import compare
import settings
from tracker import aware, parse_eid

DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LAST = re.compile(r"^(\d+)\s*([hdwm])$", re.I)
UNITS = {"h": timedelta(hours=1), "d": timedelta(days=1), "w": timedelta(weeks=1), "m": timedelta(days=30)}
RECORD_KINDS = (("same", "same as the conversion"), ("workflow", "only workflow fields changed"),
                ("form", "only punctuation, indicators or Leader/18 changed"),
                ("content", "bibliographic content changed"))


# ---- the range ---------------------------------------------------------------------------------
def moment(text, end=False):
    """'2026-12-03' (the day, UTC; as an end, through that day) or an ISO date and time"""
    text = (text or "").strip()
    if DAY.match(text):
        value = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return value + timedelta(days=1) if end else value
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"not a date: {text!r} (use 2026-12-03 or 2026-12-03T14:00:00Z)")
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def window(start=None, end=None, last=None, now=None):
    """-> (from, to), both UTC. from/to as moment() reads them; last is 24h, 7d, 4w or 1m (30
    days) back from now. With nothing given: the last 7 days."""
    now = now or datetime.now(timezone.utc)
    if last:
        if start or end:
            raise ValueError("give last, or from and to, not both")
        m = LAST.match(last.strip())
        if not m or not int(m.group(1)):
            raise ValueError(f"not a length of time: {last!r} (use 24h, 7d, 4w or 1m)")
        return now - int(m.group(1)) * UNITS[m.group(2).lower()], now
    if not start and not end:
        return now - timedelta(days=7), now
    begin = moment(start) if start else datetime(1970, 1, 1, tzinfo=timezone.utc)
    finish = moment(end, end=True) if end else now
    if finish <= begin:
        raise ValueError("to is not after from")
    return begin, finish


# ---- where the sessions come from ----------------------------------------------------------------
def mongo_sessions(collection, start, end):
    query = {"posts": {"$elemMatch": {"postedAt": {"$gte": start, "$lt": end}}}}
    return collection.find(query, sort=[("createdAt", 1), ("_id", 1)])


def export_sessions(path):
    """the sessions in a mongoexport file, oldest first"""
    from bson import json_util
    options = json_util.JSONOptions(tz_aware=True, tzinfo=timezone.utc)
    with open(path, encoding="utf-8") as fh:
        docs = [json_util.loads(line, json_options=options) for line in fh if line.strip()]
    return sorted(docs, key=lambda d: (aware(d.get("createdAt")) or datetime.min.replace(tzinfo=timezone.utc), str(d.get("_id"))))


def read_folio(data_dir, rel):
    """the MARC of a kept FOLIO read, or None"""
    try:
        with gzip.open(os.path.join(data_dir, rel)) as fh:
            snapshot = json.load(fh)
    except (OSError, ValueError, EOFError):
        return None
    return compare.from_folio(((snapshot.get("sourceRecord") or {}).get("parsedRecord") or {}).get("content"))


def read_marcxml(data_dir, rel):
    try:
        with gzip.open(os.path.join(data_dir, rel)) as fh:
            return compare.from_marcxml(fh.read())
    except (OSError, EOFError):
        return None


# ---- one session ---------------------------------------------------------------------------------
def chosen(session):
    """the last look that read FOLIO's record, and the post it was for (the last post if there
    was no such look) -> (post or None, check or None)"""
    posts = session.get("posts") or []
    check = next((c for c in reversed(session.get("checks") or []) if c.get("status") == "ok" and c.get("file")), None)
    post = None
    if posts:
        post = (next((p for p in posts if p.get("n") == check.get("post")), None) if check else None) or posts[-1]
    return post, check


def judge(session, data_dir):
    """The post of a session that FOLIO was read back for, and how FOLIO differs from it.
    -> {"status": "compared", "post", "check", "differences", "tags", "folioVersion"}
       or {"status": the reason there is nothing to compare, "post"}"""
    posts = session.get("posts") or []
    if not posts:
        return {"status": "not posted", "post": None}
    post, check = chosen(session)
    if check is None:
        status = (session.get("followUp") or {}).get("status")
        reason = {"pending": "FOLIO not read yet", "running": "FOLIO not read yet", "not_found": "record not in FOLIO",
                  "skipped": "post without an HRID", "error": "FOLIO could not be read"}.get(status, "no FOLIO record kept")
        return {"status": reason, "post": post}
    if not post.get("marc"):
        return {"status": "post could not be converted", "post": post}
    converted, folio = read_marcxml(data_dir, post["marc"]), read_folio(data_dir, check["file"])
    if converted is None or folio is None:
        return {"status": "a file is missing or unreadable", "post": post}
    posted = aware(post.get("postedAt"))
    carried = compare.carries(folio, posted) if posted else "no stamp"
    if carried != "this post":
        reason = {"no stamp": "FOLIO's record has no conversion stamp (the post is not in it)",
                  "earlier conversion": "FOLIO still holds an earlier conversion",
                  "later conversion": "FOLIO holds a later conversion than this post"}[carried]
        return {"status": reason, "post": post, "folioVersion": compare.folio_version(folio)}
    before_file = (session.get("before") or {}).get("file")
    before = read_folio(data_dir, before_file) if before_file else None
    return {"status": "compared", "post": post, "check": check,
            "differences": compare.compare(converted, folio, before),
            "tags": {f[0] for f in converted["fields"]} | {f[0] for f in folio["fields"]},
            "folioVersion": compare.folio_version(folio)}


def in_window(post, start, end):
    posted = aware((post or {}).get("postedAt"))
    return posted is not None and start <= posted < end


# ---- adding up -------------------------------------------------------------------------------------
def build(sessions, data_dir, start, end, version=None, folio_version=None, tag=None, examples=3, top=None):
    """The report for the posts made in [start, end).

    version: only posts the tracker converted with this stylesheet version (posts[].bf2marc,
    e.g. "3.3.0"). folio_version: only records whose FOLIO 884 $a contains this (e.g.
    "v3.3-dev"). tag: only the groups of this tag. examples: how many to show per group.
    top: at most this many groups per category."""
    version = (version or "").strip().lstrip("vV") or None
    folio_version = (folio_version or "").strip().lower() or None
    not_compared, tracker_versions, folio_versions, kinds = Counter(), Counter(), Counter(), Counter()
    in_range = Counter()      # every post's stylesheet version, whatever the filters
    posted = other_version = compared = 0
    users, eligible, groups = set(), Counter(), {}

    for session in sessions:
        result = judge(session, data_dir)
        post = result["post"]
        if post is None or not in_window(post, start, end):
            continue
        posted += 1
        in_range[str(post.get("bf2marc"))] += 1
        if version and str(post.get("bf2marc") or "").lstrip("vV") != version:
            other_version += 1
            continue
        if result["status"] != "compared":
            not_compared[result["status"]] += 1
            continue
        if folio_version and folio_version not in (result["folioVersion"] or "").lower():
            other_version += 1
            continue
        compared += 1
        tracker_versions[str(post.get("bf2marc"))] += 1
        folio_versions[str(result["folioVersion"])] += 1
        user, key = session.get("user") or post.get("user"), str(session.get("_id"))
        users.add(user)
        kinds[compare.summarize(result["differences"])] += 1
        for t in result["tags"]:
            eligible[t] += 1
        eligible["LDR"] += 1
        when = aware(post["postedAt"]).isoformat()
        for d in result["differences"]:
            g = groups.setdefault((d["category"], d["tag"], d["change"]), {
                "sessions": set(), "users": set(), "fields": 0, "asBefore": set(), "details": Counter(),
                "reasons": Counter(), "examples": []})
            g["sessions"].add(key)
            g["users"].add(user)
            g["fields"] += 1
            if d["asBefore"]:
                g["asBefore"].add(key)
            for detail in d["details"]:
                g["details"][detail] += 1
            if d["reason"]:
                g["reasons"][d["reason"]] += 1
            g["examples"].append((when, session.get("eId"), session.get("hrid") or post.get("hrid"),
                                  d["post"] or "", d["folio"] or ""))

    out = []
    for (category, t, change), g in groups.items():
        if tag and t != tag:
            continue
        n = len(g["sessions"])
        out.append({
            "category": category, "tag": t, "change": change,
            "sessions": n,
            # of the compared records that have this tag at all, before or after
            "of": eligible[t], "share": round(n / eligible[t], 4) if eligible[t] else None,
            "fields": g["fields"], "users": len(g["users"]),
            # removed: sessions where the field was there before Marva; otherwise: where FOLIO's
            # value is the one it had before Marva
            "asBefore": len(g["asBefore"]),
            "details": [{"detail": k, "fields": v} for k, v in sorted(g["details"].items(), key=lambda x: (-x[1], x[0]))[:8]],
            "reason": (sorted(g["reasons"].items(), key=lambda x: (-x[1], x[0]))[0][0] if g["reasons"] else None),
            "examples": [dict(zip(("postedAt", "eId", "hrid", "post", "folio"), e)) for e in spread(sorted(g["examples"]), examples)],
        })
    order = {c: i for i, c in enumerate(compare.CATEGORIES)}
    out.sort(key=lambda g: (order[g["category"]], -g["sessions"], g["tag"], g["change"]))
    if top:
        seen = Counter()
        kept = []
        for g in out:
            seen[g["category"]] += 1
            if seen[g["category"]] <= top:
                kept.append(g)
        out = kept

    return {
        "rulesVersion": compare.RULES_VERSION,
        "from": start.isoformat(), "to": end.isoformat(),
        "filters": {"version": version, "folioVersion": folio_version, "tag": tag},
        "sessions": {"posted": posted, "otherVersion": other_version, "compared": compared,
                     "notCompared": dict(sorted(not_compared.items(), key=lambda x: (-x[1], x[0])))},
        "versions": {"tracker": dict(sorted(tracker_versions.items())), "folio": dict(sorted(folio_versions.items())),
                     "inRange": dict(sorted(in_range.items()))},
        "catalogers": len(users),
        "records": {kind: kinds.get(kind, 0) for kind, _ in RECORD_KINDS},
        "groups": out,
    }


def spread(items, n):
    """n of the items, evenly through the list (so examples are not all from the first day)"""
    if n <= 0 or not items:
        return []
    if len(items) <= n:
        return items
    return [items[i * len(items) // n] for i in range(n)]


def session_report(session, data_dir):
    """every difference of one session, for looking at a single record"""
    result = judge(session, data_dir)
    post = result.get("post") or {}
    return {"eId": session.get("eId"), "hrid": session.get("hrid") or post.get("hrid"), "user": session.get("user"),
            "post": post.get("n"), "postedAt": aware(post["postedAt"]).isoformat() if post.get("postedAt") else None,
            "bf2marc": post.get("bf2marc"), "folioVersion": result.get("folioVersion"),
            "status": result["status"],
            "record": compare.summarize(result["differences"]) if result["status"] == "compared" else None,
            "differences": result.get("differences") or []}


def _iso(value):
    return aware(value).isoformat() if value else None


def side_by_side(session, data_dir):
    """One session's three records field against field: FOLIO before Marva, the conversion of
    the post, FOLIO afterwards (compare.align), with what session_report says of it. Whatever
    of the three was kept is shown, also when the post could not be compared.
    -> session_report's fields, without "differences", and
       "columns": {"before" | "post" | "folio": {"there", "at": when it was read or posted,
                   "version": FOLIO's instance version, "note": why it is not there}},
       "leaderPositions": the leader positions that count,
       "rows": [{"tag", "before", "post", "folio": the field on one line or None,
                 "marva", "after": "same" | "changed" | "added" | "removed" | None,
                 "change", "category", "reason", "details", "asBefore": of post against FOLIO}]"""
    report = session_report(session, data_dir)
    del report["differences"]
    post, check = chosen(session)
    kept = session.get("before") or {}
    before = read_folio(data_dir, kept["file"]) if kept.get("file") else None
    converted = read_marcxml(data_dir, post["marc"]) if post and post.get("marc") else None
    folio = read_folio(data_dir, check["file"]) if check else None

    def note(record, missing):
        return None if record else missing
    report["columns"] = {
        "before": {"there": before is not None, "at": _iso(kept.get("fetchedAt")), "version": kept.get("instanceVersion"),
                   "note": note(before, kept.get("reason") or ("the file is missing or unreadable" if kept.get("file")
                                                               else f"not read ({kept.get('status') or 'no load tracked'})"))},
        "post": {"there": converted is not None, "at": _iso((post or {}).get("postedAt")), "version": None,
                 "note": note(converted, "not posted" if not post else
                              "the post could not be converted" if not post.get("marc") else "the file is missing or unreadable")},
        "folio": {"there": folio is not None, "at": _iso((check or {}).get("at")),
                  "version": (check or {}).get("instanceVersion"),
                  "note": note(folio, "the file is missing or unreadable" if check else
                               report["status"] if report["status"] != "compared" else "FOLIO not read")}}
    report["leaderPositions"] = list(compare.LEADER_POSITIONS)
    rows = []
    for row in compare.align(before, converted, folio):
        differences = row["differences"]
        first = differences[0] if differences else {}
        rows.append({
            "tag": row["tag"], "before": compare.show(row["before"]), "post": compare.show(row["post"]),
            "folio": compare.show(row["folio"]), "marva": row["marva"], "after": row["after"],
            "change": first.get("change"), "category": first.get("category"), "reason": first.get("reason"),
            "details": [detail for d in differences for detail in d["details"]],
            "asBefore": first.get("asBefore")})
    report["rows"] = rows
    return report


# ---- as text -----------------------------------------------------------------------------------
def pct(n, of):
    return f"{100 * n / of:.0f}%" if of else "-"


def clip(text, width):
    return text if len(text) <= width else text[:width - 1] + "…"


def render(report, width=150):
    s, lines = report["sessions"], []
    lines.append(f"What changed in FOLIO after Marva   (rules v{report['rulesVersion']})")
    lines.append(f"posts from {report['from'][:16].replace('T', ' ')} to {report['to'][:16].replace('T', ' ')} UTC")
    filters = [f"{k} {v}" for k, v in report["filters"].items() if v]
    if filters:
        lines.append("only: " + ", ".join(filters))
    lines.append("")
    lines.append(f"posted sessions   {s['posted']}")
    if s["otherVersion"]:
        lines.append(f"  other version   {s['otherVersion']}")
    lines.append(f"  compared        {s['compared']}   by {report['catalogers']} catalogers")
    for reason, n in s["notCompared"].items():
        lines.append(f"  {n:6d}  not compared: {reason}")
    for side, label in (("tracker", "tracker's stylesheet"), ("folio", "FOLIO 884")):
        if report["versions"][side]:
            lines.append(f"conversion, {label}: " + ", ".join(f"{k} ({v})" for k, v in report["versions"][side].items()))
    if s["otherVersion"]:
        lines.append("stylesheet versions of all posts in the range: "
                     + ", ".join(f"{k} ({v})" for k, v in report["versions"]["inRange"].items()))
    lines.append("")
    lines.append("FOLIO's record against the conversion")
    for kind, label in RECORD_KINDS:
        n = report["records"][kind]
        lines.append(f"  {n:6d}  {pct(n, s['compared']):>4}  {label}")

    titles = {"bibliographic": "BIBLIOGRAPHIC: changed by a cataloger after Marva",
              "workflow": "WORKFLOW: local 9XX fields",
              "pipeline": "PIPELINE: not a person (loading, or production's conversion)"}
    for category in compare.CATEGORIES:
        groups = [g for g in report["groups"] if g["category"] == category]
        if not groups:
            continue
        lines += ["", titles[category],
                  f"  {'tag':4} {'change':17} {'sessions':>8} {'of tag':>7} {'users':>6} {'as before':>10}  most common"]
        for g in groups:
            common = ", ".join(f"{d['detail']} ({d['fields']})" for d in g["details"][:4])
            if g["reason"]:
                common = g["reason"]
            row = (f"  {g['tag'] or '(none)':4} {g['change']:17} {g['sessions']:8d} {pct(g['sessions'], g['of']):>7} "
                   f"{g['users']:6d} {g['asBefore']:10d}  ")
            lines.append(row + clip(common, max(20, width - len(row))))
            for e in g["examples"]:
                lines.append(f"         e{e['eId']} {e['hrid']}")
                if e["post"]:
                    lines.append("           conversion: " + clip(e["post"], width - 23))
                if e["folio"]:
                    lines.append("           FOLIO:      " + clip(e["folio"], width - 23))
    lines += ["", "sessions: records with the difference.  of tag: their share of the compared records that have the tag.",
              "as before: for a removed field, sessions where it was in FOLIO before Marva; otherwise, sessions",
              "where FOLIO's value is the one it had before Marva (Marva's version did not stay)."]
    return "\n".join(lines) + "\n"


def render_session(r, width=150):
    lines = [f"e{r['eId']}  hrid {r['hrid']}  post {r['post']} at {r['postedAt']}  by {r['user']}",
             f"conversion: tracker {r['bf2marc']}, FOLIO {r['folioVersion']}",
             f"{r['status']}" + (f": {dict(RECORD_KINDS)[r['record']]}" if r["record"] else "")]
    for d in r["differences"]:
        lines.append(f"  [{d['category']}] {d['tag']} {d['change']}" + (f"  ({'; '.join(d['details'])})" if d["details"] else "")
                     + ("  [as before]" if d["asBefore"] else ""))
        if d["post"]:
            lines.append("      conversion: " + clip(d["post"], width - 18))
        if d["folio"]:
            lines.append("      FOLIO:      " + clip(d["folio"], width - 18))
    return "\n".join(lines) + "\n"


# ---- command line ------------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="What changed in FOLIO after Marva, over a range of dates.")
    ap.add_argument("--from", dest="start", help="first day (2026-12-03, UTC) or date and time")
    ap.add_argument("--to", dest="end", help="last day, included, or date and time")
    ap.add_argument("--last", help="24h, 7d, 4w, 1m: back from now (default 7d)")
    ap.add_argument("--version", help="only posts converted with this stylesheet version, e.g. 3.3.0")
    ap.add_argument("--folio-version", help="only records whose FOLIO 884 contains this, e.g. v3.3-dev")
    ap.add_argument("--tag", help="only this tag's groups, e.g. 300 or LDR")
    ap.add_argument("--examples", type=int, default=0, help="examples per group (default 0; 3 with --json)")
    ap.add_argument("--top", type=int, default=40, help="groups per category (default 40; 0 for all)")
    ap.add_argument("--json", action="store_true", help="the whole report as JSON")
    ap.add_argument("--session", help="one session's differences, by eId")
    ap.add_argument("--export", help="read a copy: a directory with recordTracker.jsonl and data/")
    args = ap.parse_args(argv)

    if args.export:
        data_dir = os.path.join(args.export, "data")
        everything = export_sessions(os.path.join(args.export, "recordTracker.jsonl"))
        find = lambda start, end: everything
        by_eid = lambda eid: [s for s in everything if s.get("eId") == eid]
    else:
        from pymongo import MongoClient
        data_dir = settings.DATA_DIR
        collection = MongoClient(settings.MONGO_URI, tz_aware=True, serverSelectionTimeoutMS=10000)[settings.MONGO_DB][settings.COLLECTION]
        find = lambda start, end: mongo_sessions(collection, start, end)
        by_eid = lambda eid: list(collection.find({"eId": eid}, sort=[("createdAt", 1)]))

    if args.session:
        found = by_eid(parse_eid(args.session))
        if not found:
            sys.exit(f"no session with eId {args.session}")
        reports = [session_report(s, data_dir) for s in found]
        sys.stdout.write(json.dumps(reports, ensure_ascii=False, indent=2) + "\n" if args.json
                         else "\n".join(render_session(r) for r in reports))
        return 0
    try:
        start, end = window(args.start, args.end, args.last)
    except ValueError as e:
        sys.exit(str(e))
    report = build(find(start, end), data_dir, start, end, version=args.version, folio_version=args.folio_version,
                   tag=args.tag, examples=args.examples or (3 if args.json else 0), top=args.top or None)
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n" if args.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())

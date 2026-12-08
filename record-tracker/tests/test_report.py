import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId, json_util

import report
import server
from test_compare import control, data, folio_json, marcxml, record

T0 = datetime(2026, 12, 3, 14, 0, 0, tzinfo=timezone.utc)


def stamp(posted):
    """the 985 production's conversion puts in the record: Washington time, seconds after the post"""
    return data("985", ("e", "BIBFRAME"), ("d", (posted - timedelta(hours=5) + timedelta(seconds=4)).strftime("%Y-%m-%dT%H:%M:%S")))


def base(title="A title", extent=("a", "100 pages"), status="ibc"):
    return [control("005", "20261203140000.0"), data("245", ("a", title), ind="10"), data("300", extent, ("c", "21 cm")),
            data("884", ("a", "DLC bibframe2marc v3.3-dev")), data("906", ("a", "0"), ("b", status))]


def add(tracker, eid, posted, post_fields, folio_fields, before_fields=None, user="araab", version="3.3.0",
        folio_version="DLC bibframe2marc v3.3-dev", stamped=True, follow_up="done", hrid=None):
    """One session as the tracker leaves it: the document in Mongo and its files."""
    oid = ObjectId()
    s = {"_id": oid, "eId": eid, "hrid": hrid or f"in{eid}", "user": user, "origin": "LOAD_FROM_LCCN",
         "createdAt": posted - timedelta(minutes=5), "dir": f"{posted:%Y/%m/%d}/e{eid}-{oid}",
         "before": {"status": "none"}, "posts": [], "checks": [], "followUp": {"status": follow_up}}
    if before_fields is not None:
        s["before"] = {"status": "ok", "file": tracker.write_snapshot(s, "before.folio.json", {
            "sourceRecord": {"parsedRecord": {"content": folio_json(record(*before_fields))}}})}
    post = {"n": 1, "postedAt": posted, "user": user, "hrid": s["hrid"], "bf": None, "bf2marc": version}
    if post_fields is not None:
        post["marc"] = tracker.write(s, "post-1.marc.xml", marcxml(record(*post_fields)))
    else:
        post["marcError"] = "bibframe2marc failed"
    s["posts"].append(post)
    if folio_fields is not None:
        fields = [f for f in folio_fields if f[0] != "884"] + [data("884", ("a", folio_version))]
        if stamped:
            fields.append(stamp(posted))
        s["checks"].append({"at": posted + timedelta(hours=1), "attempt": 1, "post": 1, "status": "ok", "landed": True,
                            "file": tracker.write_snapshot(s, "after-1.folio.json", {
                                "sourceRecord": {"parsedRecord": {"content": folio_json(record(*fields))}}})})
    tracker.sessions.insert_one(s)
    return s


@pytest.fixture
def week(tracker):
    """Five posts over three days, and what became of each in FOLIO."""
    # the same as the conversion
    add(tracker, 1, T0, base(), base())
    # the 906 set at import, by another cataloger
    add(tracker, 2, T0 + timedelta(hours=1), base(), base(status="cbc"), user="fstew")
    # punctuation put back in the 300 (as FOLIO had it before Marva), and the 906
    add(tracker, 3, T0 + timedelta(days=1), base(), base(extent=("a", "100 pages ;"), status="cbc"),
        before_fields=base(extent=("a", "100 pages ;")))
    # the title corrected, with a later version of the conversion
    add(tracker, 4, T0 + timedelta(days=2), base(), base(title="The title"), version="3.4.0",
        folio_version="DLC bibframe2marc v3.4.0", user="fstew")
    # punctuation again, two days on
    add(tracker, 5, T0 + timedelta(days=2, hours=1), base(), base(extent=("a", "100 pages ;")))
    return tracker


def run(tracker, start="2026-12-03", end="2026-12-05", **kwargs):
    begin, finish = report.window(start, end)
    return report.build(report.mongo_sessions(tracker.sessions, begin, finish), tracker.data_dir, begin, finish, **kwargs)


def group(result, tag, change):
    found = [g for g in result["groups"] if (g["tag"], g["change"]) == (tag, change)]
    assert len(found) == 1, [(g["tag"], g["change"]) for g in result["groups"]]
    return found[0]


# ---- the range -----------------------------------------------------------------------------------
def test_window():
    now = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
    day = lambda d, h=0: datetime(2026, 12, d, h, tzinfo=timezone.utc)
    assert report.window("2026-12-03", "2026-12-05", now=now) == (day(3), day(6))          # the last day is included
    assert report.window("2026-12-03T14:00:00Z", "2026-12-03T16:00:00+00:00", now=now) == (day(3, 14), day(3, 16))
    assert report.window("2026-12-05", None, now=now) == (day(5), now)
    assert report.window(last="24h", now=now) == (now - timedelta(hours=24), now)
    assert report.window(last="2w", now=now) == (now - timedelta(days=14), now)
    assert report.window(last="1m", now=now) == (now - timedelta(days=30), now)
    assert report.window(now=now) == (now - timedelta(days=7), now)


@pytest.mark.parametrize("kwargs", [{"start": "yesterday"}, {"last": "soon"}, {"last": "0d"}, {"last": "7d", "start": "2026-12-03"},
                                    {"start": "2026-12-05", "end": "2026-12-03"}])
def test_window_refuses(kwargs):
    with pytest.raises(ValueError):
        report.window(now=datetime(2026, 12, 7, tzinfo=timezone.utc), **kwargs)


# ---- adding up -------------------------------------------------------------------------------------
def test_report_counts_records_and_groups(week):
    result = run(week)
    assert result["rulesVersion"] == 1 and result["from"] == "2026-12-03T00:00:00+00:00" and result["to"] == "2026-12-06T00:00:00+00:00"
    assert result["sessions"] == {"posted": 5, "otherVersion": 0, "compared": 5, "notCompared": {}}
    assert result["catalogers"] == 2
    assert result["records"] == {"same": 1, "workflow": 1, "form": 2, "content": 1}
    assert result["versions"] == {"tracker": {"3.3.0": 4, "3.4.0": 1},
                                  "folio": {"DLC bibframe2marc v3.3-dev": 4, "DLC bibframe2marc v3.4.0": 1},
                                  "inRange": {"3.3.0": 4, "3.4.0": 1}}

    punctuation = group(result, "300", "punctuation")
    assert punctuation["category"] == "bibliographic" and punctuation["sessions"] == 2 and punctuation["of"] == 5
    assert punctuation["share"] == 0.4 and punctuation["users"] == 1 and punctuation["fields"] == 2
    assert punctuation["asBefore"] == 1                       # one of the two had a "before", and it matched
    assert punctuation["details"] == [{"detail": "$a", "fields": 2}]
    assert [e["eId"] for e in punctuation["examples"]] == [3, 5]
    assert punctuation["examples"][0] == {"postedAt": "2026-12-04T14:00:00+00:00", "eId": 3, "hrid": "in3",
                                          "post": "300 ## $a 100 pages $c 21 cm", "folio": "300 ## $a 100 pages ; $c 21 cm"}

    status = group(result, "906", "text")
    assert status["category"] == "workflow" and status["sessions"] == 2 and status["users"] == 2
    assert status["details"] == [{"detail": "$b ibc → cbc", "fields": 2}]
    assert group(result, "245", "text")["sessions"] == 1
    stamps = group(result, "985", "added")
    assert stamps["category"] == "pipeline" and stamps["sessions"] == 5 and stamps["reason"].startswith("written when")
    # bibliographic first, then workflow, then pipeline; the most sessions first in each
    assert [g["category"] for g in result["groups"]] == sorted((g["category"] for g in result["groups"]),
                                                               key=["bibliographic", "workflow", "pipeline"].index)
    assert [(g["tag"], g["change"]) for g in result["groups"] if g["category"] == "bibliographic"] == [("300", "punctuation"), ("245", "text")]


def test_report_for_a_range_of_dates(week):
    assert run(week, "2026-12-03", "2026-12-03")["sessions"]["posted"] == 2
    assert run(week, "2026-12-04", "2026-12-05")["records"] == {"same": 0, "workflow": 0, "form": 2, "content": 1}
    assert run(week, "2026-12-03T14:30:00Z", "2026-12-04T15:00:00Z")["sessions"]["posted"] == 2
    assert run(week, "2026-11-01", "2026-11-30")["sessions"] == {"posted": 0, "otherVersion": 0, "compared": 0, "notCompared": {}}


def test_report_for_one_version_of_the_conversion(week):
    old = run(week, version="3.3.0")
    assert old["sessions"]["compared"] == 4 and old["sessions"]["otherVersion"] == 1
    assert old["versions"]["tracker"] == {"3.3.0": 4} and not [g for g in old["groups"] if g["tag"] == "245"]
    new = run(week, version="v3.4.0")
    assert new["sessions"]["compared"] == 1 and group(new, "245", "text")["sessions"] == 1
    # by what FOLIO's record says it was converted with
    assert run(week, folio_version="v3.4")["sessions"]["compared"] == 1
    assert run(week, folio_version="V3.3-DEV")["sessions"]["compared"] == 4
    none = run(week, version="9.9.9")
    assert none["sessions"]["compared"] == 0 and none["versions"]["inRange"] == {"3.3.0": 4, "3.4.0": 1}
    assert "stylesheet versions of all posts in the range: 3.3.0 (4), 3.4.0 (1)" in report.render(none)


def test_report_for_one_tag_with_examples(week):
    result = run(week, tag="300", examples=1)
    assert [(g["tag"], len(g["examples"])) for g in result["groups"]] == [("300", 1)]
    assert run(week, examples=0)["groups"][0]["examples"] == []
    assert len([g for g in run(week, top=1)["groups"] if g["category"] == "pipeline"]) == 1


def test_report_says_why_a_post_was_not_compared(tracker):
    add(tracker, 1, T0, base(), None, follow_up="pending")
    add(tracker, 2, T0, base(), None, follow_up="not_found")
    add(tracker, 3, T0, None, base())                                       # the conversion failed
    add(tracker, 4, T0, base(), base(), stamped=False)                      # FOLIO never took the post
    older = add(tracker, 5, T0, base(), base(), stamped=False)
    s = tracker.sessions.find_one({"_id": older["_id"]})
    content = folio_json(record(*base(), stamp(T0 - timedelta(hours=3))))   # FOLIO still has an earlier post
    tracker.write_snapshot(s, "after-1.folio.json", {"sourceRecord": {"parsedRecord": {"content": content}}})
    add(tracker, 6, T0, base(), base())
    result = run(tracker)
    assert result["sessions"]["posted"] == 6 and result["sessions"]["compared"] == 1
    assert result["sessions"]["notCompared"] == {
        "FOLIO not read yet": 1,
        "FOLIO still holds an earlier conversion": 1,
        "FOLIO's record has no conversion stamp (the post is not in it)": 1,
        "post could not be converted": 1,
        "record not in FOLIO": 1,
    }


def test_a_session_that_was_only_loaded_is_not_counted(tracker):
    tracker.sessions.insert_one({"_id": ObjectId(), "eId": 9, "createdAt": T0, "posts": [], "checks": []})
    add(tracker, 1, T0, base(), base())
    assert run(tracker)["sessions"]["posted"] == 1


def test_the_same_range_gives_the_same_report(week):
    first = run(week, examples=2)
    assert run(week, examples=2) == first
    # whatever order the sessions come in
    begin, finish = report.window("2026-12-03", "2026-12-05")
    backwards = list(report.mongo_sessions(week.sessions, begin, finish))[::-1]
    assert report.build(backwards, week.data_dir, begin, finish, examples=2) == first
    assert json.dumps(first, sort_keys=True)                                 # plain JSON, nothing left to convert


def test_report_from_an_export(week, tmp_path):
    # mongoexport's file and a copy of the data directory, away from the server
    export = tmp_path / "recordTracker.jsonl"
    export.write_text("\n".join(json_util.dumps(s) for s in week.sessions.find()) + "\n")
    begin, finish = report.window("2026-12-03", "2026-12-05")
    assert report.build(report.export_sessions(str(export)), week.data_dir, begin, finish) == run(week)


def test_spread():
    assert report.spread(list(range(10)), 3) == [0, 3, 6] and report.spread([1, 2], 5) == [1, 2] and report.spread([1], 0) == []


# ---- as text, and one session --------------------------------------------------------------------
def test_render(week):
    text = report.render(run(week, examples=1))
    assert "posts from 2026-12-03 00:00 to 2026-12-06 00:00 UTC" in text
    assert "compared        5   by 2 catalogers" in text
    assert "     2   40%  only punctuation, indicators or Leader/18 changed" in text
    assert "conversion, tracker's stylesheet: 3.3.0 (4), 3.4.0 (1)" in text
    row = next(line for line in text.splitlines() if line.startswith("  300  punctuation"))
    assert row.split()[2:6] == ["2", "40%", "1", "1"] and row.endswith("$a (2)")
    assert "           FOLIO:      300 ## $a 100 pages ; $c 21 cm" in text
    assert text.index("BIBLIOGRAPHIC") < text.index("WORKFLOW") < text.index("PIPELINE")
    assert "only: version 3.4.0" in report.render(run(week, version="3.4.0"))


def test_session_report(week):
    s = week.sessions.find_one({"eId": 3})
    r = report.session_report(s, week.data_dir)
    assert (r["eId"], r["hrid"], r["status"], r["record"], r["bf2marc"]) == (3, "in3", "compared", "form", "3.3.0")
    assert [(d["tag"], d["change"]) for d in r["differences"] if d["category"] != "pipeline"] == [("300", "punctuation"), ("906", "text")]
    text = report.render_session(r)
    assert "[bibliographic] 300 punctuation  ($a)  [as before]" in text and "      FOLIO:      906 ## $a 0 $b cbc" in text


def test_side_by_side(tracker):
    old = base(title="A titel", extent=("a", "1 volume")) + [data("500", ("a", "An old note"))]
    after = base(extent=("a", "100 pages ;"), status="cbc") + [data("500", ("a", "An old note"))]
    s = add(tracker, 9, T0, base(), after, before_fields=old)
    r = report.side_by_side(tracker.sessions.find_one({"_id": s["_id"]}), tracker.data_dir)
    assert (r["eId"], r["status"], r["record"], r["leaderPositions"]) == (9, "compared", "content", [5, 6, 7, 17, 18])
    assert "differences" not in r
    assert [(name, c["there"], c["note"]) for name, c in r["columns"].items()] == [
        ("before", True, None), ("post", True, None), ("folio", True, None)]
    assert r["columns"]["post"]["at"] == T0.isoformat() and r["columns"]["folio"]["at"] == (T0 + timedelta(hours=1)).isoformat()
    rows = {row["tag"]: row for row in r["rows"]}
    assert rows["245"] == {"tag": "245", "before": "245 10 $a A titel", "post": "245 10 $a A title", "folio": "245 10 $a A title",
                           "marva": "changed", "after": "same", "change": None, "category": None, "reason": None,
                           "details": [], "asBefore": None}
    assert (rows["300"]["marva"], rows["300"]["after"], rows["300"]["change"], rows["300"]["category"]) == (
        "changed", "changed", "punctuation", "bibliographic")
    assert (rows["500"]["before"], rows["500"]["post"], rows["500"]["folio"]) == ("500 ## $a An old note", None, "500 ## $a An old note")
    assert (rows["500"]["marva"], rows["500"]["after"], rows["500"]["change"], rows["500"]["asBefore"]) == ("removed", "added", "added", True)
    assert (rows["906"]["category"], rows["906"]["details"]) == ("workflow", ["$b ibc → cbc"])
    assert (rows["985"]["post"], rows["985"]["after"], rows["985"]["category"]) == (None, "added", "pipeline")
    assert rows["LDR"]["after"] == "same" and rows["LDR"]["post"].startswith("LDR 00000cam")
    json.dumps(r)


def test_side_by_side_shows_what_there_is(tracker):
    # a new record, FOLIO not read yet
    s = add(tracker, 10, T0, base(), None, follow_up="pending")
    r = report.side_by_side(tracker.sessions.find_one({"_id": s["_id"]}), tracker.data_dir)
    assert r["status"] == "FOLIO not read yet" and r["record"] is None
    assert [c["there"] for c in r["columns"].values()] == [False, True, False]
    assert r["columns"]["before"]["note"] == "not read (none)" and r["columns"]["folio"]["note"] == "FOLIO not read yet"
    assert all((row["before"], row["folio"], row["marva"], row["after"]) == (None, None, None, None) for row in r["rows"])
    assert [row["tag"] for row in r["rows"]] == ["LDR", "005", "245", "300", "884", "906"]
    # a post that could not be converted, a record FOLIO has: FOLIO's two records side by side
    s = add(tracker, 11, T0, None, base(), before_fields=base(title="A titel"))
    r = report.side_by_side(tracker.sessions.find_one({"_id": s["_id"]}), tracker.data_dir)
    assert r["status"] == "post could not be converted"
    assert r["columns"]["post"] == {"there": False, "at": T0.isoformat(), "version": None, "note": "the post could not be converted"}
    row = next(row for row in r["rows"] if row["tag"] == "245")
    assert (row["before"], row["post"], row["folio"], row["marva"], row["after"]) == (
        "245 10 $a A titel", None, "245 10 $a A title", None, None)
    # a session that was only loaded
    s = {"_id": ObjectId(), "eId": 12, "posts": [], "checks": [], "before": {"status": "none"}}
    r = report.side_by_side(s, tracker.data_dir)
    assert r["status"] == "not posted" and r["rows"] == [] and r["columns"]["post"]["note"] == "not posted"


def test_command_line_reads_an_export(week, tmp_path, capsys, monkeypatch):
    import os
    export = tmp_path / "copy"
    export.mkdir()
    (export / "recordTracker.jsonl").write_text("\n".join(json_util.dumps(s) for s in week.sessions.find()) + "\n")
    os.symlink(week.data_dir, export / "data")
    assert report.main(["--export", str(export), "--from", "2026-12-03", "--to", "2026-12-05", "--version", "3.3.0"]) == 0
    out = capsys.readouterr().out
    assert "compared        4" in out and "only: version 3.3.0" in out
    assert report.main(["--export", str(export), "--from", "2026-12-03", "--to", "2026-12-05", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sessions"]["compared"] == 5
    assert report.main(["--export", str(export), "--session", "e3"]) == 0
    assert "300 punctuation" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        report.main(["--export", str(export), "--from", "someday"])


# ---- over HTTP -----------------------------------------------------------------------------------
@pytest.fixture
def http(week, monkeypatch):
    monkeypatch.setattr(server.Handler, "tracker", week)
    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path):
        try:
            response = urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}{path}", timeout=10)
            return response.status, response.headers.get_content_type(), response.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get_content_type(), e.read().decode()
    yield get
    httpd.shutdown()
    httpd.server_close()


def test_report_endpoint(http, week):
    status, kind, body = http("/report?from=2026-12-03&to=2026-12-05&version=3.3.0")
    result = json.loads(body)
    assert status == 200 and kind == "application/json" and result["sessions"]["compared"] == 4
    assert result == run(week, version="3.3.0")
    status, kind, body = http("/report?from=2026-12-03&to=2026-12-05&format=text&tag=300&examples=1")
    assert status == 200 and kind == "text/plain" and "  300  punctuation" in body and "245" not in body.split("BIBLIOGRAPHIC")[1]
    assert http("/report?from=someday")[0] == 400 and http("/report?last=7d&examples=many")[0] == 400
    assert http("/report?last=7d")[0] == 200


def test_report_session_endpoint(http):
    status, _, body = http("/report/session?eId=e3")
    assert status == 200 and json.loads(body)["sessions"][0]["record"] == "form"
    status, kind, body = http("/report/session?eId=3&format=text")
    assert status == 200 and kind == "text/plain" and "300 punctuation" in body
    assert http("/report/session")[0] == 400
    assert json.loads(http("/report/session?eId=777")[2])["sessions"] == []


def test_report_record_endpoint(http):
    status, kind, body = http("/report/record?eId=e3")
    session = json.loads(body)["sessions"][0]
    assert status == 200 and kind == "application/json" and session["record"] == "form"
    row = next(r for r in session["rows"] if r["tag"] == "300")
    assert (row["after"], row["change"]) == ("changed", "punctuation") and row["post"] != row["folio"]
    assert http("/report/record")[0] == 400
    assert json.loads(http("/report/record?eId=777")[2])["sessions"] == []

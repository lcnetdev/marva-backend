import gzip
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

import bf
import folio as folio_module
import settings
import tracker as tracker_module
from conftest import folio_record, rdf

EID = "e1791892825846"
HRID = "23841762"
LOAD = {"eventType": "LOAD_FROM_LCCN", "eId": EID, "instanceId": HRID, "lccn": 2023522364,
        "username": "jdoe", "region": "production"}


def read(tracker, rel):
    with gzip.open(os.path.join(tracker.data_dir, rel), "rb") as f:
        return f.read()


def session(tracker, eid=1791892825846):
    return tracker.latest(eid)


def iso(clock, **delta):
    from datetime import timedelta
    return (clock() + timedelta(**delta)).isoformat()


# ---- load -----------------------------------------------------------------------------------
def test_load_reads_the_before_from_folio(tracker, folio, clock):
    folio.records[HRID] = folio_record(HRID, iso(clock, days=-30))
    answer = tracker.handle_event(LOAD)
    assert answer["status"] == "tracked" and answer["before"] == "pending"

    assert tracker.run_due() == 1
    s = session(tracker)
    assert folio.calls == [HRID]
    assert s["hrid"] == HRID and s["lccn"] == "2023522364" and s["user"] == "jdoe" and s["origin"] == "LOAD_FROM_LCCN"
    assert s["before"]["status"] == "ok" and s["before"]["generation"] == 0 and s["before"]["marcSha256"]
    snapshot = json.loads(read(tracker, s["before"]["file"]))
    assert snapshot["sourceRecord"]["parsedRecord"]["content"]["fields"][0] == {"001": HRID}
    assert s["followUp"]["status"] == "none"


def test_instance_id_may_be_a_uri(tracker, folio):
    tracker.handle_event({**LOAD, "instanceId": "http://id.loc.gov/resources/instances/in00024925148"})
    assert session(tracker)["hrid"] == "in00024925148"


@pytest.mark.parametrize("event_type", ["LOAD_FROM_COPYCAT", "CREATED_RECORD"])
def test_a_record_that_is_not_from_folio_has_no_before(tracker, folio, event_type):
    tracker.handle_event({"eventType": event_type, "eId": EID})
    assert tracker.run_due() == 0
    assert session(tracker)["before"]["status"] == "none" and folio.calls == []


def test_a_load_without_an_hrid_has_no_before(tracker, folio):
    tracker.handle_event({"eventType": "LOAD_FROM_LCCN", "eId": EID, "instanceId": "e1791892825846"})
    assert session(tracker)["before"]["status"] == "none"


def test_other_events_and_events_without_eid_are_ignored(tracker):
    assert tracker.handle_event({"eventType": "SAVED_RECORD", "eId": EID})["status"] == "ignored"
    assert tracker.handle_event({"eventType": "LOAD_FROM_LCCN"})["status"] == "ignored"
    assert tracker.sessions.count_documents({}) == 0


def test_before_not_in_folio(tracker, folio):
    tracker.handle_event(LOAD)
    tracker.run_due()
    assert session(tracker)["before"]["status"] == "not_found"


def test_before_is_retried_when_folio_fails_then_given_up(tracker, folio, clock):
    folio.records[HRID] = folio_module.FolioError("FOLIO is down")
    tracker.handle_event(LOAD)
    assert tracker.run_due() == 1
    assert session(tracker)["before"]["status"] == "pending"
    assert tracker.run_due() == 0            # not due again yet
    clock.forward(seconds=61)
    tracker.run_due()
    clock.forward(seconds=61)
    tracker.run_due()
    before = session(tracker)["before"]
    assert before["status"] == "error" and before["attempts"] == 3 and "down" in before["message"]


def test_before_recovers_on_a_retry(tracker, folio, clock):
    folio.records[HRID] = folio_module.FolioError("FOLIO is down")
    tracker.handle_event(LOAD)
    tracker.run_due()
    folio.records[HRID] = folio_record(HRID, iso(clock, days=-1))
    clock.forward(seconds=61)
    tracker.run_due()
    assert session(tracker)["before"]["status"] == "ok"


# ---- post -----------------------------------------------------------------------------------
def test_publish_keeps_bibframe_and_marc_and_schedules_the_follow_up(tracker, folio, clock):
    tracker.handle_event(LOAD)
    answer = tracker.handle_publish({"eId": EID, "rdfxml": rdf(), "username": "jdoe"})
    assert answer == {"status": "tracked", "session": str(session(tracker)["_id"]), "post": 1, "hrid": HRID,
                      "marc": True, "followUp": "pending"}
    s = session(tracker)
    post = s["posts"][0]
    assert read(tracker, post["bf"]).decode() == rdf()
    assert b"http://id.loc.gov/resources/instances/23841762" in read(tracker, post["marc"])
    assert post["bf2marc"] == "9.9.9" and post["folioInstanceId"] == "20cb79cf-62ad-55a7-a1e8-c47a9528ae22"
    assert post["lccn"] == "2023522364"
    assert s["followUp"]["status"] == "pending"
    assert tracker_module.aware(s["followUp"]["dueAt"]) == clock() + __import__("datetime").timedelta(minutes=60)
    assert os.path.dirname(post["bf"]) == s["dir"] and s["dir"].startswith("2026/12/02/e1791892825846-")


def test_publish_takes_the_eid_from_the_record_when_the_request_has_none(tracker):
    assert tracker.handle_publish({"rdfxml": rdf()})["status"] == "tracked"
    assert session(tracker)["origin"] == "PUBLISH"


def test_publish_without_a_tracked_load_starts_a_session_without_before(tracker):
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    s = session(tracker)
    assert s["origin"] == "PUBLISH" and s["before"]["status"] == "none" and s["hrid"] == HRID
    assert s["loadedAt"] is None and len(s["posts"]) == 1


def test_a_hub_or_anything_without_an_instance_is_ignored(tracker):
    assert tracker.handle_publish({"eId": EID, "rdfxml": rdf(instance_uri=None)})["status"] == "ignored"
    assert tracker.sessions.count_documents({}) == 0


def test_publish_rejects_what_is_not_a_record(tracker):
    with pytest.raises(ValueError):
        tracker.handle_publish({"eId": EID})
    with pytest.raises(ValueError):
        tracker.handle_publish({"eId": EID, "rdfxml": "<rdf:RDF"})
    with pytest.raises(ValueError):
        tracker.handle_publish({"eId": EID, "rdfxml": '<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'})


def test_a_record_with_no_hrid_is_kept_but_not_followed_up(tracker):
    answer = tracker.handle_publish({"eId": EID, "rdfxml": rdf(instance_uri="http://id.loc.gov/resources/instances/e1791892825846")})
    assert answer["followUp"] == "skipped" and answer["hrid"] is None
    assert tracker.run_due() == 0


def test_a_failed_conversion_still_keeps_the_bibframe(tracker, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "BF2MARC_XSL", str(tmp_path / "missing.xsl"))
    answer = tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    post = session(tracker)["posts"][0]
    assert answer["marc"] is False and post["marc"] is None and "stylesheet" in post["marcError"]
    assert read(tracker, post["bf"])


# ---- follow-up --------------------------------------------------------------------------------
def test_follow_up_reads_folio_an_hour_after_the_post(tracker, folio, clock):
    folio.records[HRID] = folio_record(HRID, iso(clock, days=-30))
    tracker.handle_event(LOAD)
    tracker.run_due()
    clock.forward(minutes=20)
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})

    clock.forward(minutes=59)
    assert tracker.run_due() == 0
    # imported, and edited, in FOLIO in the meantime
    folio.records[HRID] = folio_record(HRID, iso(clock, minutes=-30), title="After", generation=1)
    clock.forward(minutes=2)
    assert tracker.run_due() == 1

    s = session(tracker)
    assert s["followUp"]["status"] == "done" and s["followUp"]["attempts"] == 1
    check = s["checks"][0]
    assert check["status"] == "ok" and check["landed"] is True and check["marcSameAsBefore"] is False
    assert check["generation"] == 1 and check["post"] == 1
    after = json.loads(read(tracker, check["file"]))
    assert after["sourceRecord"]["parsedRecord"]["content"]["fields"][1]["245"]["subfields"] == [{"a": "After"}]
    assert check["file"].endswith("after-1.folio.json.gz")
    assert tracker.run_due() == 0


def test_follow_up_looks_again_while_folio_is_unchanged_then_stops(tracker, folio, clock):
    folio.records[HRID] = folio_record(HRID, iso(clock, days=-30))
    tracker.handle_event(LOAD)
    tracker.run_due()
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    for expected in ("pending", "pending", "not_landed"):
        clock.forward(minutes=61)
        assert tracker.run_due() == 1
        assert session(tracker)["followUp"]["status"] == expected
    s = session(tracker)
    assert [c["landed"] for c in s["checks"]] == [False, False, False]
    assert all(c["marcSameAsBefore"] for c in s["checks"])
    # the unchanged record is written once, not three times
    assert len({c["file"] for c in s["checks"]}) == 1
    clock.forward(minutes=61)
    assert tracker.run_due() == 0


def test_follow_up_finds_the_import_on_a_later_look(tracker, folio, clock):
    folio.records[HRID] = folio_record(HRID, iso(clock, days=-30))
    tracker.handle_event(LOAD)
    tracker.run_due()
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    clock.forward(minutes=61)
    tracker.run_due()
    folio.records[HRID] = folio_record(HRID, iso(clock), title="Imported", generation=1)
    clock.forward(minutes=61)
    tracker.run_due()
    s = session(tracker)
    assert s["followUp"]["status"] == "done" and s["followUp"]["attempts"] == 2
    assert [c["landed"] for c in s["checks"]] == [False, True]
    assert s["checks"][0]["file"] != s["checks"][1]["file"]


def test_follow_up_of_a_new_record(tracker, folio, clock):
    """A copycat record has no before; once it is in FOLIO that read is the whole follow-up."""
    hrid = "in00024925148"
    tracker.handle_event({"eventType": "LOAD_FROM_COPYCAT", "eId": EID})
    tracker.handle_publish({"eId": EID, "rdfxml": rdf(instance_uri=f"http://id.loc.gov/resources/instances/{hrid}")})
    clock.forward(minutes=61)
    tracker.run_due()
    assert session(tracker)["followUp"]["status"] == "pending"      # not imported yet
    assert session(tracker)["checks"][0]["status"] == "not_found"
    folio.records[hrid] = folio_record(hrid, iso(clock))
    clock.forward(minutes=61)
    tracker.run_due()
    s = session(tracker)
    assert s["followUp"]["status"] == "done" and s["hrid"] == hrid and "marcSameAsBefore" not in s["checks"][1]


def test_follow_up_records_a_folio_failure(tracker, folio, clock):
    folio.records[HRID] = folio_module.FolioError("FOLIO is down")
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    for _ in range(3):
        clock.forward(minutes=61)
        tracker.run_due()
    s = session(tracker)
    assert s["followUp"]["status"] == "error" and len(s["checks"]) == 3 and "down" in s["checks"][0]["message"]


def test_open_in_lcap_restarts_the_wait(tracker, clock):
    assert tracker.handle_event({"eventType": "CLICKED_OPEN_LCAP", "eId": EID})["status"] == "ignored"
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    clock.forward(minutes=10)
    answer = tracker.handle_event({"eventType": "CLICKED_OPEN_LCAP", "eId": EID})
    assert answer["status"] == "tracked" and answer["followUpMoved"] is True
    s = session(tracker)
    assert len(s["lcapClicks"]) == 1
    clock.forward(minutes=55)        # 65 minutes after the post, 55 after the click
    assert tracker.run_due() == 0
    clock.forward(minutes=6)
    assert tracker.run_due() == 1


# ---- sessions ---------------------------------------------------------------------------------
def test_every_load_is_its_own_session(tracker, folio, clock):
    tracker.handle_event(LOAD)
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    clock.forward(days=1)
    tracker.handle_event(LOAD)
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    sessions = tracker.recent(eid=1791892825846)
    assert len(sessions) == 2 and [len(s["posts"]) for s in sessions] == [1, 1]
    assert sessions[0]["dir"] != sessions[1]["dir"]


def test_posting_twice_in_one_session_keeps_both_and_follows_the_last(tracker, folio, clock):
    tracker.handle_event(LOAD)
    tracker.run_due()
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    clock.forward(minutes=30)
    tracker.handle_publish({"eId": EID, "rdfxml": rdf(lccn="2023522365")})
    s = session(tracker)
    assert [p["n"] for p in s["posts"]] == [1, 2] and s["posts"][0]["bf"] != s["posts"][1]["bf"]
    assert s["followUp"]["post"] == 2
    clock.forward(minutes=40)        # an hour after the first post only
    assert tracker.run_due() == 0


def test_a_stale_running_job_goes_back_in_the_queue(tracker, folio, clock, monkeypatch):
    tracker.handle_event(LOAD)
    assert tracker._claim("before", "nextAt") is not None     # claimed by a worker that then dies
    assert tracker.run_due() == 0
    clock.forward(seconds=settings.STALE_SECONDS + 1)
    tracker._last_requeue = -1e9
    assert tracker.run_due() == 1
    assert session(tracker)["before"]["status"] == "not_found"


def test_sampling_is_decided_by_eid(tracker, monkeypatch):
    monkeypatch.setattr(settings, "SAMPLE_PERCENT", 0.0)
    assert tracker.handle_event(LOAD)["status"] == "ignored"
    assert tracker.handle_publish({"eId": EID, "rdfxml": rdf()})["status"] == "ignored"
    monkeypatch.setattr(settings, "SAMPLE_PERCENT", 25.0)
    share = sum(tracker_module.sampled(1791892000000 + i) for i in range(4000)) / 4000
    assert 0.2 < share < 0.3
    assert tracker_module.sampled(12345) == tracker_module.sampled("12345")


def test_counts(tracker, folio, clock):
    tracker.handle_event(LOAD)
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    counts = tracker.counts()
    assert counts["sessions"] == 1 and counts["posted"] == 1
    assert counts["beforeWaiting"] == 1 and counts["followUpWaiting"] == 1


# ---- the record -------------------------------------------------------------------------------
def test_identifiers():
    ids = bf.identifiers(rdf())
    assert ids == {"instanceUri": "http://id.loc.gov/resources/instances/23841762", "hrid": HRID,
                   "lccn": "2023522364", "eId": EID, "folioInstanceId": "20cb79cf-62ad-55a7-a1e8-c47a9528ae22",
                   "folioSrsId": "c88178e2-eff8-4c8b-87c1-1eb4aaaaaaaa"}
    assert bf.identifiers(rdf(instance_uri=None))["instanceUri"] is None


def test_lccn_falls_back_to_the_index_block():
    ids = bf.identifiers(rdf(lccn="", extra="<lclocal:lccn>2020000001</lclocal:lccn>"))
    assert ids["lccn"] == "2020000001"


@pytest.mark.parametrize("value,expected", [
    ("23412389", "23412389"), ("in00024925148", "in00024925148"),
    ("http://id.loc.gov/resources/instances/12618072", "12618072"),
    ("e1791892825846", None), ("", None), (None, None), ('1" or hrid=="*', None),
])
def test_hrid_from(value, expected):
    assert bf.hrid_from(value) == expected


def test_parse_eid():
    assert tracker_module.parse_eid("e1772907836100") == 1772907836100
    assert tracker_module.parse_eid(1772907836100) == 1772907836100
    assert tracker_module.parse_eid("eid-001") is None and tracker_module.parse_eid(None) is None


def test_stylesheet_is_the_highest_version(tmp_path, monkeypatch):
    for name in ("bibframe2marc_3.1.0.xsl", "bibframe2marc_3.10.0.xsl", "bibframe2marc_3.3.0.xsl", "notes.txt"):
        (tmp_path / name).write_text("")
    monkeypatch.setattr(settings, "BF2MARC_XSL", "")
    monkeypatch.setattr(settings, "BF2MARC_DIR", str(tmp_path))
    assert bf.stylesheet_path() == str(tmp_path / "bibframe2marc_3.10.0.xsl")
    assert bf.stylesheet_version(bf.stylesheet_path()) == "3.10.0"


REAL_XSL_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "util-service", "lib", "bibframe2marc")


@pytest.mark.skipif(not os.path.isdir(REAL_XSL_DIR), reason="util-service's stylesheets are not here")
def test_the_real_bibframe2marc_runs(monkeypatch):
    monkeypatch.setattr(settings, "BF2MARC_XSL", "")
    monkeypatch.setattr(settings, "BF2MARC_DIR", REAL_XSL_DIR)
    marcxml, version = bf.Converter().convert(rdf())
    assert version and b"record" in marcxml and b"2023522364" in marcxml


# ---- FOLIO's answers ----------------------------------------------------------------------------
def test_source_records_come_as_a_dict_a_list_or_a_collection():
    one = {"recordId": "a", "state": "ACTUAL", "generation": 2, "parsedRecord": {"content": {}}}
    old = {"recordId": "b", "state": "OLD", "generation": 5, "parsedRecord": {"content": {}}}
    assert folio_module._records(one) == [one]
    assert folio_module._records([old, one]) == [old, one]
    assert folio_module._records({"sourceRecords": [one], "totalRecords": 1}) == [one]
    assert folio_module._records(None) == [] and folio_module._records({"totalRecords": 0}) == []
    assert folio_module.pick_source_record([old, one]) is one
    assert folio_module.pick_source_record([]) is None


def test_snapshot_meta_of_an_instance_without_marc():
    meta = tracker_module.snapshot_meta({"instance": {"id": "x", "metadata": {"updatedDate": "2026-01-01T00:00:00Z"}},
                                         "sourceRecord": None})
    assert meta["hasMarc"] is False and meta["marcSha256"] is None
    assert meta["updatedDate"] == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_folio_dates_come_as_iso_strings_or_epoch_milliseconds():
    expected = datetime(2026, 12, 1, 19, 10, 1, 532000, tzinfo=timezone.utc)
    assert tracker_module.aware("2026-12-01T19:10:01.532+00:00") == expected
    assert tracker_module.aware("2026-12-01T14:10:01.532-05:00") == expected
    assert tracker_module.aware(1796152201532) == expected
    assert tracker_module.aware("1796152201532") == expected
    assert tracker_module.aware(1796152201.532) == expected
    assert tracker_module.aware(datetime(2026, 12, 1, 19, 10, 1, 532000)) == expected
    for nothing in (None, "", "soon", True, {"a": 1}):
        assert tracker_module.aware(nothing) is None


def production_record(hrid, updated_ms, title="Before"):
    """As production FOLIO's stream endpoint sends it: epoch milliseconds, no state, no generation."""
    record = folio_record(hrid, None, title=title)
    record["sourceRecord"] = {"recordId": "8f28f66e-75eb-4923-b336-90d137285e33", "snapshotId": "snap-1",
                              "deleted": False, "metadata": {"updatedDate": updated_ms, "updatedByUserId": "u-1"},
                              "parsedRecord": record["sourceRecord"]["parsedRecord"]}
    record["instance"]["metadata"]["updatedDate"] = "2026-11-01T00:00:00.000+00:00"
    return record


def test_follow_up_with_production_folios_dates(tracker, folio, clock):
    ms = lambda moment: int(moment.timestamp() * 1000)
    folio.records[HRID] = production_record(HRID, ms(clock()) - 86400000)
    tracker.handle_event(LOAD)
    tracker.run_due()
    before = session(tracker)["before"]
    assert before["status"] == "ok" and before["generation"] is None and before["srsSnapshotId"] == "snap-1"
    assert tracker_module.aware(before["updatedDate"]) == clock() - timedelta(days=1)

    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})
    clock.forward(minutes=61)
    tracker.run_due()                                   # not imported yet
    assert session(tracker)["followUp"]["status"] == "pending"
    folio.records[HRID] = production_record(HRID, ms(clock()), title="Imported")
    clock.forward(minutes=61)
    tracker.run_due()
    s = session(tracker)
    assert s["followUp"]["status"] == "done"
    assert [c["landed"] for c in s["checks"]] == [False, True] and s["checks"][1]["marcSameAsBefore"] is False


def test_a_job_that_breaks_is_recorded_not_left_running(tracker, folio, clock, monkeypatch):
    folio.records[HRID] = folio_record(HRID, iso(clock, days=-1))
    tracker.handle_event(LOAD)
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})

    def full_disk(*args, **kwargs):
        raise OSError("No space left on device")
    monkeypatch.setattr(tracker, "write_snapshot", full_disk)
    tracker.run_due()
    assert session(tracker)["before"]["status"] == "pending" and "No space" in session(tracker)["before"]["message"]
    clock.forward(minutes=61)
    tracker.run_due()
    s = session(tracker)
    assert s["followUp"]["status"] == "pending" and s["checks"][0]["status"] == "error"
    assert tracker.sessions.count_documents({"$or": [{"before.status": "running"}, {"followUp.status": "running"}]}) == 0


def test_a_before_read_after_the_post_is_marked(tracker, folio, clock):
    folio.records[HRID] = folio_record(HRID, iso(clock, days=-1))
    tracker.handle_event(LOAD)
    tracker.handle_publish({"eId": EID, "rdfxml": rdf()})     # FOLIO had not been read yet
    tracker.run_due()
    before = session(tracker)["before"]
    assert before["status"] == "ok" and before["fetchedAfterPost"] is True

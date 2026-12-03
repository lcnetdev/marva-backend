import json
import threading
import urllib.error
import urllib.request

import pytest

import folio
import server
import settings

HRID = "23841762"
INSTANCE = {"id": "20cb79cf-62ad-55a7-a1e8-c47a9528ae22", "hrid": HRID, "title": "A title", "source": "MARC",
            "_version": 4, "metadata": {"updatedDate": "2026-11-30T10:00:00.000+00:00"}}
RECORD = {"recordId": "c88178e2", "state": "ACTUAL", "generation": 3,
          "metadata": {"updatedDate": "2026-11-30T10:00:00.000+00:00", "updatedByUserId": "u-1"},
          "parsedRecord": {"content": {"leader": "00000cam a2200000 i 4500", "fields": [
              {"001": HRID}, {"010": {"ind1": " ", "ind2": " ", "subfields": [{"a": "  2023522364"}]}},
              {"245": {"ind1": "1", "ind2": "0", "subfields": [{"a": "A title /"}, {"c": "someone."}]}}]}}}
STREAM, PLAIN = (path for path, _ in folio.SOURCE_RECORD_PATHS)


class HttpError(Exception):
    """Shaped like folioclient's errors: the response FOLIO gave is on it."""
    def __init__(self, status, text):
        super().__init__(f"{status}")
        self.response = type("Response", (), {"status_code": status, "text": text})()


class FakeClient:
    def __init__(self, answers):
        self.answers = answers      # path -> value, or an Exception to raise
        self.calls = []
        self.closed = False

    def folio_get(self, path, key=None, query="", query_params=None):
        self.calls.append((path, query_params))
        value = self.answers.get(path)
        if isinstance(value, Exception):
            raise value
        return value[key] if key and isinstance(value, dict) else value

    def close(self):
        self.closed = True


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient({"/instance-storage/instances": {"instances": [INSTANCE]}, STREAM: RECORD,
                       PLAIN: {"sourceRecords": [RECORD], "totalRecords": 1}})
    monkeypatch.setattr(folio, "new_client", lambda: fake)
    for name in ("FOLIO_URL", "FOLIO_TENANT", "FOLIO_USERNAME", "FOLIO_PASSWORD"):
        monkeypatch.setattr(settings, name, "https://folio.example.org" if name == "FOLIO_URL" else "x")
    return fake


def steps(report):
    return [(s["step"], s.get("endpoint"), s["ok"]) for s in report["steps"]]


# ---- the test endpoint's report -----------------------------------------------------------------
def test_diagnose_walks_every_step(client):
    report = folio.diagnose(HRID)
    assert report["status"] == "ok" and report["hrid"] == HRID
    assert report["folio"] == {"url": "https://folio.example.org", "tenant": "x", "configured": True,
                               "timeoutSeconds": settings.FOLIO_TIMEOUT}
    assert steps(report) == [("login", "/authn/login-with-expiry", True), ("instance", "/instance-storage/instances", True),
                             ("sourceRecord", STREAM, True), ("sourceRecord", PLAIN, True)]
    instance = report["steps"][1]
    assert instance["found"] == 1 and instance["instance"]["id"] == INSTANCE["id"] and instance["instance"]["version"] == 4
    stream, plain = report["steps"][2], report["steps"][3]
    assert stream["used"] is True and "used" not in plain
    assert stream["record"] == {"keys": ["generation", "metadata", "parsedRecord", "recordId", "state"],
                                "recordId": "c88178e2", "id": None, "snapshotId": None, "deleted": None,
                                "state": "ACTUAL", "generation": 3,
                                "updatedDateRaw": "2026-11-30T10:00:00.000+00:00",
                                "updatedDate": "2026-11-30T10:00:00+00:00", "updatedByUserId": "u-1",
                                "hasMarc": True, "fieldCount": 3, "leader": "00000cam a2200000 i 4500",
                                "fields": {"001": HRID, "010": "$a   2023522364", "245": "$a A title / $c someone."}}
    assert client.calls[0] == ("/instance-storage/instances", {"query": f'hrid=="{HRID}"', "limit": 2})
    assert client.calls[1][1]["instanceId"] == INSTANCE["id"]
    assert "snapshot" not in report and client.closed
    assert "password" not in json.dumps(report).lower()


def test_diagnose_reads_the_stream_endpoints_epoch_dates(client):
    # production FOLIO: the stream endpoint dates a record in epoch milliseconds, and sends
    # neither a state nor a generation
    client.answers[STREAM] = {"recordId": "8f28f66e", "snapshotId": "s-1", "deleted": False,
                              "metadata": {"updatedDate": 1796152201532}, "parsedRecord": RECORD["parsedRecord"]}
    record = folio.diagnose(HRID)["steps"][2]["record"]
    assert record["updatedDateRaw"] == 1796152201532 and record["updatedDate"] == "2026-12-01T19:10:01.532000+00:00"
    assert record["generation"] is None and record["snapshotId"] == "s-1"


def test_diagnose_full_includes_what_the_tracker_would_keep(client):
    snapshot = folio.diagnose(HRID, full=True)["snapshot"]
    assert snapshot["instance"] == INSTANCE and snapshot["sourceRecord"] == RECORD and snapshot["hrid"] == HRID


def test_diagnose_shows_which_source_record_endpoint_is_refused(client):
    client.answers[STREAM] = HttpError(403, "Access for user 'marva' requires permission: source-storage.stream")
    report = folio.diagnose(HRID)
    assert report["status"] == "ok"
    stream, plain = report["steps"][2], report["steps"][3]
    assert stream["ok"] is False and "HTTP 403" in stream["error"] and "requires permission" in stream["error"]
    assert plain["ok"] is True and plain["used"] is True


def test_diagnose_not_found(client):
    client.answers["/instance-storage/instances"] = {"instances": []}
    report = folio.diagnose("999")
    assert report["status"] == "not_found" and report["steps"][-1]["found"] == 0 and len(report["steps"]) == 2


def test_diagnose_instance_without_marc(client):
    client.answers[STREAM] = None
    client.answers[PLAIN] = {"sourceRecords": [], "totalRecords": 0}
    report = folio.diagnose(HRID)
    assert report["status"] == "no_marc" and [s["found"] for s in report["steps"][2:]] == [0, 0]


def test_diagnose_login_failure(monkeypatch):
    def refuse():
        raise HttpError(401, '{"errors":[{"message":"Password does not match"}]}')
    monkeypatch.setattr(folio, "new_client", refuse)
    report = folio.diagnose(HRID)
    assert report["status"] == "error" and len(report["steps"]) == 1
    assert report["steps"][0]["ok"] is False and "HTTP 401" in report["steps"][0]["error"]


def test_diagnose_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "FOLIO_PASSWORD", "")
    report = folio.diagnose(HRID)
    assert report["status"] == "error" and report["folio"]["configured"] is False
    assert "not all set" in report["steps"][0]["error"]


def test_diagnose_instance_lookup_failure(client):
    client.answers["/instance-storage/instances"] = TimeoutError("timed out")
    report = folio.diagnose(HRID)
    assert report["status"] == "error" and report["steps"][-1]["error"] == "TimeoutError: timed out" and client.closed


# ---- the read the tracker itself does -------------------------------------------------------------
def test_fetch(client):
    snapshot = folio.Folio().fetch(HRID)
    assert snapshot["instance"] == INSTANCE and snapshot["sourceRecord"] == RECORD and snapshot["fetchedAt"]
    assert [c[0] for c in client.calls] == ["/instance-storage/instances", STREAM]
    assert snapshot["sourceRecordEndpoint"] == STREAM


def test_fetch_falls_back_to_the_plain_endpoint(client):
    client.answers[STREAM] = HttpError(403, "no")
    snapshot = folio.Folio().fetch(HRID)
    assert snapshot["sourceRecord"] == RECORD and snapshot["sourceRecordEndpoint"] == PLAIN


def test_fetch_not_found(client):
    client.answers["/instance-storage/instances"] = {"instances": []}
    assert folio.Folio().fetch(HRID) is None


def test_fetch_raises_what_folio_said(client):
    client.answers[STREAM] = HttpError(403, "no permission")
    client.answers[PLAIN] = HttpError(403, "no permission")
    with pytest.raises(folio.FolioError, match="HTTP 403: no permission"):
        folio.Folio().fetch(HRID)


# ---- over HTTP ------------------------------------------------------------------------------------
@pytest.fixture
def http(client):
    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path):
        try:
            response = urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}{path}", timeout=10)
            return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    yield get
    httpd.shutdown()
    httpd.server_close()


def test_folio_test_endpoint(http, client):
    status, body = http(f"/folio/test?hrid={HRID}")
    assert status == 200 and body["status"] == "ok" and "snapshot" not in body
    status, body = http(f"/folio/test?hrid=http://id.loc.gov/resources/instances/{HRID}&full=true")
    assert status == 200 and body["snapshot"]["sourceRecord"]["recordId"] == "c88178e2"


def test_folio_test_endpoint_answers(http, client):
    assert http("/folio/test")[0] == 400
    assert http("/folio/test?hrid=not-an-hrid")[0] == 400
    client.answers["/instance-storage/instances"] = {"instances": []}
    assert http("/folio/test?hrid=1")[0] == 404
    client.answers["/instance-storage/instances"] = TimeoutError("timed out")
    status, body = http("/folio/test?hrid=1")
    assert status == 502 and body["status"] == "error"

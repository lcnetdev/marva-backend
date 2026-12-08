"""HTTP front end of the record tracker. Internal only: util-service is its one caller.

    POST /event     JSON {"eventType", "eId", "instanceId"?, "lccn"?, "username"?, "region"?}
                    a load (LOAD_FROM_LCCN, LOAD_FROM_COPYCAT, CREATED_RECORD) or CLICKED_OPEN_LCAP
    POST /publish   JSON {"eId", "rdfxml", "username"?, "region"?}   a record that was just posted
    GET  /sessions  [?eId=…][&hrid=…][&limit=20]                      the latest sessions
    GET  /folio/test?hrid=…[&full=true]   try the FOLIO connection with one record; stores nothing
    GET  /report    [?from=…&to=…|last=7d][&version=…][&folioVersion=…][&tag=…][&format=text]
                    what changed in FOLIO after Marva, added up over the posts of those dates
    GET  /report/session?eId=…[&format=text]   the same for one session, field by field
    GET  /report/record?eId=…                  a session's three records side by side
    GET  /health
"""
import json
import os
import sys
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from bson import ObjectId
from pymongo import MongoClient

import bf
import settings
import folio
import report as reports
from folio import Folio
from tracker import Tracker, log, parse_eid

USAGE = "use POST /event, POST /publish, GET /sessions, GET /report, GET /folio/test?hrid= or GET /health"


def jsonable(value):
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat() + ("" if value.tzinfo else "Z")
    raise TypeError(type(value).__name__)


def describe(path, body, result):
    """One log line for an event or a post: what it was, which record, what the tracker did."""
    status = result.get("status")
    if path == "/event":
        line = f"event {body.get('eventType')} eId={body.get('eId')}"
        hrid = bf.hrid_from(body.get("instanceId"))
        if hrid:
            line += f" hrid={hrid}"
        if status != "tracked":
            return f"{line} -> {status}: {result.get('reason')}"
        if "before" in result:
            return f"{line} -> new session, before: {result['before']}"
        return f"{line} -> noted" + (", follow-up now an hour from this click" if result.get("followUpMoved") else "")
    line = f"publish eId={body.get('eId') if body.get('eId') is not None else body.get('eid')}"
    if status != "tracked":
        return f"{line} -> {status}: {result.get('reason')}"
    return (f"{line} hrid={result.get('hrid')} -> post {result.get('post')} kept, "
            f"marc: {'yes' if result.get('marc') else 'NO (conversion failed)'}, follow-up: {result.get('followUp')}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    tracker = None
    mongo = None

    def send_json(self, status, body):
        data = json.dumps(body, ensure_ascii=False, default=jsonable).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_text(self, status, text):
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def run(self, fn, *args):
        try:
            result = fn(*args)
            if isinstance(result, str):
                return self.send_text(200, result)
            self.send_json(200, result)
        except ValueError as e:
            self.send_json(400, {"status": "bad_request", "messages": [str(e)]})
        except Exception:
            traceback.print_exc()
            self.send_json(500, {"status": "error", "messages": ["internal error"]})

    def health(self):
        stylesheet = bf.stylesheet_path()
        body = {
            "status": "ok",
            "folioConfigured": Folio.configured(),
            "stylesheet": stylesheet,
            "stylesheetFound": bool(stylesheet and os.path.isfile(stylesheet)),
            "dataDir": settings.DATA_DIR,
            "dataDirWritable": os.access(settings.DATA_DIR, os.W_OK),
            "followUpMinutes": settings.FOLLOWUP_MINUTES,
            "samplePercent": settings.SAMPLE_PERCENT,
        }
        try:
            body["counts"] = self.tracker.counts()
            body["mongo"] = True
        except Exception as e:
            body.update(status="degraded", mongo=False, mongoError=str(e))
        if not body["dataDirWritable"]:
            body["status"] = "degraded"
        return body

    def do_GET(self):
        url = urlparse(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path.rstrip("/")
        if path == "/health":
            return self.run(self.health)
        if path == "/sessions":
            try:
                limit = int(params.get("limit", "20"))
            except ValueError:
                return self.send_json(400, {"status": "bad_request", "messages": ["limit must be a number"]})
            return self.run(lambda: {"status": "ok", "sessions": self.tracker.recent(
                parse_eid(params.get("eId")), params.get("hrid"), limit)})
        if path == "/folio/test":
            return self.folio_test(params)
        if path == "/report":
            return self.run(self.report, params)
        if path == "/report/session":
            return self.run(self.report_session, params)
        if path == "/report/record":
            return self.run(self.report_record, params)
        self.send_json(404, {"status": "not_found", "messages": [USAGE]})

    def report(self, params):
        """what changed in FOLIO after Marva over a range of dates (report.py)"""
        def number(name, default):
            try:
                return max(0, int(params.get(name, default)))
            except ValueError:
                raise ValueError(f"{name} must be a number")
        text = params.get("format") == "text"
        start, end = reports.window(params.get("from"), params.get("to"), params.get("last"))
        result = reports.build(
            reports.mongo_sessions(self.tracker.sessions, start, end), self.tracker.data_dir, start, end,
            version=params.get("version"), folio_version=params.get("folioVersion"), tag=params.get("tag"),
            examples=number("examples", 0 if text else 3), top=number("top", 40 if text else 0) or None)
        return reports.render(result) if text else result

    def report_session(self, params):
        eid = parse_eid(params.get("eId"))
        if eid is None:
            raise ValueError("give eId, e.g. /report/session?eId=e1796265815132")
        found = [reports.session_report(s, self.tracker.data_dir)
                 for s in self.tracker.sessions.find({"eId": eid}, sort=[("createdAt", 1)])]
        if params.get("format") == "text":
            return "\n".join(reports.render_session(r) for r in found) or f"no session with eId {eid}\n"
        return {"status": "ok", "sessions": found}

    def report_record(self, params):
        """a session's three records side by side: before Marva, the conversion, FOLIO afterwards"""
        eid = parse_eid(params.get("eId"))
        if eid is None:
            raise ValueError("give eId, e.g. /report/record?eId=e1796265815132")
        return {"status": "ok", "sessions": [reports.side_by_side(s, self.tracker.data_dir)
                                             for s in self.tracker.sessions.find({"eId": eid}, sort=[("createdAt", 1)])]}

    def folio_test(self, params):
        hrid = bf.hrid_from(params.get("hrid"))
        if not hrid:
            return self.send_json(400, {"status": "bad_request", "messages": [
                "give hrid: the record's HRID (digits, or \"in\" and digits), e.g. /folio/test?hrid=23841762"]})
        try:
            report = folio.diagnose(hrid, full=str(params.get("full", "")).lower() in ("1", "true", "yes"))
        except Exception:
            traceback.print_exc()
            return self.send_json(500, {"status": "error", "messages": ["internal error"]})
        # not found is an answer from FOLIO; a failed step is FOLIO (or the way to it) failing
        self.send_json({"ok": 200, "no_marc": 200, "not_found": 404}.get(report["status"], 502), report)

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        if path not in ("/event", "/publish"):
            return self.send_json(404, {"status": "not_found", "messages": [USAGE]})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > settings.MAX_BODY:
            return self.send_json(400 if length <= 0 else 413,
                                  {"status": "bad_request", "messages": [f"body must be 1..{settings.MAX_BODY} bytes"]})
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self.send_json(400, {"status": "bad_request", "messages": ["body must be a JSON object"]})
        handle = self.tracker.handle_event if path == "/event" else self.tracker.handle_publish

        def handled():
            result = handle(body)
            log(describe(path, body, result))
            return result
        self.run(handled)

    def log_request(self, code="-", size="-"):
        # what an event or a post came to is logged in words (describe); the bare request line
        # is only worth having when it went wrong
        quiet = urlparse(self.path or "").path.rstrip("/") in ("/health", "/event", "/publish")
        if not (quiet and str(getattr(code, "value", code)) == "200"):
            super().log_request(code, size)

    def log_message(self, fmt, *args):
        log(f"{self.address_string()} {fmt % args}")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def main():
    mongo = MongoClient(settings.MONGO_URI, tz_aware=True, serverSelectionTimeoutMS=10000)
    tracker = Tracker(mongo[settings.MONGO_DB][settings.COLLECTION], Folio(), bf.Converter())
    try:
        tracker.ensure_indexes()
    except Exception as e:  # Mongo not up yet: the indexes only make things faster
        log(f"could not create indexes yet: {e}")
    Handler.tracker, Handler.mongo = tracker, mongo
    tracker.start()
    log(f"record-tracker listening on :{settings.PORT}, data in {settings.DATA_DIR}, "
        f"FOLIO {'configured' if Folio.configured() else 'NOT configured'}, "
        f"stylesheet {bf.stylesheet_path()}, follow-up after {settings.FOLLOWUP_MINUTES:g} min")
    if not os.access(settings.DATA_DIR, os.W_OK):
        log(f"WARNING: {settings.DATA_DIR} is not writable, no record can be kept")
    Server(("0.0.0.0", settings.PORT), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())

"""Configuration, all from the environment (see README.md)."""
import os


def _num(name, default, cast=float):
    try:
        return cast(os.environ.get(name, "") or default)
    except ValueError:
        return cast(default)


PORT = _num("RECORD_TRACKER_PORT", 8080, int)
MAX_BODY = _num("RECORD_TRACKER_MAX_BODY", 16 * 1024 * 1024, int)

# where the gzipped records go; one directory per session under YYYY/MM/DD
DATA_DIR = os.environ.get("RECORD_TRACKER_DATA_DIR", "/data")

# the Mongo database util-service uses; the tracker keeps to its own collection
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://mongo:27017/")
MONGO_DB = os.environ.get("MONGO_DB", "bfe2")
COLLECTION = os.environ.get("RECORD_TRACKER_COLLECTION", "recordTracker")

# production FOLIO only, read only
FOLIO_URL = os.environ.get("FOLIO_PRODUCTION_URL", "")
FOLIO_TENANT = os.environ.get("FOLIO_PRODUCTION_TENANT", "")
FOLIO_USERNAME = os.environ.get("FOLIO_PRODUCTION_USERNAME", "")
FOLIO_PASSWORD = os.environ.get("FOLIO_PRODUCTION_PASSWORD", "")
FOLIO_TIMEOUT = _num("RECORD_TRACKER_FOLIO_TIMEOUT", 30)

# the record is imported into FOLIO by hand after the post, so FOLIO is read again this long
# after the post (or after the "Open in LCAP" click, when there is one)
FOLLOWUP_MINUTES = _num("RECORD_TRACKER_FOLLOWUP_MINUTES", 60)
# if FOLIO has not changed since the post by then, look again this many times in all
FOLLOWUP_ATTEMPTS = max(1, _num("RECORD_TRACKER_FOLLOWUP_ATTEMPTS", 3, int))

# the "before" read happens right at load; a FOLIO failure is retried a few times
BEFORE_ATTEMPTS = max(1, _num("RECORD_TRACKER_BEFORE_ATTEMPTS", 3, int))
BEFORE_RETRY_SECONDS = _num("RECORD_TRACKER_BEFORE_RETRY_SECONDS", 60)

POLL_SECONDS = _num("RECORD_TRACKER_POLL_SECONDS", 30)
WORKERS = max(1, _num("RECORD_TRACKER_WORKERS", 2, int))
# a job claimed by a worker that then died goes back in the queue after this long
STALE_SECONDS = _num("RECORD_TRACKER_STALE_SECONDS", 600)

# track this share of editing sessions (chosen by eId, so load and post agree)
SAMPLE_PERCENT = min(100.0, max(0.0, _num("RECORD_TRACKER_SAMPLE_PERCENT", 100)))

# util-service's bibframe2marc stylesheets, mounted read only; the highest version is used
# unless one file is named
BF2MARC_DIR = os.environ.get("RECORD_TRACKER_BF2MARC_DIR", "/opt/bibframe2marc")
BF2MARC_XSL = os.environ.get("RECORD_TRACKER_BF2MARC_XSL", "")

# record-tracker

Keeps three versions of a bib record so they can be compared later:

1. **before** — the MARC FOLIO has when the record is loaded into Marva,
2. **post** — the BIBFRAME Marva posted, and the MARC `bibframe2marc` makes of it,
3. **after** — the MARC FOLIO has an hour after the post, once the record was imported there
   and anyone fixed something by hand.

The point is to see which fields get changed where, and so what the BIBFRAME → MARC conversion
misses or gets wrong. The service gathers the records, and `report.py` adds up what changed in
FOLIO after Marva over any range of dates (see "What changed" below).

It is specific to LC (production FOLIO, LCAP) and **off by default**.

## Turning it on

In `.env`, next to the `FOLIO_PRODUCTION_*` settings it reads FOLIO with:

```
COMPOSE_PROFILES=record-tracker
RECORD_TRACKER_URL=http://record-tracker:8080
```

then `docker compose up -d --build`. The first line starts the container, the second makes
util-service tell it about loads and posts; util has to be recreated to pick it up. With
either line missing nothing is tracked. Check it with:

```
docker exec record-tracker python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/health').read().decode())"
```

Like cip-lookup it has no auth of its own and is not exposed on the host or through nginx.

## Testing the FOLIO connection

Give it the HRID of any record that is in FOLIO:

```
docker exec record-tracker python folio.py 23841762
```

or, before the service is turned on at all, in a container that is thrown away afterwards:

```
docker compose --profile record-tracker run --rm record-tracker python folio.py 23841762
```

It tries each step on its own and says what happened, with FOLIO's own status and message
when a step fails. Nothing is stored.

| Step | Call | |
| :-- | :-- | :-- |
| `login` | `POST /authn/login-with-expiry` | URL, tenant, username, password |
| `instance` | `GET /instance-storage/instances?query=hrid=="…"` | `found`, and the instance's UUID, version and last update |
| `sourceRecord` | `GET /source-storage/stream/source-records?instanceId=…` | the MARC: `updatedDate`, `fieldCount`, the 001 / 010 / 245, and the names of everything FOLIO sent (`keys`) |
| `sourceRecord` | `GET /source-storage/source-records?instanceId=…` | the same record from the other endpoint |

Both source record endpoints are always tried, so a missing permission shows on the one it
is missing for; the tracker needs only one of them, and `"used": true` marks the one it takes.

`status` is `ok`, `not_found` (no instance has that HRID), `no_marc` (an instance, but neither
endpoint gave a MARC record) or `error` (a step failed); the command exits 0 only for `ok`.
Add `--full` to get the whole record the tracker would keep, as `snapshot`.

The same thing over HTTP, from another container: `GET /folio/test?hrid=23841762[&full=true]`
(200 `ok` / `no_marc`, 404 `not_found`, 502 `error`, 400 for something that is not an HRID).

## What happens when

| In the editor | util-service | The tracker |
| :-- | :-- | :-- |
| A record is loaded from id.loc.gov | logs `LOAD_FROM_LCCN` (`POST /events`) | starts a **session** and reads the record from FOLIO by HRID: `before.folio.json.gz` |
| A copycat record is loaded, or a new one made | logs `LOAD_FROM_COPYCAT` / `CREATED_RECORD` | starts a session; there is no "before" |
| The record is posted | `POST /publish/production` succeeds (bib records, not hubs) | keeps `post-N.bf.xml.gz`, converts it, keeps `post-N.marc.xml.gz`, and sets the follow-up for an hour later |
| "Open in LCAP" is clicked | logs `CLICKED_OPEN_LCAP` | notes the click; the hour starts over from here, as the import follows it |
| (an hour later) | | reads the record from FOLIO again: `after-N.folio.json.gz` |

- **A session is one load.** Loading the same record again starts a new session; sessions are
  never compared with each other. A post goes to the latest session of its `eId`. A post with
  no session (the tracker was off at load, or the record was reopened from the saved ones)
  starts one without a "before".
- **The HRID** is the last part of the id.loc.gov instance URI (`23841762`, `in00024925148`).
  FOLIO is asked for it by HRID only; the LCCN is kept on the session but not searched with,
  since an e-book can share it.
- **The import is done by hand**, so an hour on it may not have happened. If FOLIO's record has
  not changed since the post, the tracker looks again an hour later, three looks in all, and
  then leaves the session as `not_landed`. A change after the last look is not seen.
- Posting again in the same session keeps both posts; the follow-up belongs to the last one.
- The FOLIO reads are jobs stored in the session, so a restart loses nothing that was waiting.

## What is kept

Files, gzipped, under `./record-tracker/data` (`RECORD_TRACKER_DATA_DIR`):

```
2026/12/03/e1791892825846-6b10c1fb3cf23dd6363d4cb0/
    before.folio.json.gz    {"hrid", "fetchedAt", "instance": {…}, "sourceRecord": {…}}
    post-1.bf.xml.gz        the RDF/XML exactly as it was posted
    post-1.marc.xml.gz      MARCXML from bibframe2marc
    after-1.folio.json.gz   the same shape as before
```

`sourceRecord.parsedRecord.content` is the MARC, as FOLIO's MARC-in-JSON; the `instance` and
the source record's `metadata` say when it last changed and who changed it.

One document per session in Mongo (`bfe2.recordTracker`):

| Field | |
| :-- | :-- |
| `eId`, `hrid`, `lccn`, `user`, `region` | which record, whose session |
| `origin` | `LOAD_FROM_LCCN`, `LOAD_FROM_COPYCAT`, `CREATED_RECORD`, or `PUBLISH` (no load was seen) |
| `dir` | the session's directory under the data directory |
| `before` | `status` (`ok`, `not_found`, `error`, `none`, `pending`), `file`, and from FOLIO: `instanceVersion` (counts up on every change), `updatedDate`, `updatedByUserId`, `srsSnapshotId` (the import job that wrote the MARC), `marcSha256`; `fetchedAfterPost` if FOLIO was only read after a post |
| `posts[]` | `n`, `postedAt`, `bf`, `marc` (files), `bf2marc` (stylesheet version), `marcError` if the conversion failed |
| `lcapClicks[]` | when "Open in LCAP" was clicked |
| `followUp` | `status`: `pending`, `done` (FOLIO changed after the post), `not_landed` (it never did), `not_found`, `error`, `skipped` (no HRID) |
| `checks[]` | each look at FOLIO after the post: `landed`, `marcSameAsBefore`, `file`, and the same FOLIO fields as `before` |

So "how often is a record touched in FOLIO after Marva" can already be counted from
`checks`, before any field-level comparison exists.

## What changed: the report

For every post whose record FOLIO was read back for, the MARC the conversion made of the post
is compared with the MARC FOLIO holds afterwards, field by field. The differences are put in
groups (category, tag, kind of change) and counted over the posts of a range of dates.

**In the dashboard.** With the tracker on, util's dashboard (`/marva/util/`, the deploy login)
has a "Record Tracker" link to `/marva/util/record-tracker`: choose the dates (the last 24
hours, 7 or 30 days, or two days of your own), the conversion version, FOLIO's 884, a tag, and
"Generate report". Each group opens to its examples, and the same report can be downloaded as
JSON or opened as text. An eId in an example, or one typed under "One record", shows that
session's three records side by side, field against field: FOLIO before Marva, Marva's post as
the conversion made it, and FOLIO afterwards. What Marva changed is marked blue, what changed
after Marva amber, the pipeline's differences grey; the rows can be cut down to the fields
that differ, or to the ones changed after Marva. Whatever was kept is shown, also for a
session that could not be compared.
The page reads through util (`/marva/util/record-tracker/report`, `/session` and `/record`, same login):
the tracker itself stays off the network. The code is `util-service/routes/recordTracker.js`
and `util-service/views/record-tracker.ejs`.

**From the command line:**

```
docker exec record-tracker python report.py --last 7d
docker exec record-tracker python report.py --from 2026-12-03 --to 2026-12-05
docker exec record-tracker python report.py --last 1m --version 3.3.0
docker exec record-tracker python report.py --last 1m --tag 300 --examples 5
docker exec record-tracker python report.py --session e1796265815132
```

| Option | |
| :-- | :-- |
| `--from`, `--to` | days (`2026-12-03`, UTC, the last one included) or a date and time (`2026-12-03T14:00:00Z`) |
| `--last` | `24h`, `7d`, `4w`, `1m` (30 days) back from now; with no dates at all, the last 7 days |
| `--version` | only posts the tracker converted with this stylesheet version (`posts[].bf2marc`) |
| `--folio-version` | only records whose FOLIO 884 `$a` contains this, e.g. `v3.3-dev`: what production converted with |
| `--tag` | only this tag's groups (`300`, `LDR`) |
| `--examples` | examples per group, spread evenly over the range |
| `--top` | groups shown per category (40; `0` for all) |
| `--json` | the whole report as JSON |
| `--session` | every difference of one session, by `eId` |
| `--export DIR` | read a copy instead of the server: `DIR/recordTracker.jsonl` (mongoexport) and `DIR/data` |

It is rules, nothing else: no sampling and nothing stored, so the same range and options give
the same report, and it can be run again over old dates whenever the rules change
(`rulesVersion` in the report says which rules made it). A month of posts takes seconds.

**Which records are compared.** A post is compared when the follow-up kept a FOLIO record
for it and that record carries the post: production stamps the record with the time it was
converted (`985 $e BIBFRAME $d …`), and that has to be within three minutes of the post.
The rest are counted with the reason (FOLIO not read yet, still holding an earlier
conversion, no stamp at all, the post could not be converted, …).

**Categories.** Each difference is one of:

| | |
| :-- | :-- |
| `bibliographic` | what a cataloger changed after Marva; the reason for all of this |
| `workflow` | LC's local 9XX fields (906, 955, 925, …), filled in when the record is imported |
| `pipeline` | not a person: fields written on load (005, 884, 999, the 985 stamp), and places where production's conversion gives something else than the tracker's (it looks authorities and labels up; libxslt here does not). `PIPELINE_RULES` in `compare.py`, each with its reason |

A record is then `same` (pipeline differences only), `workflow`, `form` (only punctuation,
indicators or Leader/18 changed) or `content`.

**Kinds of change**: `removed` (in the conversion, not in FOLIO), `added`, `text`,
`subfield added`, `subfield removed`, `subfield order`, `punctuation`, `indicators`,
`identifiers` (only `$0 $1 $2 $4`), `linking` (only `$6 $7`), `value` (control fields, and the
leader as `LDR`). Spaces and Unicode forms are evened out first, as the conversion and FOLIO
differ in both.

**Each group** has: `sessions` (records with the difference), `of` and `share` (against the
compared records that have the tag at all), `users`, `fields`, `asBefore`, the most common
`details` (which subfields, which 008 positions, `$b ibc → cbc`, …) and `examples`.
`asBefore` uses the "before": for a removed field it counts the sessions where the field was
in FOLIO before Marva; otherwise the sessions where FOLIO's value is the one it had before
Marva, so Marva's version of the field did not stay.

Whether something is the pipeline or a person is a judgement written down as a rule. A group
that is not in `PIPELINE_RULES` but shows up on nearly every record with the tag, from many
catalogers, is probably one more for that list.

## Endpoints

| | |
| :-- | :-- |
| `POST /event` | JSON `{"eventType", "eId", "instanceId"?, "lccn"?, "username"?, "region"?}` |
| `POST /publish` | JSON `{"eId", "rdfxml", "username"?, "region"?}` |
| `GET /sessions` | the latest sessions; `?eId=`, `?hrid=`, `?limit=` (20, at most 200) |
| `GET /folio/test` | `?hrid=` (and `&full=true`): tries the FOLIO connection with one record, see above |
| `GET /report` | the report as JSON: `?from=&to=` or `?last=`, `&version=`, `&folioVersion=`, `&tag=`, `&examples=`, `&top=`; `&format=text` for the table |
| `GET /report/session` | `?eId=`: every difference of one session (`&format=text`) |
| `GET /report/record` | `?eId=`: one session's three records side by side (before Marva, the conversion, FOLIO afterwards), a row per field with how it changed in Marva and after |
| `GET /health` | settings, whether Mongo, FOLIO credentials, the stylesheet and the data directory are there, and counts |

## Configuration

| Variable | Default | |
| :-- | :-- | :-- |
| `FOLIO_PRODUCTION_URL`, `_TENANT`, `_USERNAME`, `_PASSWORD` | required | production FOLIO; only read from |
| `MONGO_URI`, `MONGO_DB` | `mongodb://mongo:27017/`, `bfe2` | |
| `RECORD_TRACKER_FOLLOWUP_MINUTES` | `60` | how long after the post (or the LCAP click) FOLIO is read again |
| `RECORD_TRACKER_FOLLOWUP_ATTEMPTS` | `3` | looks in all while FOLIO has not changed since the post |
| `RECORD_TRACKER_SAMPLE_PERCENT` | `100` | track only this share of sessions (chosen by `eId`) |
| `RECORD_TRACKER_DATA_DIR` | `./record-tracker/data` | where the files go on the host |
| `RECORD_TRACKER_FOLIO_TIMEOUT` | `30` | seconds |
| `RECORD_TRACKER_BF2MARC_XSL` | highest version in `util-service/lib/bibframe2marc` | one stylesheet file, to pin a version |

## Tests

```
cd record-tracker && uv run --group dev pytest
cd util-service && npx jest __tests__/integration/recordTracker.test.js
```

## Not there yet

- **The MARC production makes of a post.** The tracker compares FOLIO with its own conversion
  of the post, which is not quite production's (see `pipeline` above). Keeping production's
  MARC at post time would tell the two apart exactly instead of by rule.
- **Clearing out old files.** Everything is kept. A session is about 10 KB on disk.

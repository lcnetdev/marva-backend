"""What differs between the MARC the conversion made of a post and the MARC FOLIO holds afterwards.

Rules only, nothing learned or sampled: the same two records always give the same answer,
and RULES_VERSION says which rules gave it. report.py adds the answers up over a date range.

A record here is {"leader": str, "fields": [field, ...]}; a field is (tag, ind1, ind2, value),
where value is the text of a control field (ind1 and ind2 are None) or a tuple of
(code, text) subfields. Whitespace inside subfields is collapsed and text is NFC: the
conversion and FOLIO differ in both, and neither is a change anyone made.

Each difference is put in one of three categories:
  pipeline       comes from the way to FOLIO, not from a person: fields written on load, and
                 places where production's conversion gives something else than the tracker's
                 (PIPELINE_RULES, each with its reason)
  workflow       LC's local 9XX fields (906, 955, ...), filled in when the record is imported
  bibliographic  everything else: what a cataloger changed after Marva
"""
import difflib
import json
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta

RULES_VERSION = 1

MARC_NS = "{http://www.loc.gov/MARC21/slim}"
PUNCTUATION = " .,;:/=()[]"
LEADER_POSITIONS = (5, 6, 7, 17, 18)     # the rest is lengths, or the same in every record
STAMP_TOLERANCE = timedelta(minutes=3)
# the 985 stamp is local time in Washington with no offset on it
STAMP_OFFSETS = (timedelta(hours=5), timedelta(hours=4))

CATEGORIES = ("bibliographic", "workflow", "pipeline")
CHANGES = ("removed", "added", "text", "subfield added", "subfield removed", "subfield order",
           "punctuation", "indicators", "identifiers", "linking", "value")


# ---- reading records -------------------------------------------------------------------------
def _text(value):
    return unicodedata.normalize("NFC", " ".join((value or "").split()))


def from_folio(content):
    """FOLIO's MARC-in-JSON (parsedRecord.content) -> record, or None"""
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            return None
    if not isinstance(content, dict):
        return None
    fields = []
    for entry in content.get("fields") or []:
        for tag, value in entry.items():
            if isinstance(value, dict):
                fields.append((tag, value.get("ind1") or " ", value.get("ind2") or " ",
                               tuple((code, _text(text)) for sub in value.get("subfields") or []
                                     for code, text in sub.items())))
            else:
                fields.append((tag, None, None, unicodedata.normalize("NFC", str(value))))
    return {"leader": content.get("leader") or "", "fields": fields}


def from_marcxml(data):
    """MARCXML bytes (one record, or a collection's first) -> record, or None"""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    record = root if root.tag == MARC_NS + "record" else root.find(f".//{MARC_NS}record")
    if record is None:
        return None
    fields = []
    for el in record:
        if el.tag == MARC_NS + "controlfield":
            fields.append((el.get("tag") or "", None, None, unicodedata.normalize("NFC", el.text or "")))
        elif el.tag == MARC_NS + "datafield":
            fields.append((el.get("tag") or "", el.get("ind1") or " ", el.get("ind2") or " ",
                           tuple((sub.get("code") or "", _text(sub.text)) for sub in el.findall(MARC_NS + "subfield"))))
    leader = record.find(MARC_NS + "leader")
    return {"leader": (leader.text if leader is not None else "") or "", "fields": fields}


def subfields(field, code):
    return [text for c, text in field[3] if c == code] if field[1] is not None else []


def show(field):
    """A field on one line, blank indicators as #."""
    if field is None:
        return None
    if field[1] is None:
        return f"{field[0]} {field[3]}"
    ind = (field[1] + field[2]).replace(" ", "#")
    return f"{field[0]} {ind} " + " ".join(f"${code} {text}" for code, text in field[3])


# ---- which conversion is in FOLIO ------------------------------------------------------------
def conversion_stamps(record):
    """When the MARC in FOLIO was converted from BIBFRAME: 985 $e BIBFRAME $d, local time."""
    stamps = []
    for field in record["fields"]:
        if field[0] == "985" and "BIBFRAME" in subfields(field, "e"):
            for value in subfields(field, "d"):
                try:
                    stamps.append(datetime.fromisoformat(value).replace(tzinfo=None))
                except ValueError:
                    pass
    return stamps


def carries(record, posted_at):
    """Does FOLIO's record come from the post made at posted_at (UTC)?
    -> "this post" | "later conversion" | "earlier conversion" | "no stamp" """
    stamps = conversion_stamps(record)
    if not stamps:
        return "no stamp"
    posted = posted_at.replace(tzinfo=None) - (posted_at.utcoffset() or timedelta(0))
    latest = max(stamps)
    gaps = [latest + offset - posted for offset in STAMP_OFFSETS]
    if any(abs(gap) <= STAMP_TOLERANCE for gap in gaps):
        return "this post"
    return "later conversion" if min(gaps, key=abs) > timedelta(0) else "earlier conversion"


def folio_version(record):
    """The conversion FOLIO's record says it came from: 884 $a, e.g. "DLC bibframe2marc v3.3-dev"."""
    for field in record["fields"]:
        if field[0] == "884":
            for value in subfields(field, "a"):
                if "bibframe2marc" in value.lower():
                    return value
    return None


# ---- how two versions of one field differ ----------------------------------------------------
def _strip(text):
    return text.strip(PUNCTUATION)


def _ind(field):
    return (field[1] + field[2]).replace(" ", "#")


def _codes(codes):
    return " ".join(f"${c}" for c in sorted(set(codes)))


def _changed_codes(post_subs, folio_subs, same=lambda a, b: a == b):
    """codes whose values differ, taking each code's values in order"""
    out = []
    for code in sorted({c for c, _ in post_subs} | {c for c, _ in folio_subs}):
        a = [t for c, t in post_subs if c == code]
        b = [t for c, t in folio_subs if c == code]
        if len(a) != len(b) or not all(same(x, y) for x, y in zip(a, b)):
            out.append(code)
    return out


def field_change(post, folio):
    """(change, details) for two versions of a field that are not equal"""
    if post[1] is None:
        return "value", []
    details = []
    if (post[1], post[2]) != (folio[1], folio[2]):
        details.append(f"indicators {_ind(post)} → {_ind(folio)}")
    ps, fs = list(post[3]), list(folio[3])
    if ps == fs:
        return "indicators", [f"{_ind(post)} → {_ind(folio)}"]

    core = lambda subs: [(c, t) for c, t in subs if c not in "67"]
    if core(ps) == core(fs):
        return "linking", details
    ps, fs = core(ps), core(fs)
    if [(c, _strip(t)) for c, t in ps] == [(c, _strip(t)) for c, t in fs]:
        return "punctuation", details + [_codes(_changed_codes(ps, fs))]

    plain = lambda subs: [(c, _strip(t)) for c, t in subs if c not in "0124"]
    pp, fp = plain(ps), plain(fs)
    if pp == fp:
        return "identifiers", details + [_codes(_changed_codes(ps, fs))]
    if sorted(pp) == sorted(fp):
        return "subfield order", details
    gone, new = Counter(pp) - Counter(fp), Counter(fp) - Counter(pp)
    if not gone:
        return "subfield added", details + [_codes(c for c, _ in new)]
    if not new:
        return "subfield removed", details + [_codes(c for c, _ in gone)]
    for code in _changed_codes(pp, fp):
        a = [t for c, t in pp if c == code]
        b = [t for c, t in fp if c == code]
        # a short value is a code (906 $b ibc -> cbc): say what it became
        if len(a) == len(b) == 1 and len(a[0]) <= 8 and len(b[0]) <= 8:
            details.append(f"${code} {a[0] or '(empty)'} → {b[0] or '(empty)'}")
        else:
            details.append(f"${code}")
    return "text", details


def _similar(a, b):
    text = lambda f: f[3] if f[1] is None else " ".join(f"${c} {t}" for c, t in f[3] if c not in "67")
    return difflib.SequenceMatcher(None, text(a), text(b)).ratio()


# tags a record has one of (MARC's non-repeatable fields, and the local ones LC keeps one of)
SINGLE = frozenset("001 003 005 008 010 018 036 038 040 042 043 044 045 066 100 110 111 130 240 243 245 254 "
                   "256 263 300 306 310 507 514 906 955".split())


def pair_indices(post_fields, folio_fields, threshold=0.5, single=False):
    """Match up the leftover fields of one tag: the most alike first, each used once. With
    single, one field left on each side is a pair however little alike they are.
    -> [(index in post_fields, index in folio_fields)], in order"""
    if single and len(post_fields) == 1 and len(folio_fields) == 1:
        return [(0, 0)]
    scored = sorted(((-_similar(p, f), i, j) for i, p in enumerate(post_fields) for j, f in enumerate(folio_fields)))
    used_p, used_f, pairs = set(), set(), []
    for score, i, j in scored:
        if -score < threshold:
            break
        if i in used_p or j in used_f:
            continue
        used_p.add(i)
        used_f.add(j)
        pairs.append((i, j))
    return sorted(pairs)


def pair(post_fields, folio_fields, threshold=0.5, single=False):
    """pair_indices, as fields -> (pairs, post fields left over, FOLIO fields left over)"""
    pairs = pair_indices(post_fields, folio_fields, threshold, single)
    used_p, used_f = {i for i, _ in pairs}, {j for _, j in pairs}
    return ([(post_fields[i], folio_fields[j]) for i, j in pairs],
            [p for i, p in enumerate(post_fields) if i not in used_p],
            [f for j, f in enumerate(folio_fields) if j not in used_f])


# ---- 008 and leader ----------------------------------------------------------------------------
_008_ALL = ((0, 5, "00-05 date entered"), (6, 6, "06 date type"), (7, 14, "07-14 dates"), (15, 17, "15-17 place"),
            (35, 37, "35-37 language"), (38, 38, "38 modified record"), (39, 39, "39 cataloging source"))
_008_BOOKS = ((18, 21, "18-21 illustrations"), (22, 22, "22 audience"), (23, 23, "23 form of item"),
              (24, 27, "24-27 nature of contents"), (28, 28, "28 government publication"),
              (29, 29, "29 conference"), (30, 30, "30 festschrift"), (31, 31, "31 index"),
              (33, 33, "33 literary form"), (34, 34, "34 biography"))


def _is_book(leader):
    leader = (leader or "").ljust(24)
    return leader[6] in "at" and leader[7] in "acdm"


def _008_details(post, folio, leader):
    a, b = post.ljust(40), folio.ljust(40)
    spans = _008_ALL + (_008_BOOKS if _is_book(leader) else ((18, 34, "18-34 (by type of material)"),))
    return [f"{name}: {a[i:j + 1].replace(' ', '#')} → {b[i:j + 1].replace(' ', '#')}"
            for i, j, name in sorted(spans) if a[i:j + 1] != b[i:j + 1]]


# ---- categories --------------------------------------------------------------------------------
def _is_stamp(field):
    return field is not None and field[0] == "985" and "BIBFRAME" in subfields(field, "e")


# (reason, test(tag, change, post field, folio field, details)); the first that fits wins
PIPELINE_RULES = (
    ("written when the record is loaded (005, 884, 999, 985 conversion stamp)",
     lambda t, c, p, f, d: t in ("005", "884", "999") or _is_stamp(p) or _is_stamp(f)),
    ("998 is not loaded", lambda t, c, p, f, d: t == "998" and c == "removed"),
    ("003 is dropped on load", lambda t, c, p, f, d: t == "003" and c == "removed"),
    ("035 is rewritten on load", lambda t, c, p, f, d: t == "035"),
    ("385 $m $n come from production's conversion",
     lambda t, c, p, f, d: t == "385" and c == "subfield added" and d and set(d[-1].split()) <= {"$m", "$n"}),
    ("007 is filled in differently by production's conversion",
     lambda t, c, p, f, d: t == "007" and p is not None and p[3] == "cr |||||||||||"),
    ("only $0 $1 $2 $4 differ: production's conversion looks more up",
     lambda t, c, p, f, d: c == "identifiers" and not any(x.startswith("indicators") for x in d)),
    ("only the 880 linking ($6, $7) differs",
     lambda t, c, p, f, d: c == "linking" and not any(x.startswith("indicators") for x in d)),
    ("880 punctuation is tidied on the way", lambda t, c, p, f, d: t == "880" and c == "punctuation"),
    ("776 is rebuilt from the linked record", lambda t, c, p, f, d: t == "776" and c == "text"),
    ("775 is built from the linked record",
     lambda t, c, p, f, d: t == "775" and c == "added" and bool(subfields(f, "4"))),
    ("repeated 040 $d are merged", lambda t, c, p, f, d: t == "040" and c == "subfield removed" and d[-1:] == ["$d"]),
    ("the tracker's conversion made a field with no tag (it could not look the authority up)",
     lambda t, c, p, f, d: t == "" and c == "removed"),
)


def categorize(tag, change, post, folio, details):
    """-> (category, reason or None)"""
    for reason, test in PIPELINE_RULES:
        if test(tag, change, post, folio, details):
            return "pipeline", reason
    if tag.startswith("9"):
        return "workflow", None
    return "bibliographic", None


def is_form(difference):
    """punctuation, indicators, and the leader byte that says whether punctuation is there"""
    if difference["tag"] == "LDR":
        return difference["details"][0].startswith("18 ")
    return difference["change"] in ("punctuation", "indicators")


# ---- the comparison ----------------------------------------------------------------------------
def _by_tag(record):
    tags = {}
    for field in record["fields"]:
        tags.setdefault(field[0], []).append(field)
    return tags


def _left(a, b):
    """the fields of a that b does not have, counting repeats, in a's order"""
    have, out = Counter(b), []
    for field in a:
        if have[field]:
            have[field] -= 1
        else:
            out.append(field)
    return out


def _difference(tag, change, p, f, details, B):
    """one difference between the conversion's field p and FOLIO's field f (either may be None);
    B is the record before Marva by tag, or None"""
    category, reason = categorize(tag, change, p, f, details)
    as_before = None
    if B is not None:
        # removed: was the field there before Marva? otherwise: is FOLIO's value the old one?
        as_before = (p if f is None else f) in B.get(tag, ())
    return {"tag": tag, "change": change, "category": category, "reason": reason, "details": details,
            "post": show(p), "folio": show(f), "asBefore": as_before}


def _leader_differences(post, folio, before):
    pl, fl = (post.get("leader") or "").ljust(24), (folio.get("leader") or "").ljust(24)
    bl = (before.get("leader") or "").ljust(24) if before else None
    return [{"tag": "LDR", "change": "value", "category": "bibliographic", "reason": None,
             "details": [f"{i:02d} {pl[i].replace(' ', '#')} → {fl[i].replace(' ', '#')}"],
             "post": f"LDR/{i:02d} {pl[i]}", "folio": f"LDR/{i:02d} {fl[i]}",
             "asBefore": None if bl is None else bl[i] == fl[i]}
            for i in LEADER_POSITIONS if pl[i] != fl[i]]


def _field_difference(tag, p, f, leader, B):
    """the difference between two fields of one tag that were paired, or None if they are the same"""
    if p == f:
        return None
    change, details = field_change(p, f)
    if tag == "008":
        details = _008_details(p[3], f[3], leader)
    return _difference(tag, change, p, f, details, B)


def compare(post, folio, before=None):
    """Every difference between the conversion's MARC (post) and FOLIO's MARC afterwards.
    before is FOLIO's MARC when the record was loaded into Marva, if there is one: with it,
    each difference also says whether FOLIO's value is simply the one it had before.

    -> [{"tag", "change", "category", "reason", "details": [...], "post", "folio",
         "asBefore": True | False | None}], in tag order"""
    P, F = _by_tag(post), _by_tag(folio)
    B = _by_tag(before) if before else None
    out = _leader_differences(post, folio, before)
    pl = (post.get("leader") or "").ljust(24)

    for tag in sorted(set(P) | set(F)):
        p_left, f_left = _left(P.get(tag, []), F.get(tag, [])), _left(F.get(tag, []), P.get(tag, []))
        if not p_left and not f_left:
            continue
        pairs, p_only, f_only = pair(p_left, f_left, single=tag in SINGLE)
        for p, f in pairs:
            out.append(_field_difference(tag, p, f, pl, B))
        for p in p_only:
            out.append(_difference(tag, "removed", p, None, _where(p), B))
        for f in f_only:
            out.append(_difference(tag, "added", None, f, _where(f), B))
    return out


# ---- three records side by side ----------------------------------------------------------------
def _bare(field):
    """a field without its identifiers ($0, $1 and URIs in $4), which Marva adds to most headings:
    with them a heading looks little like the same heading before Marva"""
    if field[1] is None:
        return field
    return field[:3] + (tuple((code, text) for code, text in field[3]
                              if code not in "01" and not (code == "4" and text.startswith("http"))),)


def _match(a, b, single, bare=False):
    """Which field of a goes with which of b, for one tag: the same ones first, then the most
    alike of the rest (as compare does; with bare, alike without their identifiers).
    -> {index in a: index in b}"""
    out, free = {}, list(range(len(b)))
    for i, field in enumerate(a):
        j = next((j for j in free if b[j] == field), None)
        if j is not None:
            out[i] = j
            free.remove(j)
    rest = [i for i in range(len(a)) if i not in out]
    look = _bare if bare else (lambda field: field)
    for x, y in pair_indices([look(a[i]) for i in rest], [look(b[j]) for j in free], single=single):
        out[rest[x]] = free[y]
    return out


def _state(left, right, tag):
    """how a field went from one record to the next: same, changed, added or removed"""
    if left is None or right is None:
        return "added" if left is None else "removed"
    if tag == "LDR":
        a, b = left[3].ljust(24), right[3].ljust(24)
        return "same" if all(a[i] == b[i] for i in LEADER_POSITIONS) else "changed"
    return "same" if left == right else "changed"


def align(before, post, folio):
    """The three records field against field: FOLIO before Marva, the conversion of the post,
    FOLIO afterwards. Any of them may be None (no such record). A field of the conversion is
    put next to the field before it came from and the field in FOLIO it became, matched the
    way compare() matches; fields the conversion does not have follow, old against new.

    -> [{"tag", "before", "post", "folio": the fields (LDR as a control field) or None,
         "marva": how before became post, "after": how post became FOLIO: "same" | "changed" |
                  "added" | "removed", or None when one of the two records is not there,
         "differences": what compare() says of post against FOLIO for this row}], in tag order"""
    records = (before, post, folio)
    B, P, F = (_by_tag(r) if r else {} for r in records)
    by_tag_before = _by_tag(before) if before else None
    leader = (post.get("leader") or "").ljust(24) if post else ""
    rows = []

    def row(tag, b, p, f, differences):
        rows.append({"tag": tag, "before": b, "post": p, "folio": f,
                     "marva": _state(b, p, tag) if before and post and (b or p) else None,
                     "after": _state(p, f, tag) if post and folio and (p or f) else None,
                     "differences": differences})

    leaders = [("LDR", None, None, r.get("leader") or "") if r else None for r in records]
    if any(leaders):
        row("LDR", *leaders, _leader_differences(post, folio, before) if post and folio else [])

    for tag in sorted(set(B) | set(P) | set(F)):
        b, p, f = B.get(tag, []), P.get(tag, []), F.get(tag, [])
        single = tag in SINGLE
        to_folio = _match(p, f, single)
        from_before = {i: j for j, i in _match(b, p, single, bare=True).items()}
        for i, field in enumerate(p):
            old = b[from_before[i]] if i in from_before else None
            new = f[to_folio[i]] if i in to_folio else None
            if not folio:
                differences = []
            elif new is None:
                differences = [_difference(tag, "removed", field, None, _where(field), by_tag_before)]
            else:
                differences = [d for d in [_field_difference(tag, field, new, leader, by_tag_before)] if d]
            row(tag, old, field, new, differences)
        # what the conversion does not have: the fields before against the fields in FOLIO now
        b_rest = [x for j, x in enumerate(b) if j not in from_before.values()]
        f_rest = [x for j, x in enumerate(f) if j not in to_folio.values()]
        kept = _match(b_rest, f_rest, single, bare=True)
        for j, new in enumerate(f_rest):
            old = next((b_rest[i] for i, k in kept.items() if k == j), None)
            row(tag, old, None, new, [_difference(tag, "added", None, new, _where(new), by_tag_before)] if post else [])
        for i, old in enumerate(b_rest):
            if i not in kept:
                row(tag, old, None, None, [])
    return rows


def _where(field):
    """what kind of field came or went: its indicators and thesaurus, or the field an 880 goes with"""
    if field[1] is None:
        return []
    if field[0] == "880":
        linked = (subfields(field, "6") or [""])[0][:3]
        return [f"for {linked}"] if linked else []
    source = subfields(field, "2")
    return [f"{_ind(field)}" + (f" $2 {source[0]}" if source else "")]


def summarize(differences):
    """One word for a record: same | workflow | form | content"""
    kinds = {"content" if d["category"] == "bibliographic" and not is_form(d) else
             "form" if d["category"] == "bibliographic" else d["category"] for d in differences}
    for kind in ("content", "form", "workflow"):
        if kind in kinds:
            return kind
    return "same"

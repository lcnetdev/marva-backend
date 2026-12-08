from datetime import datetime, timezone

import compare


def data(tag, *subs, ind="  "):
    return (tag, ind[0], ind[1], tuple(subs))


def control(tag, value):
    return (tag, None, None, value)


def record(*fields, leader="00000cam a2200000 i 4500"):
    return {"leader": leader, "fields": list(fields)}


def marcxml(rec):
    out = ['<marc:record xmlns:marc="http://www.loc.gov/MARC21/slim">', f"<marc:leader>{rec['leader']}</marc:leader>"]
    for tag, i1, i2, value in rec["fields"]:
        if i1 is None:
            out.append(f'<marc:controlfield tag="{tag}">{value}</marc:controlfield>')
        else:
            subs = "".join(f'<marc:subfield code="{c}">{t}</marc:subfield>' for c, t in value)
            out.append(f'<marc:datafield tag="{tag}" ind1="{i1}" ind2="{i2}">{subs}</marc:datafield>')
    return ("".join(out) + "</marc:record>").encode()


def folio_json(rec):
    fields = []
    for tag, i1, i2, value in rec["fields"]:
        fields.append({tag: value} if i1 is None else
                      {tag: {"ind1": i1, "ind2": i2, "subfields": [{c: t} for c, t in value]}})
    return {"leader": rec["leader"], "fields": fields}


def only(differences, tag):
    found = [d for d in differences if d["tag"] == tag]
    assert len(found) == 1, found
    return found[0]


# ---- reading -------------------------------------------------------------------------------------
def test_the_two_forms_of_a_record_read_the_same():
    rec = record(control("008", "261202s2027    mnu      b    000 0 eng  "),
                 data("245", ("a", "The weight of pain :"), ("b", "eating disorders /"), ind="14"))
    assert compare.from_marcxml(marcxml(rec)) == rec == compare.from_folio(folio_json(rec))
    assert compare.from_folio(__import__("json").dumps(folio_json(rec))) == rec      # content as a string


def test_spaces_and_unicode_forms_are_not_differences():
    # the conversion leaves stray spaces and FOLIO stores decomposed characters
    loose = compare.from_marcxml(marcxml(record(data("700", ("a", "Inez S.,  "), ("e", "author  "), ("a", "Parañaque")))))
    tight = compare.from_folio(folio_json(record(data("700", ("a", "Inez S.,"), ("e", "author"), ("a", "Parañaque")))))
    assert compare.compare(loose, tight) == []
    # but the positions of a control field are kept as they are
    assert compare.from_folio({"fields": [{"008": "a  b"}]})["fields"][0][3] == "a  b"


def test_unreadable_records():
    assert compare.from_marcxml(b"<not xml") is None and compare.from_marcxml(b"<a/>") is None
    assert compare.from_folio(None) is None and compare.from_folio("{nope") is None


# ---- which conversion FOLIO holds ------------------------------------------------------------------
def stamped(when):
    return record(data("985", ("e", "BIBFRAME"), ("d", when)))


def test_carries_this_post_in_winter_and_in_summer():
    # the stamp is Washington time with no offset: five hours behind UTC in winter, four in summer
    assert compare.carries(stamped("2026-12-02T21:43:56"), datetime(2026, 12, 3, 2, 43, 48, tzinfo=timezone.utc)) == "this post"
    assert compare.carries(stamped("2026-07-02T21:43:56"), datetime(2026, 7, 3, 1, 43, 48, tzinfo=timezone.utc)) == "this post"


def test_carries_another_conversion_or_none():
    posted = datetime(2026, 12, 3, 2, 43, 48, tzinfo=timezone.utc)
    assert compare.carries(stamped("2026-12-02T21:20:00"), posted) == "earlier conversion"
    assert compare.carries(stamped("2026-12-02T22:10:00"), posted) == "later conversion"
    assert compare.carries(record(data("985", ("a", "rarebk"))), posted) == "no stamp"
    # an older stamp left in the record does not hide the one of this post
    both = record(*stamped("2026-11-01T10:00:00")["fields"], *stamped("2026-12-02T21:43:50")["fields"])
    assert compare.carries(both, posted) == "this post"


def test_folio_version():
    rec = record(data("884", ("a", "DLC bibframe2marc v3.3-dev"), ("g", "20261203")))
    assert compare.folio_version(rec) == "DLC bibframe2marc v3.3-dev" and compare.folio_version(record()) is None


# ---- how one field changed ---------------------------------------------------------------------
def change(post, folio):
    return compare.field_change(post, folio)


def test_kinds_of_change():
    f = lambda *subs, ind="  ": data("650", *subs, ind=ind)
    assert change(f(("a", "Cats"), ind=" 4"), f(("a", "Cats"), ind=" 0")) == ("indicators", ["#4 → #0"])
    assert change(f(("6", "880-01"), ("a", "Cats"), ("7", "(bcp47)en")), f(("6", "880-04"), ("a", "Cats"))) == ("linking", [])
    assert change(f(("a", "Cats"), ("z", "Iran")), f(("a", "Cats"), ("z", "Iran."))) == ("punctuation", ["$z"])
    assert change(f(("a", "Cats"), ("4", "http://x/aut")), f(("a", "Cats"), ("4", "aut"), ("4", "http://x/aut"))) == ("identifiers", ["$4"])
    assert change(f(("a", "Cats"), ("z", "Iran")), f(("z", "Iran"), ("a", "Cats"))) == ("subfield order", [])
    assert change(f(("a", "Cats")), f(("a", "Cats"), ("x", "History"), ("v", "Fiction"))) == ("subfield added", ["$v $x"])
    assert change(f(("a", "Cats"), ("x", "History")), f(("a", "Cats"))) == ("subfield removed", ["$x"])
    assert change(f(("a", "Cats in literature")), f(("a", "Dogs in literature"))) == ("text", ["$a"])
    assert change(control("007", "cr |||"), control("007", "cr | |")) == ("value", [])


def test_a_short_value_says_what_it_became():
    post = data("906", ("a", "0"), ("b", "ibc"), ("c", "orignew"))
    folio = data("906", ("a", "7"), ("b", "cbc"), ("c", "orignew"))
    assert change(post, folio) == ("text", ["$a 0 → 7", "$b ibc → cbc"])


def test_indicators_are_named_when_something_else_changed_too():
    assert change(data("245", ("a", "A title"), ind="10"), data("245", ("a", "The title"), ind="14")) == \
        ("text", ["indicators 10 → 14", "$a"])


def test_pairing_takes_the_most_alike_first():
    post = [data("650", ("a", "Soil conservation"), ("z", "China")), data("650", ("a", "Cats"))]
    folio = [data("650", ("a", "Cats.")), data("650", ("a", "Soil conservation"), ("z", "China.")), data("650", ("a", "Zebras"))]
    pairs, p_only, f_only = compare.pair(post, folio)
    assert pairs == [(post[0], folio[1]), (post[1], folio[0])] and p_only == [] and f_only == [folio[2]]


# ---- a whole record ----------------------------------------------------------------------------
def test_compare_sorts_differences_into_categories():
    before = record(
        control("008", "261202s2027    mnu           000 0 eng  "),
        data("300", ("a", "xv, 111 pages ;"), ("c", "21 cm")),
        data("263", ("a", "2702")),
        data("906", ("a", "0"), ("b", "ibc")),
        leader="00000nam a22000008i 4500")
    post = record(
        control("005", "20261203024348.0"),
        control("008", "261202s2027    mnu           000 0 eng  "),
        data("035", ("a", "(OCoLC)on1634256019")),
        data("050", ("a", "F3321"), ("b", ".H568 2024"), ind=" 4"),
        data("100", ("a", "Suro, Giulia"), ("e", "author"), ("4", "http://id.loc.gov/vocabulary/relators/aut"), ind="1 "),
        data("263", ("a", "2702")),
        data("300", ("a", "xv, 111 pages"), ("c", "21 cm")),
        data("650", ("a", "Democracy"), ("2", "fast"), ind=" 7"),
        data("884", ("a", "DLC bibframe2marc v3.3-dev (libxslt)")),
        data("906", ("a", "0"), ("b", "ibc")),
        data("998", ("a", "2026436631")),
        leader="     cam a22     8i 4500")
    folio = record(
        control("005", "20261203024419.9"),
        control("008", "261202s2027    mnu      b    000 0 eng  "),
        data("035", ("a", "(OCoLC)1634256019")),
        data("050", ("a", "F3321"), ("b", ".H568 2024"), ind="00"),
        data("100", ("a", "Suro, Giulia"), ("e", "author"), ("4", "aut"), ("4", "http://id.loc.gov/vocabulary/relators/aut"), ind="1 "),
        data("300", ("a", "xv, 111 pages ;"), ("c", "21 cm")),
        data("500", ("a", "Includes index.")),
        data("884", ("a", "DLC bibframe2marc v3.3-dev")),
        data("906", ("a", "7"), ("b", "cbc")),
        data("985", ("e", "BIBFRAME"), ("d", "2026-12-02T21:43:56")),
        data("999", ("i", "d9ab48bb"), ("s", "46bbf915"), ind="ff"),
        leader="03435cam a2200469 i 4500")
    found = compare.compare(post, folio, before)

    # the leader first, then the fields in tag order
    assert [d["tag"] for d in found] == ["LDR"] + sorted(d["tag"] for d in found if d["tag"] != "LDR")
    pipeline = {d["tag"] for d in found if d["category"] == "pipeline"}
    assert pipeline == {"005", "035", "100", "884", "985", "998", "999"}
    assert only(found, "100")["reason"].startswith("only $0 $1 $2 $4 differ")
    assert only(found, "906") == {"tag": "906", "change": "text", "category": "workflow", "reason": None,
                                  "details": ["$a 0 → 7", "$b ibc → cbc"], "post": "906 ## $a 0 $b ibc",
                                  "folio": "906 ## $a 7 $b cbc", "asBefore": False}

    ldr = only(found, "LDR")
    assert ldr["details"] == ["17 8 → #"] and ldr["category"] == "bibliographic" and ldr["asBefore"] is False
    assert only(found, "008")["details"] == ["24-27 nature of contents: #### → b###"]
    assert only(found, "050")["change"] == "indicators" and only(found, "050")["details"] == ["#4 → 00"]
    # FOLIO's 300 is the one it had before Marva: the cataloger put the punctuation back
    assert only(found, "300")["change"] == "punctuation" and only(found, "300")["asBefore"] is True
    # the 263 was in FOLIO before Marva and was taken out afterwards; the heading was not
    assert only(found, "263")["change"] == "removed" and only(found, "263")["asBefore"] is True
    assert only(found, "650")["change"] == "removed" and only(found, "650")["details"] == ["#7 $2 fast"]
    assert only(found, "650")["asBefore"] is False
    assert only(found, "500")["change"] == "added" and only(found, "500")["post"] is None
    assert compare.summarize(found) == "content"


def test_compare_without_a_before():
    found = compare.compare(record(data("245", ("a", "A"))), record(data("245", ("a", "B"))))
    assert found[0]["asBefore"] is None and found[0]["change"] == "text"


def test_a_field_there_is_one_of_is_one_field_however_much_it_changed():
    post = record(data("955", ("b", "xk16 2026-11-16")))
    folio = record(data("955", ("a", "wj52 2026-10-13"), ("b", "wj61 2026-12-02 received"), ("i", "wj56 2026-12-03 to ASME")))
    assert [(d["tag"], d["change"]) for d in compare.compare(post, folio)] == [("955", "text")]
    # a heading replaced by another is one gone and one new
    found = compare.compare(record(data("650", ("a", "Cats"))), record(data("650", ("a", "Volcanic eruptions in art"))))
    assert [d["change"] for d in found] == ["removed", "added"]


def test_summarize():
    base = record(data("245", ("a", "A title")), data("906", ("b", "ibc")), control("005", "1"))
    same = compare.compare(base, record(data("245", ("a", "A title")), data("906", ("b", "ibc")), control("005", "2")))
    assert compare.summarize(same) == "same" and same[0]["category"] == "pipeline"
    workflow = compare.compare(base, record(data("245", ("a", "A title")), data("906", ("b", "cbc")), control("005", "1")))
    assert compare.summarize(workflow) == "workflow"
    form = compare.compare(base, record(data("245", ("a", "A title.")), data("906", ("b", "cbc")), control("005", "1")))
    assert compare.summarize(form) == "form"
    leader18 = compare.compare(base, {"leader": base["leader"][:18] + "c" + base["leader"][19:], "fields": base["fields"]})
    assert compare.summarize(leader18) == "form"
    content = compare.compare(base, record(data("245", ("a", "Another title")), data("906", ("b", "ibc")), control("005", "1")))
    assert compare.summarize(content) == "content"


def test_the_same_records_always_give_the_same_answer():
    post = record(*[data("650", ("a", f"Heading {i}")) for i in range(6)], data("300", ("a", "1 page")))
    folio = record(*[data("650", ("a", f"Heading {i}.")) for i in (3, 1, 5, 0)], data("650", ("a", "New")), data("300", ("a", "2 pages")))
    first = compare.compare(post, folio)
    assert all(compare.compare(post, folio) == first for _ in range(5))


# ---- three records side by side ------------------------------------------------------------------
def rows_of(aligned, tag):
    return [(compare.show(r["before"]), compare.show(r["post"]), compare.show(r["folio"]), r["marva"], r["after"])
            for r in aligned if r["tag"] == tag]


def test_align_puts_a_field_next_to_what_it_was_and_what_it_became():
    before = record(data("245", ("a", "A titel"), ind="10"), data("300", ("a", "100 pages")),
                    data("650", ("a", "Cats"), ind=" 0"), data("500", ("a", "An old note")))
    post = record(data("245", ("a", "A title"), ind="10"), data("300", ("a", "100 pages")),
                  data("650", ("a", "Cats"), ind=" 0"), data("650", ("a", "Dogs"), ind=" 0"))
    folio = record(data("245", ("a", "A title"), ind="10"), data("300", ("a", "100 pages ;")),
                   data("650", ("a", "Cats"), ind=" 0"), data("500", ("a", "An old note")),
                   data("655", ("a", "Fiction"), ind=" 7"))
    aligned = compare.align(before, post, folio)
    assert [r["tag"] for r in aligned] == ["LDR", "245", "300", "500", "650", "650", "655"]
    assert rows_of(aligned, "245") == [("245 10 $a A titel", "245 10 $a A title", "245 10 $a A title", "changed", "same")]
    assert rows_of(aligned, "300") == [("300 ## $a 100 pages", "300 ## $a 100 pages", "300 ## $a 100 pages ;", "same", "changed")]
    # Marva dropped the note and FOLIO has it again: one row, old against new
    assert rows_of(aligned, "500") == [("500 ## $a An old note", None, "500 ## $a An old note", "removed", "added")]
    assert rows_of(aligned, "650") == [("650 #0 $a Cats", "650 #0 $a Cats", "650 #0 $a Cats", "same", "same"),
                                       (None, "650 #0 $a Dogs", None, "added", "removed")]
    assert rows_of(aligned, "655") == [(None, None, "655 #7 $a Fiction", None, "added")]
    assert rows_of(aligned, "LDR")[0][3:] == ("same", "same")


def test_align_says_what_compare_says():
    before = record(data("300", ("a", "1 volume")), data("500", ("a", "An old note")))
    post = record(control("008", "261203s2026    nyu           000 0 eng  "), data("050", ("a", "PS3"), ind=" 4"),
                  data("300", ("a", "100 pages")), data("650", ("a", "Dogs"), ind=" 0"), leader="00000nam a2200000 i 4500")
    folio = record(control("008", "261203s2026    nyua          000 0 eng  "), data("050", ("a", "PS3"), ind="00"),
                   data("300", ("a", "100 pages ;")), data("500", ("a", "An old note")), leader="00000cam a2200000 c 4500")
    aligned = compare.align(before, post, folio)
    key = lambda d: sorted((k, str(v)) for k, v in d.items())
    assert sorted(key(d) for r in aligned for d in r["differences"]) == sorted(key(d) for d in compare.compare(post, folio, before))
    assert [d["details"] for d in aligned[0]["differences"]] == [["05 n → c"], ["18 i → c"]] and aligned[0]["after"] == "changed"
    added = next(r for r in aligned if r["tag"] == "500")
    assert added["differences"][0]["change"] == "added" and added["differences"][0]["asBefore"] is True


def test_align_only_the_leader_positions_that_count():
    post, folio = record(leader="01234cam a2200301 i 4500"), record(leader="09999cam a2200999 i 4500")
    assert [(r["tag"], r["after"], r["differences"]) for r in compare.align(None, post, folio)] == [("LDR", "same", [])]


def test_align_without_one_of_the_records():
    post = record(data("245", ("a", "A title"), ind="10"))
    only_post = compare.align(None, post, None)
    assert rows_of(only_post, "245") == [(None, "245 10 $a A title", None, None, None)]
    assert all(r["differences"] == [] for r in only_post)
    no_post = compare.align(record(data("245", ("a", "A title"), ind="10")), None, record(data("245", ("a", "A title :"), ind="10")))
    assert rows_of(no_post, "245") == [("245 10 $a A title", None, "245 10 $a A title :", None, None)]
    assert all(r["differences"] == [] for r in no_post)
    assert compare.align(None, None, None) == []


def test_align_keeps_every_field_once():
    twice = data("650", ("a", "Cats"), ind=" 0")
    before, post, folio = record(twice, twice), record(twice), record(twice, twice, twice)
    aligned = [r for r in compare.align(before, post, folio) if r["tag"] == "650"]
    assert [sum(r[name] is not None for r in aligned) for name in ("before", "post", "folio")] == [2, 1, 3]
    assert rows_of(aligned, "650")[0] == ("650 #0 $a Cats",) * 3 + ("same", "same")


def test_align_knows_a_heading_that_was_given_its_identifier():
    before = record(data("650", ("a", "Cats"), ind=" 0"), data("650", ("a", "Psychic trauma"), ind=" 0"))
    post = record(data("650", ("a", "Psychic trauma"), ("0", "http://id.loc.gov/authorities/subjects/sh85108442"), ind=" 0"),
                  data("650", ("a", "Cats"), ("0", "http://id.loc.gov/authorities/subjects/sh85021262"), ind=" 0"))
    aligned = compare.align(before, post, None)
    assert [(r["before"][3][0][1], r["post"][3][0][1], r["marva"]) for r in aligned if r["tag"] == "650"] == [
        ("Psychic trauma", "Psychic trauma", "changed"), ("Cats", "Cats", "changed")]

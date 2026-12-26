"""Tests for the DOAB OAI-PMH parser (#14819).

The fixtures under ``samples/doab/`` are REAL OAI-PMH responses from
directory.doabooks.org (``metadataPrefix=xoai``), captured 2026-12-12. The two
ListRecords pages are trimmed to a handful of records, keeping the real
``resumptionToken`` element; the records themselves are unmodified. They are the
upstream-shape sentinels: if DOAB changes its xoai layout, these tests break in
CI instead of a harvest silently staging nothing. Error-path inputs (a DTD, a
``badResumptionToken`` error, malformed XML) are small synthetic strings defined
inline and marked as such.
"""

import dataclasses
import datetime as dt
import unicodedata
from pathlib import Path

import lxml.etree as ET
import pytest

from openlibrary.bookworm.adapters import doab
from openlibrary.bookworm.adapters.doab import (
    Bitstream,
    DoabOaiError,
    clean_contributor_name,
    handle_from_oai_identifier,
    normalize_doi,
    normalize_languages,
    normalize_publish_date,
    parse_oai_page,
    parse_pages,
    select_authors,
    select_cover,
    select_isbns,
    select_title,
    strip_classification_prefix,
    subjects_from,
    to_import_record,
)
from openlibrary.bookworm.opds import OPEN_ACCESS_REL
from openlibrary.core.acquisitions import _is_safe_url
from openlibrary.plugins.importapi.import_validator import CompleteBook, FeedSourcedBook, import_validator

SAMPLES = Path(__file__).parent.parent / "samples" / "doab"


def _page(name: str) -> doab.OaiPage:
    return parse_oai_page((SAMPLES / name).read_bytes())


FIRST_PAGE = _page("listrecords_first_page.xml")


def _record(number: str) -> doab.DoabRecord:
    """A record by handle number, from the first page or its own GetRecord fixture."""
    handle = f"20.500.12854/{number}"
    for record in FIRST_PAGE.records:
        if record.handle == handle:
            return record
    return _page(f"getrecord_{number}.xml").records[0]


def _oai(body: str) -> bytes:
    # synthetic: a minimal OAI-PMH envelope around `body`
    return f'<?xml version="1.0" encoding="UTF-8"?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">{body}</OAI-PMH>'.encode()


# --- Page parsing ---


def test_parse_first_page_reads_records_deleted_and_token():
    handles = [r.handle.removeprefix("20.500.12854/") for r in FIRST_PAGE.records]
    assert handles == ["62823", "101067", "42183", "129910", "80031", "181229", "98470", "56611"]
    assert FIRST_PAGE.deleted == ["20.500.12854/79864"]
    assert FIRST_PAGE.resumption_token == "xoai///com_20.500.12854_5/100"
    assert FIRST_PAGE.complete_list_size == 73892


def test_parse_last_page_has_no_token():
    page = _page("listrecords_last_page.xml")
    assert page.resumption_token is None
    assert page.complete_list_size == 73892
    assert [r.handle for r in page.records] == ["20.500.12854/44622", "20.500.12854/172394"]
    assert page.deleted == ["20.500.12854/75714"]


def test_norecordsmatch_is_an_empty_page():
    assert _page("norecordsmatch.xml") == doab.OaiPage([], [], None, 0)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ('<error code="badResumptionToken">expired</error>', "badResumptionToken"),
        ('<error code="idDoesNotExist">No matching identifier</error>', "idDoesNotExist"),  # GetRecord on an unknown handle
        ("<error>something broke</error>", "unknown"),
    ],
)
def test_oai_error_raises_with_its_code(body, code):
    # synthetic
    with pytest.raises(DoabOaiError) as excinfo:
        parse_oai_page(_oai(body))
    assert excinfo.value.code == code


def test_non_oai_root_raises():
    # synthetic
    with pytest.raises(DoabOaiError):
        parse_oai_page(b"<html><body>Service unavailable</body></html>")


@pytest.mark.parametrize("content", [b"<OAI-PMH><ListRecords>", b""])
def test_malformed_xml_raises(content):
    # synthetic
    with pytest.raises(ET.XMLSyntaxError):
        parse_oai_page(content)


def test_page_without_a_resumption_token_element():
    # synthetic: a one-page answer may omit <resumptionToken> entirely
    page = parse_oai_page(_oai("<ListRecords></ListRecords>"))
    assert page == doab.OaiPage([], [], None, None)


def test_resumption_token_with_non_numeric_size():
    # synthetic
    for size in ("lots", "²", "-1", ""):
        page = parse_oai_page(_oai(f'<ListRecords><resumptionToken completeListSize="{size}">abc</resumptionToken></ListRecords>'))
        assert page.resumption_token == "abc"
        assert page.complete_list_size is None


def test_bad_records_are_skipped_and_logged(caplog):
    # synthetic: no header; unreadable identifier; no metadata; deleted with an unreadable identifier
    body = (
        "<ListRecords>"
        "<record><metadata/></record>"
        "<record><header><identifier>oai:elsewhere.org:1</identifier></header></record>"
        "<record><header><identifier>oai:directory.doabooks.org:20.500.12854/1</identifier></header></record>"
        '<record><header status="deleted"><identifier>junk</identifier></header></record>'
        "</ListRecords>"
    )
    page = parse_oai_page(_oai(body))
    assert page.records == []
    assert page.deleted == []
    assert len(caplog.records) == 4


def test_dtd_is_rejected_and_entities_never_expand():
    # synthetic: an entity-expansion payload
    payload = b"""<?xml version="1.0"?>
<!DOCTYPE OAI-PMH [<!ENTITY boom "BOOM"><!ENTITY b2 "&boom;&boom;&boom;">]>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><error code="x">&b2;</error></OAI-PMH>"""
    with pytest.raises(ValueError, match="DTD"):
        parse_oai_page(payload)


@pytest.mark.parametrize(
    ("number", "start"),
    [
        ("101067", "La peur est indissociable"),  # no dc abstract, only the other-language one
        ("84645", "How can access to machine-generated"),  # both: the dc abstract wins
    ],
)
def test_description_falls_back_to_the_other_language_abstract(number, start):
    assert to_import_record(_record(number))["description"].startswith(start)


def test_title_does_not_pick_up_the_alternative_title():
    record = _record("101067")
    assert record.titles == ("La peur chez les Grecs",)
    assert record.alternative_titles == ("Usages et représentations de l\u2019Antiquité à l\u2019ère chrétienne",)


@pytest.mark.parametrize(
    ("oai_id", "expected"),
    [
        ("oai:directory.doabooks.org:20.500.12854/62823", "20.500.12854/62823"),
        ("oai:directory.doabooks.org:20.500.12854/178529.2", "20.500.12854/178529.2"),
        ("oai:library.oapen.org:20.500.12657/1", None),
        ("oai:directory.doabooks.org:junk", None),
        ("oai:directory.doabooks.org:20.500.12854/1.", None),
        ("oai:directory.doabooks.org:20.500.12854/1..2", None),
        (None, None),
    ],
)
def test_handle_from_oai_identifier(oai_id, expected):
    assert handle_from_oai_identifier(oai_id) == expected


# --- Mapping ---


def test_to_import_record_real_record_round_trip():
    record = to_import_record(_record("62823"))
    assert record is not None
    assert record.pop("description").startswith("Today as in the past, perhaps no other great culture")
    assert record == {
        "title": "A World of Nourishment",
        "source_records": ["doab:20.500.12854/62823"],
        "authors": [{"name": "Cinzia Pieruccini"}, {"name": "Paola M. Rossi"}],
        "identifiers": {"doab": ["20.500.12854/62823"]},
        "publishers": ["Ledizioni"],
        "publish_date": "2016",
        "languages": ["eng"],
        "number_of_pages": 352,
        "series": ["Consonanze"],
        "cover": "https://directory.doabooks.org/bitstream/handle/20.500.12854/62823/Pieruccini_cover_rotomail.jpg?sequence=1",
        "acquisitions": [
            {
                "provider_name": "doab",
                "local_id": "20.500.12854/62823",
                "data": {
                    "access": "open-access",
                    "url": "http://www.ledizioni.it/stag/wp-content/uploads/2018/06/World_Nour_web1.pdf",
                    "source_url": "https://directory.doabooks.org/handle/20.500.12854/62823",
                    "license": "CC-BY-NC-SA",
                    "license_url": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
                    "link": {
                        "href": "http://www.ledizioni.it/stag/wp-content/uploads/2018/06/World_Nour_web1.pdf",
                        "rel": OPEN_ACCESS_REL,
                    },
                },
            }
        ],
    }
    assert _is_safe_url(record["acquisitions"][0]["data"]["link"]["href"])


def test_editor_only_record_uses_editors_with_role():
    record = to_import_record(_record("101067"))
    assert record is not None
    assert record["authors"] == [
        {"name": "Patera, Maria", "role": "Editor"},
        {"name": "Perentidis, Stavros", "role": "Editor"},
        {"name": "Wallensten, Jenny", "role": "Editor"},
    ]


def test_editor_only_record_dropped_when_policy_off(monkeypatch):
    assert select_authors(_record("101067"), editors_as_authors=False) == []
    monkeypatch.setattr(doab, "EDITORS_AS_AUTHORS", False)
    assert to_import_record(_record("101067")) is None
    # Editors marked in the author field are not governed by the policy.
    assert to_import_record(_record("49594"))["authors"] == [{"name": "Charlene Elliott", "role": "Editor"}]


def test_editors_are_not_added_when_there_are_authors():
    record = dataclasses.replace(_record("62823"), editors=("Someone, Else",))
    assert select_authors(record) == [{"name": "Cinzia Pieruccini"}, {"name": "Paola M. Rossi"}]


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("56611", ["Ramon Arnabat Mata", "Montserrat Duch Plana"]),  # codespell:ignore
        ("49594", ["Charlene Elliott"]),
        ("48458", ["Heck, Bernhard", "Mayer, Michael"]),
    ],
)
def test_editor_marked_author_names_get_the_editor_role(number, expected):
    assert select_authors(_record(number)) == [{"name": name, "role": "Editor"} for name in expected]


@pytest.mark.parametrize(
    ("authors", "expected"),
    [
        # Shaped like 46701: one plural marker on the last of several author fields.
        (("Ijsewijn, Jozef", "Roegiers, Jan", "Tournoy, Gilbert (eds)"), [("Ijsewijn, Jozef", True), ("Roegiers, Jan", True), ("Tournoy, Gilbert", True)]),
        (("Edited by Jane Doe, John Roe, Ann Poe",), [("Jane Doe", True), ("John Roe", True), ("Ann Poe", True)]),
        (("Doe, Jane", "Roe, Rick (ed.)"), [("Doe, Jane", False), ("Roe, Rick", True)]),
        (("Doe, Jane", "Roe, Rick (ed.)", "Poe, Ann (eds)"), [("Doe, Jane", False), ("Roe, Rick", True), ("Poe, Ann", True)]),
        (("Doe, Jane", "Doe, Jane (ed.)", "doe, jane"), [("Doe, Jane", True)]),
    ],
)
def test_editor_markers_across_author_fields(authors, expected):
    record = dataclasses.replace(_record("62823"), authors=authors)  # synthetic
    assert select_authors(record) == [{"name": n, "role": "Editor"} if ed else {"name": n} for n, ed in expected]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Doe, Jane (ed.)", "Doe, Jane"),
        ("Doe, Jane (Eds.)", "Doe, Jane"),
        ("Doe, Jane (eds)", "Doe, Jane"),
        ("Doe, Jane [Hrsg.]", "Doe, Jane"),
        ("Doe, Jane (editor)", "Doe, Jane"),
        # Seen in DOAB:
        ("Georges Martin (dir.)", "Georges Martin"),
        ("Pérez, Ana (Coord.)", "Pérez, Ana"),
        ("Silva, João (org.)", "Silva, João"),
        ("Rossi, Anna (a cura di)", "Rossi, Anna"),
        ("Doe, Jane (ed. lit.)", "Doe, Jane"),
        ("Dirk, Hans", "Dirk, Hans"),
        ("Org, Jan", "Org, Jan"),
        ("Edwards, Ed", "Edwards, Ed"),
        ("  Doe,   Jane  ", "Doe,   Jane"),
        ("(ed.)", ""),
        # Leading markers
        ("edited by  Jane Doe", "Jane Doe"),
        ("Ed. by Jane Doe", "Jane Doe"),
        ("Hrsg. von Max Muster", "Max Muster"),
        ("Sous la direction de Jean Dupont", "Jean Dupont"),
        ("A cura di Anna Rossi", "Anna Rossi"),
        ("Edited by", ""),
        ("Edited by Jane Doe (ed.)", "Jane Doe"),
        ("Edited byron, Lord", "Edited byron, Lord"),
        ("Editor, Jane", "Editor, Jane"),
    ],
)
def test_clean_contributor_name(raw, expected):
    assert clean_contributor_name(raw) == expected


def test_authors_that_clean_to_nothing_fall_back_to_editors():
    record = dataclasses.replace(_record("62823"), authors=("(ed.)",), editors=("Roe, Rick",))  # synthetic
    assert select_authors(record) == [{"name": "Roe, Rick", "role": "Editor"}]


def _authors(number):
    return [a["name"] for a in to_import_record(_record(number))["authors"]]


def test_glued_name_pairs_are_split_in_real_record():
    # 54326 packs eleven people into one field with no separator between pairs.
    names = _authors("54326")
    assert len(names) == 11
    assert names[:3] == ["Breun, Patrick", "Comes, Tina", "Doll, Claus"]  # codespell:ignore
    assert names[-1] == "Unholzer, Matthias"


def test_natural_order_list_is_split_in_real_record():
    assert _authors("52199") == ["Val\u00e9rie Boussard", "Delphine Mercier", "Pierre Tripier"]


def test_organisation_with_commas_is_kept_whole_in_real_record():
    (name,) = _authors("43635")
    assert name.startswith("AIDS and Human Rights Research Unit, a collaboration between")
    assert name.endswith("University of Pretoria")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # A single inverted name is never split, whatever its capitals.
        ("McFadden, James", ["McFadden, James"]),
        ("DaVanzo, Julie", ["DaVanzo, Julie"]),
        ("Doe, Jane", ["Doe, Jane"]),
        ("Heidi A. McKee", ["Heidi A. McKee"]),
        # Glued pairs
        ("Buchwald, HagenElstermann, Matthes", ["Buchwald, Hagen", "Elstermann, Matthes"]),  # seen in DOAB (57198)
        ("Doe, JaneMcFadden, James", ["Doe, JaneMcFadden, James"]),  # a cut inside McFadden: kept whole
        ("Doe, Jane (ed.)Roe, Rick (ed.)", ["Doe, Jane (ed.)", "Roe, Rick (ed.)"]),
        # Natural-order lists
        ("Michèle Kail, Michel Fayol, Maya Hickmann (dir.)", ["Michèle Kail", "Michel Fayol", "Maya Hickmann"]),  # seen in DOAB (41103)
        ("Heidi A. McKee, Dànielle Nicole DeVoss, Jane Doe", ["Heidi A. McKee", "Dànielle Nicole DeVoss", "Jane Doe"]),
        # Not lists
        ("Smith, John, Jr.", ["Smith, John, Jr."]),
        ("Ministry of Health, Kenya, 2019 Report", ["Ministry of Health, Kenya, 2019 Report"]),
    ],
)
def test_split_packed_names(raw, expected):
    assert doab.split_packed_names(raw) == expected


def test_no_author_or_editor_returns_none():
    assert to_import_record(_record("58032")) is None


def test_without_title_returns_none():
    record = dataclasses.replace(_record("62823"), titles=())  # synthetic
    assert to_import_record(record) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("A &amp; B", "A & B"),
        ("It&#8217;s", "It\u2019s"),
        ("Tom & Jerry", "Tom & Jerry"),
        ("x&nbsp;y", "x y"),
        ("e\u0301te\u0301", "\u00e9t\u00e9"),  # decomposed accents -> NFC
        ("\ufeffcaricatures", "caricatures"),  # seen in DOAB (144525): BOM
        ("Opti\u00admierung", "Optimierung"),  # soft hyphen
        ("a\u200bb\u2060c", "abc"),  # zero-width space, word joiner
        ("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"),  # Persian ZWNJ kept
        ("\U0001f469\u200d\U0001f52c", "\U0001f469\u200d\U0001f52c"),  # emoji ZWJ kept
        ("Krahula Dole\u017e\u0131\u0301, Linda", "Krahula Dole\u017e\u0131\u0301, Linda"),  # seen in DOAB: no composed form exists
        ("  two   spaces ", "two spaces"),
    ],
)
def test_text_cleanup(raw, expected):
    assert doab._text(raw) == expected


def test_named_entity_decoded_in_real_title():
    assert select_title(_record("56729"))[0] == "Il potere e le libert\u00e0. Il percorso di un costituzionalista"


def test_real_names_are_nfc():
    names = [a["name"] for a in to_import_record(_record("148511"))["authors"]]
    assert "D\u00f6derlein, Sebastian" in names
    assert all(n == unicodedata.normalize("NFC", n) for n in names)


def test_soft_hyphen_removed_from_real_title():
    assert "\u00ad" not in select_title(_record("48458"))[0]


def test_pagination_and_licence_text_are_cleaned():
    xml = (SAMPLES / "getrecord_84645.xml").read_bytes()  # synthetic edits to a real record
    xml = xml.replace(b'<field name="value">475</field>', b'<field name="value">XII,&amp;nbsp;475\xc2\xad p.</field>')
    xml = xml.replace(b'<field name="rights">CC-BY</field>', b'<field name="rights">CC&amp;#8209;BY\xe2\x80\x8b</field>')
    record = parse_oai_page(xml).records[0]
    assert parse_pages(record.pages) == (None, "XII, 475 p.")
    assert doab.build_acquisition(record)["data"]["license"] == "CC\u2011BY"


def test_title_skips_a_value_with_no_letters():
    # Seen in DOAB (20.500.12854/63019): the first dc.title value is a lone "«".
    record = dataclasses.replace(_record("62823"), titles=("«", "« Extrême » ?"), alternative_titles=())
    assert select_title(record) == ("« Extrême » ?", None)
    assert to_import_record(dataclasses.replace(record, titles=("«", " "))) is None


@pytest.mark.parametrize(
    ("alternatives", "expected"),
    [
        ((), None),
        (("A subtitle",), "A subtitle"),
        (("One", "Two"), None),
        (("a world of nourishment",), None),
    ],
)
def test_subtitle_only_when_exactly_one_alternative(alternatives, expected):
    record = dataclasses.replace(_record("62823"), alternative_titles=alternatives)
    assert select_title(record) == ("A World of Nourishment", expected)


def test_select_isbns_uses_only_the_bitstream_isbn():
    assert select_isbns(_record("101067")) == ([], ["9782753591905"])
    # Two THUMBNAIL bitstreams, ISBN (hyphenated) only on the second.
    assert select_isbns(_record("98470")) == ([], ["9788097337285"])
    # No bitstream ISBN: no ISBN, even though the record lists a print one.
    assert select_isbns(_record("62823")) == ([], [])
    assert select_isbns(_record("80031")) == (["9616500929"], [])
    bad = dataclasses.replace(_record("101067"), thumbnails=(Bitstream(None, None, None, "9788867055431", None, None),))  # synthetic: bad check digit
    assert select_isbns(bad) == ([], [])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("978-88-6705-543-2", "9788867055432"),
        ("8-6705-543-X", None),  # synthetic: wrong check digit
        ("0-306-40615-2", "0306406152"),
        ("080442957x", "080442957X"),  # lower-case X check digit
        ("1234567890128", None),  # valid EAN-13 checksum but not a book (no 978/979 prefix)
        ("", None),
        ("ISBN", None),
    ],
)
def test_valid_isbn(raw, expected):
    assert doab._valid_isbn(raw) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("10.5772/66585", "10.5772/66585"),
        ("http://dx.doi.org/10.5771/9783845290621", "10.5771/9783845290621"),
        ("https://doi.org/10.4000/books.pur.190788", "10.4000/books.pur.190788"),
        ("doi:10.5772/66585", "10.5772/66585"),
        ("DOI: 10.5772/66585", "10.5772/66585"),
        ("https://www.doi.org/10.5772/66585", "10.5772/66585"),
        ("doi.org/10.5771/9783748918172", "10.5771/9783748918172"),  # seen in DOAB
        ("10.6093/ 978-88-6887-055-3", None),  # seen in DOAB: stray space; not guessed at
        ("0.54103/milanoup.202", None),  # seen in DOAB: truncated
        ("  10.5772/66585  ", "10.5772/66585"),
        ("10.5772/", None),
        ("10.12/abc", None),
        ("", None),
        ("not a doi", None),
    ],
)
def test_normalize_doi(value, expected):
    assert normalize_doi(value) == expected


def test_normalize_languages():
    assert normalize_languages(["cat", "SPA", "und", "mul", "zxx", "", "cat"]) == ["cat", "spa"]
    # import.schema.json allows only three-letter codes; free text would fail the whole import.
    assert normalize_languages(["en", " Fre ", "English", "e", "eng-US"]) == ["fre"]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (["2016"], "2016"),
        (["2025-01"], "2025-01"),
        (["2020-12-21"], "2020-12-21"),
        (["20230101"], "2023-01-01"),
        (["ca. 1998"], "1998"),
        (["n.d."], None),
        (["n.d.", "2019"], "2019"),  # first unusable, second used
        (["2023-13-45"], "2023"),  # impossible month/day keeps the year
        (["20231399"], "2023"),
        (["2023-02-29"], "2023"),  # not a leap year
        (["2024-02-29"], "2024-02-29"),
        (["202301"], "2023"),  # YYYYMM is ambiguous
        (["1234"], None),  # implausible year
        (["  2016  "], "2016"),
        (["2016", "2017"], "2016"),
        ([], None),
    ],
)
def test_normalize_publish_date(values, expected):
    assert normalize_publish_date(values) == expected


@pytest.mark.parametrize(("offset", "kept"), [(0, True), (1, False)])
def test_future_publish_year_is_dropped_but_the_record_kept(offset, kept):
    # add_book raises PublishedInFutureYear for any year after this one.
    issued = str(dt.date.today().year + offset)
    record = to_import_record(dataclasses.replace(_record("62823"), issued=(issued,)))  # synthetic
    assert record is not None
    assert ("publish_date" in record) is kept


def test_real_yyyymmdd_date_is_reformatted():
    assert to_import_record(_record("181229"))["publish_date"] == "2023-01-01"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (["352"], (352, None)),
        (["VIII, 166 p."], (None, "VIII, 166 p.")),
        (["0"], (None, None)),
        (["100000"], (None, None)),
        (["", "  ", "200"], (200, None)),
        (["²"], (None, "²")),  # isdigit() is True but int() raises
        (["\uff11\uff12\uff13"], (None, "\uff11\uff12\uff13")),  # full-width digits
        ([], (None, None)),
    ],
)
def test_parse_pages(values, expected):
    assert parse_pages(values) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("thema EDItEUR::M Medicine and Nursing::MJ Clinical and internal medicine::MJG Endocrinology", "Endocrinology"),
        (
            "bic Book Industry Communication::G Reference, information & interdisciplinary subjects::GP Research & information: general",
            "Research & information: general",
        ),
        ("Economics", "Economics"),
        ("thema EDItEUR::M Medicine::MJG", None),  # a code-only leaf
        ("thema EDItEUR::M Medicine::MJCJ2 AIDS", "AIDS"),  # synthetic: an all-caps label after the code
        ("LNB", None),  # bare Thema codes, seen in DOAB
        ("1.2", None),
        ("COVID-19", "COVID-19"),
        ("thema EDItEUR::M Medicine::", None),
        ("  ", None),
    ],
)
def test_strip_classification_prefix(value, expected):
    assert strip_classification_prefix(value) == expected


def test_subjects_from_orders_and_dedupes_and_splits_semicolons():
    record = dataclasses.replace(  # synthetic
        _record("62823"),
        classifications=("thema EDItEUR::M Medicine::MJG Endocrinology",),
        keywords=("endocrinology; hormones", "Hormones"),
    )
    assert subjects_from(record) == ["Endocrinology", "hormones"]


def test_series_number_from_real_record():
    assert to_import_record(_record("84645"))["series"] == ["Recht und Digitalisierung | Digitization and the Law -- Band 6"]


@pytest.mark.parametrize(
    ("series", "numbers", "expected"),
    [
        (("Physiology",), ("27",), ["Physiology -- 27"]),
        (("Physiology",), ("BK-0018-1609",), ["Physiology -- BK-0018-1609"]),  # a report number has digits
        (("Elements in Public Policy",), ("EPPO",), ["Elements in Public Policy"]),  # a series code, not a volume
        ((), ("1. Auflage 2021",), []),  # seen in DOAB: a number with no series
        (("A", "B"), ("3",), ["A", "B"]),  # which series it belongs to is unknown
        (("A",), ("3", "4"), ["A"]),
        (("none",), ("3",), []),
        (("A", "none"), ("3",), ["A -- 3"]),
        (("A",), (), ["A"]),
        (("NONE",), (), []),
    ],
)
def test_select_series(series, numbers, expected):
    record = dataclasses.replace(_record("62823"), series=series, series_numbers=numbers)  # synthetic
    assert doab.select_series(record) == expected


# --- Cover ---


BASE = "https://directory.doabooks.org/bitstream"


def test_cover_uses_the_direct_handle_url():
    # The listed URL 301-redirects to this form; asking for it directly skips the redirect.
    assert select_cover(_record("62823")) == f"{BASE}/handle/20.500.12854/62823/Pieruccini_cover_rotomail.jpg?sequence=1"
    assert select_cover(_record("178529.2")) == f"{BASE}/handle/20.500.12854/178529.2/3D_978-1-968794-04-0.jpeg?sequence=2"


def test_cover_with_encoded_question_mark_keeps_it_encoded():
    # DOAB's redirect for this listed URL decodes %3f and 404s; the direct form fetches the PNG.
    assert select_cover(_record("58032")) == f"{BASE}/handle/20.500.12854/58032/Regulation_by_noncoding_RNAs.png%3f200603?sequence=1"


def test_pdf_thumbnail_gives_no_cover():
    assert select_cover(_record("166454")) is None


def test_first_usable_thumbnail_wins():
    # synthetic: a PDF first, then two images
    urls = (f"{BASE}/20.500.12854/62823/1/book.pdf", f"{BASE}/20.500.12854/62823/2/a.png", f"{BASE}/20.500.12854/62823/3/b.jpg")
    record = dataclasses.replace(_record("62823"), thumbnails=tuple(Bitstream(u, "image/jpeg", None, None, None, None) for u in urls))
    assert select_cover(record) == f"{BASE}/handle/20.500.12854/62823/a.png?sequence=2"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{BASE}/20.500.12854/62823/1/COVER.JPG", f"{BASE}/handle/20.500.12854/62823/COVER.JPG?sequence=1"),
        (
            f"{BASE}/20.500.12854/62823/1/Calidad%20de%20la%20educaci%c3%b3n.webp",
            f"{BASE}/handle/20.500.12854/62823/Calidad%20de%20la%20educaci%c3%b3n.webp?sequence=1",
        ),
        (f"{BASE}/20.500.12854/62823/12/x.gif", f"{BASE}/handle/20.500.12854/62823/x.gif?sequence=12"),
        # Another record's cover is never borrowed.
        (f"{BASE}/20.500.12854/99999/1/x.jpg", None),
        (f"{BASE}/20.500.12854/62823.2/1/x.jpg", None),
        # Wrong scheme, host or path.
        ("http://directory.doabooks.org/bitstream/20.500.12854/62823/1/x.jpg", None),
        ("https://directory.doabooks.org.evil.example/bitstream/20.500.12854/62823/1/x.jpg", None),
        ("https://DIRECTORY.doabooks.org/bitstream/20.500.12854/62823/1/x.jpg", None),
        (f"{BASE}/20.500.12855/62823/1/x.jpg", None),
        (f"{BASE}/handle/20.500.12854/62823/x.jpg?sequence=1", None),  # already-direct form is not what DOAB lists
        (f"{BASE}/20.500.12854/62823/x.jpg", None),  # no sequence
        # coverstore's allow-list (tested in coverstore/tests) rejects what isn't an image.
        (f"{BASE}/20.500.12854/62823/1/x.jpg.pdf", None),
        ("", None),
        (None, None),
    ],
)
def test_doab_cover_url(url, expected):
    # synthetic URLs
    assert doab.doab_cover_url(url, "20.500.12854/62823") == expected


def test_versioned_handle_does_not_take_the_unversioned_cover():
    assert doab.doab_cover_url(f"{BASE}/20.500.12854/178529/2/x.jpg", "20.500.12854/178529.2") is None


def test_cover_dropped_when_coverstore_would_reject(monkeypatch):
    monkeypatch.setattr(doab, "is_allowed_cover_url", lambda url: False)
    assert "cover" not in to_import_record(_record("62823"))


# --- Acquisitions ---


def test_no_acquisition_without_download_url():
    assert "acquisitions" not in to_import_record(_record("171801"))


@pytest.mark.parametrize(("number", "licence"), [("101067", "Other open license"), ("42183", None)])
def test_every_book_with_a_download_link_is_open_access(number, licence):
    (acquisition,) = to_import_record(_record(number))["acquisitions"]
    assert acquisition["data"]["access"] == "open-access"
    assert acquisition["data"].get("license") == licence


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("doi.org/10.5771/9783748918172", "https://doi.org/10.5771/9783748918172"),  # seen in DOAB (111566)
        (" https://library.oapen.org/x.pdf ", "https://library.oapen.org/x.pdf"),
        (
            "https://intech-files.s3.amazonaws.com/a/0016977_Authors_Book (2026-07-24 10:42:00).pdf",
            "https://intech-files.s3.amazonaws.com/a/0016977_Authors_Book%20(2026-07-24%2010:42:00).pdf",
        ),  # seen in DOAB (181180)
        ("ftp://example.org/book.pdf", None),
        ("javascript:alert(1)", None),
        ("/relative/book.pdf", None),
        ("https://", None),
        ("https:///x.pdf", None),
        ("https://a\tb.pdf", None),
        ("http://[::1/x.pdf", None),
    ],
)
def test_download_url(url, expected):
    # synthetic, apart from the two DOAB shapes
    record = dataclasses.replace(_record("129910"), thumbnails=tuple(dataclasses.replace(b, download_url=url) for b in _record("129910").thumbnails))
    acquisitions = to_import_record(record).get("acquisitions") or [{"data": {}}]
    assert acquisitions[0]["data"].get("url") == expected


def test_acquisition_licence_comes_from_the_linked_bitstream():
    # synthetic: the first bitstream has no file; the second has the file and its own licence
    record = dataclasses.replace(
        _record("62823"),
        thumbnails=(
            Bitstream(None, "image/jpeg", None, None, "All rights reserved", None),
            Bitstream(None, "image/jpeg", "https://library.oapen.org/x.pdf", None, "CC-BY", "https://creativecommons.org/licenses/by/4.0/"),
        ),
    )
    (acquisition,) = to_import_record(record)["acquisitions"]
    assert acquisition["data"]["url"] == "https://library.oapen.org/x.pdf"
    assert acquisition["data"]["license"] == "CC-BY"


# --- Validator compatibility (no database) ---


def _mappable_records():
    records = [r for path in sorted(SAMPLES.glob("*.xml")) for r in _page(path.name).records]
    return [rec for r in records if (rec := to_import_record(r))]


def test_every_fixture_record_passes_feed_sourced_book():
    records = _mappable_records()
    assert len(records) == 21
    for record in records:
        FeedSourcedBook.model_validate(record)
        assert record["source_records"][0].split(":")[0] in record["identifiers"]


def test_import_validator_accepts_doab_when_registered(monkeypatch):
    monkeypatch.setattr(import_validator, "_registered_feed_providers", staticmethod(lambda: {"doab"}))
    record = to_import_record(_record("62823"))
    del record["publishers"]  # so neither CompleteBook nor StrongIdentifierBook applies
    assert import_validator().validate(record) is True


def test_complete_record_validates_even_unregistered():
    CompleteBook.model_validate(to_import_record(_record("62823")))

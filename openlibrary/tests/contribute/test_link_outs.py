"""The task page's lookup links: the field's standing sources, plus the ones the record brings in."""

from types import SimpleNamespace

from openlibrary.contribute.field_guides import book_tip, build_author_link_outs, build_link_outs, get_field_guides, is_speculative, scan_access, scan_tip
from openlibrary.plugins.openlibrary import contribute

ISBN = "9780441172719"


def labels(links):
    return [link.label for link in links]


def test_the_standing_sources_open_on_the_isbn():
    links = build_link_outs(get_field_guides()["number_of_pages"], ISBN)
    assert labels(links) == ["Google Books", "WorldCat", "Amazon"]
    assert all(ISBN in link.url for link in links)


def test_science_fiction_and_fantasy_lead_with_isfdb():
    guides = get_field_guides()
    links = build_link_outs(guides["number_of_pages"], ISBN, speculative=True)
    assert labels(links)[0] == "ISFDB"
    assert links[0].url.endswith(f"arg={ISBN}&type=ISBN")
    assert links[0].tip
    # Only the fields ISFDB answers ask for it.
    assert "ISFDB" not in labels(build_link_outs(guides["languages"], ISBN, speculative=True))


def test_subjects_and_genre_names_say_whether_a_work_is_speculative():
    assert is_speculative(["Fiction", "Science Fiction & Fantasy"])
    assert is_speculative(["Fantasy fiction"])
    assert is_speculative(["Fiction, science fiction, general"])
    assert not is_speculative(["Fiction", "Science", "History of science"])


def test_an_lccn_brings_the_record_and_drops_the_catalog_search():
    links = build_link_outs(get_field_guides()["publishers"], ISBN, lccn="99462492", speculative=True)
    assert labels(links) == ["Library of Congress record", "ISFDB", "WorldCat", "Google Books"]
    assert links[0].url == "https://lccn.loc.gov/99462492"
    # Without one, the catalog search stays and leads.
    assert labels(build_link_outs(get_field_guides()["publishers"], ISBN)) == ["Library of Congress", "WorldCat", "Google Books"]
    # A page count isn't read off the record, so the LCCN changes nothing there.
    assert "Library of Congress record" not in labels(build_link_outs(get_field_guides()["number_of_pages"], ISBN, lccn="99462492"))


def test_an_edition_without_an_isbn_gets_title_and_author_searches():
    links = build_link_outs(get_field_guides()["publishers"], None, title="The Dispossessed", authors="Ursula K. Le Guin", speculative=True)
    assert labels(links) == ["ISFDB", "Library of Congress", "WorldCat", "Google Books"]
    assert "The+Dispossessed+Ursula+K.+Le+Guin" in links[2].url
    # ISFDB's title search takes the title alone.
    assert links[0].url.endswith("arg=The+Dispossessed&type=Fiction+Titles")
    assert build_link_outs(get_field_guides()["publishers"], None) == []


def scanned(collections, restricted=False, private=False, ocaid="evilthirst00pike"):
    """An edition stub with the archive.org answers scan_access reads."""
    return SimpleNamespace(
        get=lambda k, d=None: {"ocaid": ocaid}.get(k, d),
        get_ia_collections=lambda: collections,
        in_borrowable_collection=lambda: "inlibrary" in collections and not private,
        is_access_restricted=lambda: restricted,
        is_in_private_collection=lambda: private,
    )


def test_scan_access_follows_the_archive_org_collections():
    assert scan_access(scanned(["americana"])) == "public"
    assert scan_access(scanned(["inlibrary", "printdisabled"])) == "borrow"
    assert scan_access(scanned(["printdisabled"], restricted=True)) == ""
    assert scan_access(scanned(["inlibrary"], private=True)) == ""
    # No collections means archive.org didn't answer, so the scan may not open.
    assert scan_access(scanned([])) == ""
    assert scan_access(scanned(["americana"], ocaid=None)) == ""


def test_a_scan_leads_the_fields_it_answers_with_a_link():
    guides = get_field_guides()
    url = "https://archive.org/details/evilthirst00pike"
    tip = scan_tip(guides["publishers"], url, scanned(["americana"]))
    assert f'<a href="{url}" target="_blank"' in tip
    assert tip.startswith("<a ")
    assert "The scan</a>" in tip
    assert "borrow" not in tip
    # No scan, or a field the scan doesn't answer, adds nothing.
    assert scan_tip(guides["publishers"], "", scanned(["americana"])) == ""
    assert scan_tip(guides["oclc_numbers"], url, scanned(["americana"])) == ""
    assert scan_tip(guides["covers"], url, scanned(["americana"])) == ""


def test_a_scan_tip_matches_what_the_reader_can_open():
    guides = get_field_guides()
    url = "https://archive.org/details/evilthirst00pike"
    assert scan_tip(guides["number_of_pages"], url, scanned(["inlibrary"])).endswith("need to borrow it first.")
    # Print-disabled only: most readers get a preview at most, so no tip sends them there.
    assert scan_tip(guides["number_of_pages"], url, scanned(["printdisabled"], restricted=True)) == ""


def test_without_a_scan_the_tip_points_to_a_physical_copy():
    guides = get_field_guides()
    url = "https://archive.org/details/evilthirst00pike"
    assert "The scan</a>" in book_tip(guides["publish_date"], url, scanned(["americana"]))
    assert book_tip(guides["publish_date"], "", scanned(["americana"])).startswith("If you have the book")
    # Nothing printed in the book answers it.
    assert book_tip(guides["oclc_numbers"], "", scanned(["americana"])) == ""


def test_contributors_show_with_their_roles():
    edition = {
        "contributors": [SimpleNamespace(get=lambda k, d=None: {"name": "Ken Liu", "role": "Translator"}.get(k, d)), {"name": "Jane Doe"}],
        "contributions": ["Ken Liu (Translator)", "Stephan Martiniere (Cover artist)"],
    }
    assert contribute.format_contributors(edition) == "Ken Liu (Translator), Jane Doe, Stephan Martiniere (Cover artist)"
    assert contribute.format_contributors({}) == ""


def test_an_author_s_photo_is_looked_up_by_name_and_on_their_wikidata_item_when_linked():
    links = build_author_link_outs("Ursula K. Le Guin")
    assert labels(links) == ["Wikimedia Commons", "Wikipedia"]
    assert all("Ursula+K.+Le+Guin" in link.url for link in links)
    linked = build_author_link_outs("Ursula K. Le Guin", "Q181659")
    assert (labels(linked)[0], linked[0].url) == ("Wikidata", "https://www.wikidata.org/wiki/Q181659")

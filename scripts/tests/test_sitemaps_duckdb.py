import gzip
import sys
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock

import duckdb
import pytest

# The script imports _init_path (for its side effect), which only works from the scripts directory.
sys.modules["_init_path"] = MagicMock()

from scripts.data_parquet import with_columns
from scripts.dump_duckdb import main as write_dump
from scripts.sitemaps import sitemap, sitemaps_duckdb
from scripts.sitemaps.sitemaps_duckdb import compare, main, slug
from scripts.tests.test_cdump_duckdb import doc

UPTO = "2026-06-15"

TITLES = [
    "Plain title",
    "  padded\u00a0\u3000 ",
    'a/b?c:d@e&f=g+h$i,j<k>l#m%n"o{p}q|r\\s^t[u]v`w',
    "..",
    ".",
    "?..",
    "___",
    "x" * 150,
    "\U0001f469\u200d\U0001f467 " * 60,
    "tab\there",
    "Ünïcödé",
    "it's",
    "",
]


def slugs(titles):
    return duckdb.connect().execute("SELECT t, " + slug("t") + " FROM (SELECT unnest(?) AS t)", [titles]).fetchall()


@pytest.mark.parametrize(("title", "got"), slugs(TITLES))
def test_the_slug_is_the_one_sitemap_py_makes(title, got):
    # sitemap.py's TSV file drops the tabs that urlsafe leaves in
    assert got == sitemap.urlsafe(title.strip()).replace("\t", "")


def parquet_data(tmp_path, rows):
    directory = tmp_path / "data"
    directory.mkdir()
    con = duckdb.connect()
    con.execute("CREATE TABLE data (thing_id BIGINT, revision BIGINT, data VARCHAR)")
    con.executemany("INSERT INTO data VALUES (?, ?, ?)", rows)
    for i in range(2):
        con.execute(f"COPY ({with_columns(f'SELECT * FROM data WHERE thing_id % 2 = {i}')}) TO '{directory}/part-{i:05d}.parquet' (FORMAT parquet)")
    return f"{directory}/"


DOCS = [
    (1, 1, doc("/works/OL1W", title="Old title", modified="2026-01-01 00:00:00")),
    (1, 2, doc("/works/OL1W", revision=2, title="New title", modified="2026-02-01 00:00:00.5")),
    (1, 3, doc("/works/OL1W", revision=3, title="After the cut", modified="2026-07-01 00:00:00")),
    (2, 1, doc("/works/OL20000W", title="  Spaces & slashes/ ", modified="2025-05-05 05:05:05")),
    (3, 1, doc("/a/OL3A", "/type/author", name="Ann O'Neil")),
    (4, 1, doc("/works/OL5W", "/type/redirect")),
    (5, 1, doc("/works/OL6W", title="Deleted later")),
    (5, 2, doc("/works/OL6W", "/type/delete", revision=2)),
    (6, 1, doc("/b/OL2M", "/type/edition", title="An edition")),
    (7, 1, doc("/works/OL7W", title="..")),
    (8, 1, doc("/authors/OL123456A", "/type/author", name="Far away")),
]


def test_the_sitemaps_from_parquet_list_the_urls_sitemap_py_makes_from_the_dump(tmp_path, monkeypatch):
    data = parquet_data(tmp_path, DOCS)
    dump = tmp_path / "dump"
    assert write_dump(UPTO, data, str(dump), None, compare_only=False) == 0
    old = tmp_path / "old"
    old.mkdir()
    monkeypatch.chdir(old)
    monkeypatch.setattr(sitemap, "system_memory", lambda: 1024)
    sitemap.main(str(dump / f"ol_dump_{UPTO}.txt.gz"))
    new = tmp_path / "new"
    assert main(UPTO, data, str(new), str(old / "sitemaps"), 0) == 0
    assert "<loc>https://openlibrary.org/works/OL1W/New_title</loc>" in gzip.decompress((new / "sitemap_works_0000.xml.gz").read_bytes()).decode()


def test_the_index_dates_each_file_by_its_newest_url(tmp_path):
    out = tmp_path / "out"
    assert main(UPTO, parquet_data(tmp_path, DOCS), str(out), None, 0) == 0
    with gzip.open(out / "siteindex.xml.gz") as f:
        dates = {loc.text.rsplit("/", 1)[1]: lastmod.text for loc, lastmod in (sitemap for sitemap in ET.parse(f).getroot())}
    assert dates["sitemap_works_0000.xml.gz"] == "2026-02-01T00:00:00.5Z"
    assert dates["sitemap_works_0002.xml.gz"] == "2025-05-05T05:05:05Z"


def test_the_index_is_uploaded_after_the_sitemaps_it_lists(tmp_path, monkeypatch):
    copies = []
    monkeypatch.setattr(sitemaps_duckdb, "connect", lambda store: duckdb.connect())
    monkeypatch.setattr(sitemaps_duckdb, "rclone_command", lambda *args: (list(args), {}))
    monkeypatch.setattr(sitemaps_duckdb.subprocess, "run", lambda command, **kwargs: copies.append(command))
    assert main(UPTO, parquet_data(tmp_path, DOCS), "s3://bucket/sitemaps", None, 0) == 0
    assert [command[0] for command in copies] == ["copy", "copyto"]
    assert "--exclude" in copies[0]
    assert copies[1][-1].endswith("/sitemaps/siteindex.xml.gz")


def test_the_progress_counts_the_files_against_one_per_10000_ids(tmp_path, monkeypatch):
    progress = tmp_path / "progress"
    monkeypatch.setenv("ARGO_PROGRESS_FILE", str(progress))
    assert main(UPTO, parquet_data(tmp_path, DOCS), str(tmp_path / "out"), None, 0) == 0
    # works up to OL20000W make 3 files and authors up to OL123456A make 13; the 4 that exist are written
    assert progress.read_text() == "4/16"


def test_the_files_are_well_formed_xml_whatever_the_titles_hold(tmp_path):
    out = tmp_path / "out"
    docs = [(1, 1, doc("/works/OL1W", title="Wonderful \x1aWicked\x1a Women")), (2, 1, doc("/works/OL2W", title="\x1b\x00x\ufffe"))]
    assert main(UPTO, parquet_data(tmp_path, docs), str(out), None, 0) == 0
    with gzip.open(out / "sitemap_works_0000.xml.gz") as f:
        locs = [loc.text for url in ET.parse(f).getroot() for loc in url if loc.tag.endswith("loc")]
    assert locs == ["https://openlibrary.org/works/OL1W/Wonderful_Wicked_Women", "https://openlibrary.org/works/OL2W/x"]


def test_compare_reports_files_and_urls_that_differ(tmp_path):
    data = parquet_data(tmp_path, DOCS)
    one, two = tmp_path / "one", tmp_path / "two"
    assert main(UPTO, data, str(one), None, 0) == 0
    assert main(UPTO, data, str(two), None, 0) == 0
    assert compare(one, two) == []
    (two / "sitemap_works_0000.xml.gz").write_bytes(gzip.compress(b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'))
    (two / "sitemap_works_0002.xml.gz").write_bytes(gzip.compress(b"<urlset>\x1a"))
    (two / "sitemap_works_0009.xml.gz").write_bytes(gzip.compress(b""))
    assert compare(one, two) == [
        "sitemap_works_0009.xml.gz: not in both",
        "sitemap_works_0000.xml.gz: the URLs differ",
        "sitemap_works_0002.xml.gz: not well-formed XML in one of them",
    ]

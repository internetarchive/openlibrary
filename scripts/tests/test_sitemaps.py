import gzip

import pytest

from scripts.sitemaps import sitemap


@pytest.mark.parametrize(
    ("title", "expected_slug"),
    [
        (".", ""),
        ("..", ""),
        ("?..", ""),
        ("...title", "...title"),
        ("title..", "title.."),
        (".NET", ".NET"),
    ],
)
def test_urlsafe_does_not_emit_dot_segments(title, expected_slug):
    assert sitemap.urlsafe(title) == expected_slug


def test_process_dump_uses_default_slug_for_unsluggable_titles(tmp_path):
    rows = [
        ("/type/work", "/works/OL1W", "1", "2020-01-01 00:00:00", '{"title": "."}'),
        ("/type/work", "/works/OL2W", "1", "2020-01-01 00:00:00", '{"title": "Real Title"}'),
        ("/type/author", "/authors/OL3A", "1", "2020-01-01 00:00:00", '{"name": ".."}'),
    ]
    dump = tmp_path / "dump.txt.gz"
    dump.write_bytes(gzip.compress(("\n".join("\t".join(row) for row in rows) + "\n").encode()))

    paths = [path for _, path, _ in sitemap.process_dump(str(dump))]

    assert paths == ["/works/OL1W/untitled", "/works/OL2W/Real_Title", "/authors/OL3A/noname"]

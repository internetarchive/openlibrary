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

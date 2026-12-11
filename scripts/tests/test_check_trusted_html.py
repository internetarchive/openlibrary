import pytest

from scripts.check_trusted_html import problems


@pytest.mark.parametrize(
    ("filename", "lines", "count"),
    [
        ("row.html.jinja", ["{{ value | safe }}"], 1),
        ("row.html.jinja", ["{{ value|safe }}"], 1),
        ("row.html.jinja", ["{{ value }}"], 0),
        ("results.py", ["html = Markup(value)"], 1),
        ("results.py", ["html = Markup(value)  # trusted: rendered by Templetor"], 0),
        ("results.py", ["# trusted: Solr escaped it", "html = Markup(value)"], 0),
        ("results.py", ["# Solr escaped it", "html = Markup(value)"], 1),
        ("results.py", ["text = value | safe"], 0),
    ],
)
def test_problems(filename, lines, count):
    assert len(problems(filename, lines)) == count

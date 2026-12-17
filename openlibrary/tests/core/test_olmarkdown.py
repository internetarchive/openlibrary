import time

import pytest

from openlibrary.core.olmarkdown import FencedCodePreprocessor, OLMarkdown


def test_olmarkdown():
    def md(text):
        return OLMarkdown(text).convert().strip()

    def p(html):
        # markdown always wraps the result in <p>.
        return "<p>%s\n</p>" % html

    assert md("**foo**") == p("<strong>foo</strong>")
    assert md("<b>foo</b>") == p("<b>foo</b>")
    assert md("https://openlibrary.org") == p('<a href="https://openlibrary.org" rel="ugc nofollow">https://openlibrary.org</a>')
    assert md("http://example.org") == p('<a href="http://example.org" rel="ugc nofollow">http://example.org</a>')

    # why extra spaces?
    assert md("a\nb") == p("a<br/>\n   b")


def test_olmarkdown_unmatched_emphasis_markers_stay_text():
    """Emphasis markers with nothing between them stay as text, as on GitHub.

    A lone ``**`` used to become an empty ``<em/>`` or ``<strong/>``, which
    browsers read as an unclosed tag, so the rest of the page turned italic
    or bold (internetarchive/openlibrary#9041).
    """

    def md(text):
        return OLMarkdown(text).convert().strip()

    def p(html):
        return "<p>%s\n</p>" % html

    assert md("italics start here**\nand never end.") == p("italics start here**<br/>\n   and never end.")
    assert md("**") == p("**")
    assert md("a ** b") == p("a ** b")
    assert md("a**b") == p("a**b")
    assert md("**** So, how does this function?") == p("**** So, how does this function?")
    assert md("____ So, how does this function?") == p("____ So, how does this function?")
    assert md("****** x") == p("****** x")
    assert md("** not bold **") == p("** not bold **")

    assert md("*a* and **") == p("<em>a</em> and **")
    assert md("**a** and **") == p("<strong>a</strong> and **")
    assert md("__a__ and __") == p("<strong>a</strong> and __")

    assert md("**bold**") == p("<strong>bold</strong>")
    assert md("__bold__") == p("<strong>bold</strong>")
    assert md("*it*") == p("<em>it</em>")
    assert md("_it_") == p("<em>it</em>")
    assert md("***both***") == p("<strong><em>both</em></strong>")
    assert md("___both___") == p("<strong><em>both</em></strong>")
    assert md("**a** and **b**") == p("<strong>a</strong> and <strong>b</strong>")
    assert md("**bold *it* bold**") == p("<strong>bold <em>it</em> bold</strong>")
    assert md("**a ** b**") == p("<strong>a ** b</strong>")


@pytest.mark.parametrize(
    ("text", "html"),
    [
        ("**a *b***", "<strong>a <em>b</em></strong>"),
        ("**a *b***, c", "<strong>a <em>b</em></strong>, c"),
        ("**a *b* *c***", "<strong>a <em>b</em> <em>c</em></strong>"),
        ("**a *b*** and *c*", "<strong>a <em>b</em></strong> and <em>c</em>"),
        ("**a *b*** and **c *d***", "<strong>a <em>b</em></strong> and <strong>c <em>d</em></strong>"),
        # With no italics to close, the extra marker is a stray one.
        ("**a b***", "<strong>a b</strong>*"),
        ("**a *b ***", "**a *b ***"),
        ("a ** b *c***", "a ** b <em>c</em>**"),
    ],
)
def test_olmarkdown_bold_ending_in_italics(text, html):
    assert OLMarkdown(text).convert().strip() == f"<p>{html}\n</p>"


@pytest.mark.parametrize("marker", ["**", "***", "**a *"])
def test_olmarkdown_unclosed_emphasis_markers_stay_fast(marker):
    """Each unclosed marker stops at the next one instead of scanning to the
    end of the text, so text full of them converts in linear time."""
    start = time.perf_counter()
    OLMarkdown(f"{marker}a " * 20000).convert()
    assert time.perf_counter() - start < 2


def test_olmarkdown_no_br_leak_into_reference_block():
    """Regression: a hard line break must not be glued onto a line that
    immediately precedes a markdown link-reference definition.

    LineBreaksPreprocessor runs before REFERENCE_PREPROCESSOR strips the
    ``[id]: url`` definitions, so a ``<br />`` appended to the line above a
    reference block gets orphaned inside it and leaks into the rendered page
    as literal markup. This was visible at the bottom of /help/faq/editing
    (internetarchive/openlibrary#13074), where a wrapped/malformed footnote
    block rendered ``...Tortilla<br /> [24]:`` etc.
    """

    def md(text):
        return OLMarkdown(text).convert().strip()

    # Text line immediately followed by a reference definition: no <br>.
    assert md("foo\n  [1]: https://example.com") == "<p>foo\n</p>"

    # A wrapped reference value (continuation line sitting between two
    # definitions, carrying the editor's "\" hard-break marker) must come out
    # clean: no leaked <br /> and no stray backslash.
    body = (
        "intro\n\n"
        "  [23]: https://openlibrary.org/works/OL23185W/Short_Novels\n"
        "(Cannery_Row_Of_Mice_and_Men_Tortilla\\\n"
        "  [24]: https://openlibrary.org/works/OL14876179W/Adventures\n"
    )
    rendered = md(body)
    assert "<br" not in rendered
    assert "\\" not in rendered

    # Sanity: an ordinary line break between two plain lines is untouched.
    assert md("a\nb") == "<p>a<br/>\n   b\n</p>"


def test_olmarkdown_commonmark_hard_break_does_not_leak_br():
    """Regression: a CommonMark hard break (trailing ``\\``) must render as a
    line break, not the literal text ``<br />``.

    The Tiptap WYSIWYG editor serializes hard breaks as ``\\`` + newline. With
    no handling, OLMarkdown appends its own ``<br />`` right after the
    backslash, the backslash escapes the ``<``, and readers see the literal
    string ``<br />`` (internetarchive/openlibrary#13074).
    """

    def md(text):
        return OLMarkdown(text).convert().strip()

    out = md("first line\\\nsecond line")
    assert "&lt;br" not in out  # no escaped/literal <br /> shown to the reader
    assert "\\" not in out  # the hard-break backslash is consumed
    assert out == "<p>first line<br/>\n   second line\n</p>"

    # A genuine escaped backslash (``\\``) is preserved, not swallowed.
    assert "\\" in md("a\\\\b\nc")


def test_fenced_code_preprocessor():
    pre = FencedCodePreprocessor()

    # Basic fenced block: lines between fences become 4-space indented;
    # the fence lines themselves are dropped.
    assert pre.run(["```", "code", "```"]) == ["    code"]

    # Language info string on the opening fence is dropped along with the fence.
    assert pre.run(["```python", "x = 1", "```"]) == ["    x = 1"]

    # Multi-line content is preserved verbatim, just indented.
    assert pre.run(["```", "a", "b", "c", "```"]) == ["    a", "    b", "    c"]

    # Pads a blank line *before* the block when the previous line is non-empty,
    # so the indented block reads as a fresh markdown block.
    assert pre.run(["before", "```", "code", "```"]) == ["before", "", "    code"]

    # No leading pad when the previous line is already blank.
    assert pre.run(["before", "", "```", "code", "```"]) == ["before", "", "    code"]

    # Pads a blank line *after* the block when the next line is non-empty.
    assert pre.run(["```", "code", "```", "after"]) == ["    code", "", "after"]

    # Multiple fenced blocks in one document are each rewritten independently.
    assert pre.run(["```", "a", "```", "between", "```", "b", "```"]) == ["    a", "", "between", "", "    b"]

    # Unterminated fence: the opening backticks pass through as a literal line
    # and the rest of the input is left untouched.
    assert pre.run(["```", "no closer", "still going"]) == [
        "```",
        "no closer",
        "still going",
    ]

    # Empty input is a no-op.
    assert pre.run([]) == []

    # Lines outside any fence are not modified.
    assert pre.run(["plain text"]) == ["plain text"]


def test_olmarkdown_fenced_code():
    def md(text):
        return OLMarkdown(text).convert().strip()

    # Basic fenced block renders as <pre><code>, not literal backticks + <br/>.
    assert md("```\ncode here\n```") == "<pre><code>code here\n</code></pre>"

    # Language info string is dropped; content survives.
    assert md("```python\nx = 1\nprint(x)\n```") == ("<pre><code>x = 1\nprint(x)\n</code></pre>")

    # Multi-line: newlines preserved, no <br/> injected inside the block.
    out = md("```\nline one\nline two\nline three\n```")
    assert "<pre><code>" in out
    assert "line one\nline two\nline three" in out
    assert "<br" not in out

    # Markdown/HTML inside a fence is rendered literally (HTML is escaped).
    out = md("```\n**not bold** <div>raw</div>\n# not heading\n```")
    assert "**not bold**" in out
    assert "&lt;div&gt;" in out
    assert "# not heading" in out
    assert "<strong>" not in out
    assert "<h1>" not in out

    # Surrounding paragraphs render independently of the fenced block.
    out = md("before\n\n```\ninside\n```\n\nafter")
    assert "<p>before" in out
    assert "<pre><code>inside\n</code></pre>" in out
    assert "<p>after" in out

    # Inline code with single backticks still works and is unaffected.
    assert md("some `inline` code") == "<p>some <code>inline</code> code\n</p>"

    # User repro from the WYSIWYG editor: heading + fence + inline + html block.
    body = "## Will it work\n\n```\nblock code here\n```\n\nThen some `inline code` here.\n\n<div>and finally an html block here</div>"
    out = md(body)
    assert "<h2>Will it work</h2>" in out
    assert "<pre><code>block code here\n</code></pre>" in out
    assert "<code>inline code</code>" in out
    assert "<div>and finally an html block here</div>" in out
    # The broken render-shape from the bug report must not appear.
    assert "`<br" not in out
    assert "`\n" not in out


def test_olmarkdown_link_url_with_parentheses():
    """Regression: a ``[text](url)`` link whose URL contains parentheses must
    render as a link, not as raw markdown source.

    The vendored ``LINK_RE`` (``\\(([^\\)]*)\\)``) stops at the first ``)``, so a
    URL such as ``..._Kennedy_(sinologist)`` cut the link short, and the
    backslash-escaped form the Tiptap WYSIWYG editor saves
    (``..._Kennedy_\\(sinologist\\)``) matched nothing at all. The editor showed
    a link while the saved author page showed literal markdown
    (internetarchive/openlibrary#13202).
    """

    def md(text):
        return OLMarkdown(text).convert().strip()

    def p(html):
        # markdown always wraps the result in <p>.
        return "<p>%s\n</p>" % html

    wiki = "https://en.wikipedia.org/wiki/George_A._Kennedy_(sinologist)"
    anchor = '<a href="%s" rel="ugc nofollow">George A. Kennedy</a>' % wiki

    # The three forms named in the issue render identically, as they do in
    # CommonMark and on GitHub: as typed, backslash-escaped (what the editor
    # saves), and percent-encoded.
    assert md("[George A. Kennedy](%s)" % wiki) == p(anchor)
    assert md(r"[George A. Kennedy](https://en.wikipedia.org/wiki/George_A._Kennedy_\(sinologist\))") == p(anchor)
    assert md("[George A. Kennedy](https://en.wikipedia.org/wiki/George_A._Kennedy_%28sinologist%29)") == p(
        '<a href="https://en.wikipedia.org/wiki/George_A._Kennedy_%28sinologist%29" rel="ugc nofollow">George A. Kennedy</a>'
    )

    # The link ends at its own closing paren: surrounding prose, including
    # later parentheses, stays outside the anchor.
    body = r"spouse of [George A. Kennedy](https://en.wikipedia.org/wiki/George_A._Kennedy_\(sinologist\)), a scholar."
    assert md(body) == p("spouse of %s, a scholar." % anchor)
    assert md("[link](https://example.com/a(b)) then (unrelated) text.") == p(
        '<a href="https://example.com/a(b)" rel="ugc nofollow">link</a> then (unrelated) text.'
    )

    # Links without parentheses, titled links, and parenthesised prose are
    # unaffected.
    assert md("[plain](https://example.com/foo)") == p('<a href="https://example.com/foo" rel="ugc nofollow">plain</a>')
    assert md('[a link](https://example.com/foo "a title")') == p('<a href="https://example.com/foo" title="a title" rel="ugc nofollow">a link</a>')
    assert md("no link here (just parens) at all") == p("no link here (just parens) at all")


def _a(text, url="https://example.com"):
    return f'<a href="{url}" rel="ugc nofollow">{text}</a>'


@pytest.mark.parametrize(
    ("text", "html"),
    [
        pytest.param("**[Bold link](https://example.com)**", f"<strong>{_a('Bold link')}</strong>", id="bold-link"),
        pytest.param("__[Bold link](https://example.com)__", f"<strong>{_a('Bold link')}</strong>", id="bold-link-underscores"),
        pytest.param("*[Italic link](https://example.com)*", f"<em>{_a('Italic link')}</em>", id="italic-link"),
        pytest.param("_[Italic link](https://example.com)_", f"<em>{_a('Italic link')}</em>", id="italic-link-underscores"),
        pytest.param("**bold [link](https://example.com) bold**", f"<strong>bold {_a('link')} bold</strong>", id="bold-text-with-link"),
        pytest.param("_italic [link](https://example.com) italic_", f"<em>italic {_a('link')} italic</em>", id="italic-text-with-link"),
        pytest.param(
            "_see [this](https://example.com/a_b_c)_",
            f"<em>see {_a('this', 'https://example.com/a_b_c')}</em>",
            id="italic-link-with-underscores-in-url",
        ),
        pytest.param(
            "The second part came out as *[Die Verschwender vom Mars][1]* in German.\n\n[1]: https://example.com",
            f"The second part came out as <em>{_a('Die Verschwender vom Mars')}</em> in German.",
            id="italic-reference-link",
        ),
        pytest.param("[**Bold inside**](https://example.com)", _a("<strong>Bold inside</strong>"), id="bold-inside-link"),
        pytest.param("[_Italic inside_](https://example.com)", _a("<em>Italic inside</em>"), id="italic-inside-link"),
        pytest.param(
            "Text **bold** then [a link](https://example.com) and _italic_.",
            f"Text <strong>bold</strong> then {_a('a link')} and <em>italic</em>.",
            id="emphasis-beside-link",
        ),
        pytest.param("**a** [b](https://example.com) **c**", f"<strong>a</strong> {_a('b')} <strong>c</strong>", id="bold-on-both-sides-of-link"),
        pytest.param("foo_bar [x](https://example.com) baz_qux", f"foo_bar {_a('x')} baz_qux", id="underscores-inside-words"),
    ],
)
def test_olmarkdown_emphasis_around_links(text, html):
    """Bold and italic text keeps its formatting when it is, or contains, a link (internetarchive/openlibrary#3714)."""
    assert OLMarkdown(text).convert().strip() == f"<p>{html}\n</p>"

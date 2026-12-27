"""Open Library Flavored Markdown, inspired by [Github Flavored Markdown][GFM].

GFM: http://github.github.com/github-flavored-markdown/

Differences from traditional Markdown:
* new lines in paragraph are treated as line breaks
* URLs are autolinked
* generated HTML is sanitized

"""

import re

from infogami.utils.markdown import markdown
from openlibrary.core import helpers as h

# regexp to match urls and emails.
# Adopted from github-flavored-markdown (BSD-style open source license)
# http://github.com/github/github-flavored-markdown/blob/gh-pages/scripts/showdown.js#L158
AUTOLINK_RE = r"""(^|\s)(https?\:\/\/[^"\s<>]*[^.,;'">\:\s\<\>\)\]\!]|[a-z0-9_\-+=.]+@[a-z0-9\-]+(?:\.[a-z0-9-]+)+)"""

LINK_REFERENCE_RE = re.compile(r" *\[[^\[\] ]*\] *:")


class FencedCodePreprocessor(markdown.Preprocessor):
    """Convert GitHub-style fenced code blocks into 4-space indented blocks.

    Python-Markdown 1.6b (the upstream vendored at vendor/infogami) predates
    fenced code blocks, so ```...``` would otherwise render as literal backticks
    with <br /> between the lines. Rewriting to the indented form lets the
    base renderer emit <pre><code>, and keeps the content out of reach of the
    line-break, autolink, header, and HTML-block preprocessors (all of which
    skip indented lines).
    """

    FENCE_RE = re.compile(r"^`{3,}[^`]*$")

    def run(self, lines):
        processed = []
        idx = 0
        line_count = len(lines)
        while idx < line_count:
            if self.FENCE_RE.match(lines[idx]):
                fence_end = idx + 1
                while fence_end < line_count and not self.FENCE_RE.match(lines[fence_end]):
                    fence_end += 1
                if fence_end < line_count:
                    if processed and processed[-1].strip():
                        processed.append("")
                    for code_line in lines[idx + 1 : fence_end]:
                        processed.append("    " + code_line)
                    if fence_end + 1 < line_count and lines[fence_end + 1].strip():
                        processed.append("")
                    idx = fence_end + 1
                    continue
            processed.append(lines[idx])
            idx += 1
        return processed


FENCED_CODE_PREPROCESSOR = FencedCodePreprocessor()


class LineBreaksPreprocessor(markdown.Preprocessor):
    def run(self, lines):
        for i in range(len(lines) - 1):
            # Only consider non-blank lines followed by another non-blank line,
            # and never touch indented code (tabbed) lines.
            if not (lines[i].strip() and lines[i + 1].strip()):
                continue
            if markdown.RE.regExp["tabbed"].match(lines[i]):
                continue

            # A lone trailing backslash is CommonMark's hard-break marker, which
            # the Tiptap WYSIWYG editor emits between wrapped lines. OLMarkdown
            # has no such syntax: left alone the backslash either escapes the "<"
            # of the <br /> we append (so the tag renders as the literal text
            # "<br />" to readers) or shows as a stray "\". Drop it either way so
            # the two renderers agree. See issue #13074.
            lines[i] = re.sub(r"(?<!\\)\\$", "", lines[i])

            if (
                not LINK_REFERENCE_RE.match(lines[i])
                # Don't glue a hard break onto a line that immediately precedes a
                # link-reference definition. This runs before REFERENCE_PREPROCESSOR
                # strips those definitions, so a <br /> appended here gets orphaned
                # inside the reference block and leaks into the page as literal markup.
                and not LINK_REFERENCE_RE.match(lines[i + 1])
                and not lines[i].lstrip().startswith(">")
            ):
                lines[i] += "<br />"
        return lines


LINE_BREAKS_PREPROCESSOR = LineBreaksPreprocessor()


class AutolinkPreprocessor(markdown.Preprocessor):
    rx = re.compile(AUTOLINK_RE)

    def run(self, lines):
        for i in range(len(lines)):
            if not markdown.RE.regExp["tabbed"].match(lines[i]):
                lines[i] = self.rx.sub(r"\1<\2>", lines[i])
        return lines


AUTOLINK_PREPROCESSOR = AutolinkPreprocessor()


def emphasis_re(delimiter, content, before="", nested=""):
    """Match text wrapped in `delimiter`, made of `content` characters.

    The text can't be empty, or start or end with a space or another marker, so
    a stray marker stays as text, as on GitHub. The vendored patterns accepted
    all of those, so a lone `**` became an empty `<em/>`, which browsers leave
    open for the rest of the page, or paired with a marker further along.

    The text also stops at the next `delimiter` that could open emphasis, so an
    unclosed marker can't scan to the end of the text: with many of them,
    matching would take time quadratic in the text's length.

    :param nested: pattern for emphasis the text may end with, even though that
        puts another marker right before the closing `delimiter`.
    """
    delim = re.escape(delimiter)
    char = re.escape(delimiter[0])
    step = rf"(?:(?!{delim}[^\s{char}]){content})"
    text = rf"{step}+(?<![\s{char}])"
    if nested:
        # Tried first, or `**a *b***` would close one marker early.
        text = rf"{step}*{nested}|{text}"
    return rf"{before}{delim}(?![\s{char}])({text}){delim}"


NESTED_EM_RE = r"\*(?![\s\*])[^\*]+(?<!\s)\*"


EMPHASIS_PATTERNS = {
    markdown.STRONG_EM_PATTERN: markdown.DoubleTagPattern(emphasis_re("***", "[^_]"), "strong,em"),
    markdown.STRONG_EM_PATTERN_2: markdown.DoubleTagPattern(emphasis_re("___", "[^_]"), "strong,em"),
    markdown.STRONG_PATTERN: markdown.SimpleTagPattern(emphasis_re("**", ".", nested=NESTED_EM_RE), "strong"),
    markdown.STRONG_PATTERN_2: markdown.SimpleTagPattern(emphasis_re("__", "[^_]"), "strong"),
    markdown.EMPHASIS_PATTERN: markdown.SimpleTagPattern(emphasis_re("*", r"[^\*]"), "em"),
    markdown.EMPHASIS_PATTERN_2: markdown.SimpleTagPattern(emphasis_re("_", "[^_]", before=r"(?<!\S)"), "em"),
}


# Placeholders used to hide parentheses that belong to a link's URL/title
# from the paren-matching that closes the `(...)` part of `[text](...)`.
# Private-use-area code points, so they can't collide with real content.
_LPAREN_PLACEHOLDER = ""
_RPAREN_PLACEHOLDER = ""


class LinkParenPreprocessor(markdown.Preprocessor):
    """Let `[text](url)` URLs contain parentheses.

    The vendored LINK_RE (`\\(([^\\)]*)\\)`) stops at the first `)`, so it
    can't parse a URL such as
    https://en.wikipedia.org/wiki/George_A._Kennedy_(sinologist)
    and cuts the link short at the first unescaped `)`. WYSIWYG-edited pages
    also produce a backslash-escaped form of the same URL
    (`..._Kennedy_\\(sinologist\\)`), which the base parser doesn't unescape
    inside a link target either.

    This preprocessor scans each `[text](...)` occurrence and hides every
    parenthesis that belongs to the URL/title - whether escaped or balanced
    - behind placeholder characters, leaving only the link's real closing
    paren as a literal `)`. That lets the unmodified LINK_RE and LinkPattern
    do the rest. `OLMarkdown.convert` swaps the placeholders back to literal
    parentheses once rendering is done.
    """

    def run(self, lines):
        return [line if markdown.RE.regExp["tabbed"].match(line) else self._process_line(line) for line in lines]

    def _process_line(self, line):
        out = []
        i = 0
        n = len(line)
        while i < n:
            if line[i] == "]" and i + 1 < n and line[i + 1] == "(":
                out.append("](")
                content, i, closed = self._hide_parens(line, i + 2)
                out.append(content)
                if closed:
                    out.append(")")
                continue
            out.append(line[i])
            i += 1
        return "".join(out)

    @staticmethod
    def _hide_parens(line, start):
        """Hide the link content's parentheses behind placeholders.

        Returns `(hidden_content, next_index, closed)`. `closed` is True
        when a real closing paren was found; `next_index` then points just
        past it (the paren itself is not included in `hidden_content`, so
        the caller can re-append it as a literal `)`). When no closing
        paren is found, `next_index` is the end of the line and `closed`
        is False.
        """
        depth = 0
        out = []
        i = start
        n = len(line)
        while i < n:
            ch = line[i]
            if ch == "\\" and i + 1 < n and line[i + 1] in "()":
                out.append(_LPAREN_PLACEHOLDER if line[i + 1] == "(" else _RPAREN_PLACEHOLDER)
                i += 2
                continue
            if ch == "(":
                depth += 1
                out.append(_LPAREN_PLACEHOLDER)
                i += 1
                continue
            if ch == ")":
                if depth == 0:
                    return "".join(out), i + 1, True
                depth -= 1
                out.append(_RPAREN_PLACEHOLDER)
                i += 1
                continue
            out.append(ch)
            i += 1
        return "".join(out), i, False


LINK_PAREN_PREPROCESSOR = LinkParenPreprocessor()

LINK_SPAN_RE = r"\[[^\]]*\]\s*(?:\([^)]*\)|\[[^\]]*\])"


def emphasis_containing_link_re(delimiter):
    """Match text wrapped in `delimiter` that contains a link.

    The base LINK_PATTERN runs before the emphasis patterns and splits the line
    at each link, so emphasis around a link never matches. Patterns built from
    this run before LINK_PATTERN instead. As in CommonMark, an opening delimiter
    can't follow a letter or digit or come before whitespace, and a closing one
    the reverse, so emphasis on either side of a link isn't paired across it.
    """
    delim = re.escape(delimiter)
    char = re.escape(delimiter[0])
    other = rf"(?:(?!{delim})[^\[]|(?!{LINK_SPAN_RE})\[)"
    text = rf"(?:{other})*{LINK_SPAN_RE}(?:{LINK_SPAN_RE}|{other})*"
    return rf"(?<![^\W_]|{char}){delim}(?![\s{char}])({text})(?<![\s{char}]){delim}(?![^\W_]|{char})"


EMPHASIS_AROUND_LINK_PATTERNS = [
    markdown.SimpleTagPattern(emphasis_containing_link_re("**"), "strong"),
    markdown.SimpleTagPattern(emphasis_containing_link_re("__"), "strong"),
    markdown.SimpleTagPattern(emphasis_containing_link_re("*"), "em"),
    markdown.SimpleTagPattern(emphasis_containing_link_re("_"), "em"),
]


class OLMarkdown(markdown.Markdown):
    """Open Library flavored Markdown, inspired by [Github Flavored Markdown][GFM].

    GFM: http://github.github.com/github-flavored-markdown/

    Differences from traditional Markdown:
    * new lines in paragraph are treated as line breaks
    * URLs are autolinked
    * generated HTML is sanitized
    """

    def __init__(self, *a, **kw):
        markdown.Markdown.__init__(self, *a, **kw)
        self._patch()

    def _patch(self):
        patterns = self.inlinePatterns
        for base_pattern, pattern in EMPHASIS_PATTERNS.items():
            patterns[patterns.index(base_pattern)] = pattern
        autolink = markdown.AutolinkPattern(markdown.AUTOLINK_RE.replace("http", "https?"))
        patterns[patterns.index(markdown.AUTOLINK_PATTERN)] = autolink
        first_link_pattern = patterns.index(markdown.IMAGE_LINK_PATTERN)
        patterns[first_link_pattern:first_link_pattern] = EMPHASIS_AROUND_LINK_PATTERNS

        p = self.preprocessors
        p.insert(0, FENCED_CODE_PREPROCESSOR)
        p.insert(1, LINK_PAREN_PREPROCESSOR)
        p[p.index(markdown.LINE_BREAKS_PREPROCESSOR)] = LINE_BREAKS_PREPROCESSOR
        p.append(AUTOLINK_PREPROCESSOR)

    def convert(self):
        html = markdown.Markdown.convert(self)
        html = html.replace(_LPAREN_PLACEHOLDER, "(").replace(_RPAREN_PLACEHOLDER, ")")
        return h.sanitize(html)

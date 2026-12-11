#!/usr/bin/env python
"""Pre-commit hook: keep the decision to trust HTML in Python, with its reason.

In the component templates it is given, `| safe` is not allowed: trusted HTML reaches
them as Markup from their Python builders. In the Python files, each `Markup(` needs a
`# trusted: <why>` comment on its line or the line above.
"""

import re
import sys

SAFE_FILTER = re.compile(r"\|\s*safe\b")
MARKUP_CALL = re.compile(r"\bMarkup\(")
REASON = "# trusted:"


def problems(filename: str, lines: list[str]) -> list[str]:
    found = []
    for i, line in enumerate(lines):
        if filename.endswith(".jinja") and SAFE_FILTER.search(line):
            found.append(f"{filename}:{i + 1}: `| safe` in a component; pass Markup from its builder instead")
        elif filename.endswith(".py") and MARKUP_CALL.search(line) and REASON not in line and (i == 0 or REASON not in lines[i - 1]):
            found.append(f"{filename}:{i + 1}: Markup( without a `{REASON} <why>` comment on its line or the line above")
    return found


def main(files: list[str]) -> int:
    found = []
    for filename in files:
        with open(filename, encoding="utf-8") as f:
            found += problems(filename, f.read().splitlines())
    for problem in found:
        sys.stderr.write(problem + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

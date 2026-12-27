#!/usr/bin/env python
"""Pre-commit hook: fail if any given file assigns httpx2.AsyncClient() directly.

A directly-assigned httpx2.AsyncClient() (as opposed to a scoped
`async with httpx2.AsyncClient() as client:`, which closes before it could
ever be reused from another loop) is unsafe to share across this codebase's
event loops -- AsyncBridge's persistent background-thread loop vs. a caller's
own loop (e.g. FastAPI's). See cache_per_event_loop in
openlibrary/utils/async_utils.py for why, and wrap the constructor with it
instead.
"""

import re
import sys

PATTERN = re.compile(r"=\s*httpx2\.AsyncClient\(")


def main(files: list[str]) -> int:
    found = False
    for filename in files:
        with open(filename, encoding="utf-8") as f:
            for i, line in enumerate(f, 1):
                if PATTERN.search(line):
                    found = True
                    sys.stderr.write(f"{filename}:{i}:{line.rstrip()}\n")

    if found:
        sys.stderr.write(
            "\nhttpx2.AsyncClient() assigned directly is unsafe to share across "
            "this codebase's event loops (AsyncBridge's background loop vs. a "
            "caller's own loop). Wrap it with cache_per_event_loop instead, e.g.:\n"
            "    get_async_session = cache_per_event_loop(httpx2.AsyncClient)\n"
        )
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

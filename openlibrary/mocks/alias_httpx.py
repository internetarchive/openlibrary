"""Loaded as an early pytest plugin (``-p openlibrary.mocks.alias_httpx`` in ``pyproject.toml``).

pytest-httpx mocks ``httpx``, while Open Library is built on ``httpx2``, so ``import httpx`` (and ``httpcore``)
must resolve to ``httpx2`` (and ``httpcore2``) before pytest-httpx is imported for it to mock our clients.
"""

import httpx2

httpx2.alias_httpx()

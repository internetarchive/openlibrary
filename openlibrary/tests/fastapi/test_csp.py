from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.testclient import TestClient

from openlibrary.utils import csp

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


def test_responses_carry_the_policy_once(fastapi_client: TestClient):
    assert fastapi_client.get("/health").headers.get_list(csp.HEADER) == [csp.POLICY]

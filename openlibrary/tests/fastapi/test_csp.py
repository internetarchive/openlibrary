from openlibrary.utils import csp


def test_responses_carry_the_policy_once(fastapi_client):
    assert fastapi_client.get("/health").headers.get_list(csp.HEADER) == [csp.POLICY]

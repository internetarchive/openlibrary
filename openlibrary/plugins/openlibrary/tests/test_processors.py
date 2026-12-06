import pytest
import web

from openlibrary.plugins.openlibrary.processors import ContentSecurityPolicyProcessor
from openlibrary.utils import csp


@pytest.fixture
def headers():
    web.ctx.headers = []
    yield web.ctx.headers
    del web.ctx.headers


def policies(headers):
    return [value for name, value in headers if name == csp.HEADER]


def test_a_page_with_no_content_type_gets_the_policy(headers):
    ContentSecurityPolicyProcessor()(lambda: "<p>page</p>")

    assert policies(headers) == [csp.POLICY]


def test_json_does_not_get_the_policy(headers):
    def handler():
        web.header("Content-Type", "application/json")
        return "{}"

    ContentSecurityPolicyProcessor()(handler)

    assert policies(headers) == []


def test_an_error_page_gets_the_policy(headers):
    def handler():
        raise web.notfound()

    with pytest.raises(web.HTTPError):
        ContentSecurityPolicyProcessor()(handler)

    assert policies(headers) == [csp.POLICY]

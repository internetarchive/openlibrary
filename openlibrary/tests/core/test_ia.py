import httpx

from openlibrary.core import ia


def test_get_metadata(monkeypatch, mock_memcache):
    metadata = {
        "metadata": {
            "title": "Foo",
            "identifier": "foo00bar",
            "collection": ["printdisabled", "inlibrary"],
        }
    }

    monkeypatch.setattr(ia, "get_api_response", lambda *args: metadata)
    assert ia.get_metadata("foo00bar") == {
        "title": "Foo",
        "identifier": "foo00bar",
        "collection": ["printdisabled", "inlibrary"],
        "access-restricted": False,
        "_filenames": [],
    }


def test_get_metadata_empty(monkeypatch, mock_memcache):
    monkeypatch.setattr(ia, "get_api_response", lambda *args: {})
    assert ia.get_metadata("foo02bar") == {}


def test_get_api_response_logs_a_timeout_without_a_traceback(monkeypatch, caplog):
    def time_out(*args, **kwargs):
        raise httpx.ReadTimeout("The read operation timed out")

    monkeypatch.setattr(ia.session, "get", time_out)

    assert ia.get_api_response("https://archive.org/metadata/foo00bar") == {}
    [record] = caplog.records
    assert record.levelname == "WARNING"
    assert record.exc_info is None

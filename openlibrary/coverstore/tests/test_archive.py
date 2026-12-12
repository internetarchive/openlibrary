from unittest import mock

import pytest
import requests

from .. import archive


def _archive_file_rejection(status=400, text="Uploaded content is unacceptable. - error checking archive file"):
    """An HTTPError shaped like archive.org's post-auth content-check rejection."""
    response = mock.Mock()
    response.status_code = status
    response.text = text
    return requests.exceptions.HTTPError(f"{status} Client Error: Bad Data", response=response)


@pytest.fixture
def no_s3(monkeypatch):
    monkeypatch.setattr(archive.Uploader, "_get_s3", classmethod(lambda cls: ("key", "secret")))


@pytest.fixture
def sleeps(monkeypatch):
    """Record backoff durations without actually sleeping."""
    recorded: list[float] = []
    monkeypatch.setattr(archive.time, "sleep", recorded.append)
    return recorded


def _mock_item(monkeypatch, side_effect):
    item = mock.Mock()
    item.upload.side_effect = side_effect
    monkeypatch.setattr(archive.ia, "get_item", lambda name: item)
    return item


@pytest.mark.usefixtures("no_s3")
def test_upload_retries_transient_archive_file_rejection(monkeypatch, sleeps):
    # Two transient 400s then success: the upload ultimately succeeds.
    response = mock.Mock(name="upload_response")
    item = _mock_item(
        monkeypatch,
        [_archive_file_rejection(), _archive_file_rejection(), response],
    )
    result = archive.Uploader.upload("s_covers_0014", "/items/s_covers_0014/s_covers_0014_76.zip")
    assert result is response
    assert item.upload.call_count == 3
    assert sleeps == [5, 10]  # exponential backoff before each of the two retries


@pytest.mark.usefixtures("no_s3", "sleeps")
def test_upload_raises_after_bound_on_persistent_rejection(monkeypatch):
    # A persistent rejection (including a genuinely bad/empty zip, which yields the
    # same 400) is never swallowed: it raises after exactly UPLOAD_MAX_ATTEMPTS tries.
    item = _mock_item(monkeypatch, _archive_file_rejection())
    with pytest.raises(requests.exceptions.HTTPError):
        archive.Uploader.upload("s_covers_0014", "/items/s_covers_0014/s_covers_0014_76.zip")
    assert item.upload.call_count == archive.UPLOAD_MAX_ATTEMPTS


@pytest.mark.usefixtures("no_s3")
@pytest.mark.parametrize(
    "error",
    [
        _archive_file_rejection(status=403, text="Access Denied"),
        _archive_file_rejection(status=400, text="some other bad data"),
    ],
)
def test_upload_does_not_retry_unrelated_errors(monkeypatch, sleeps, error):
    # Only the specific archive-file-check signature is retried; anything else
    # raises immediately with no backoff, so a real failure is not masked.
    item = _mock_item(monkeypatch, error)
    with pytest.raises(requests.exceptions.HTTPError):
        archive.Uploader.upload("s_covers_0014", "/items/s_covers_0014/s_covers_0014_76.zip")
    assert item.upload.call_count == 1
    assert sleeps == []


def test_get_filename():
    # Basic usage
    assert archive.Batch.get_relpath("0008", "80") == "covers_0008/covers_0008_80"

    # Sizes
    assert archive.Batch.get_relpath("0008", "80", size="s") == "s_covers_0008/s_covers_0008_80"
    assert archive.Batch.get_relpath("0008", "80", size="m") == "m_covers_0008/m_covers_0008_80"
    assert archive.Batch.get_relpath("0008", "80", size="l") == "l_covers_0008/l_covers_0008_80"

    # Ext
    assert archive.Batch.get_relpath("0008", "80", ext="tar") == "covers_0008/covers_0008_80.tar"

    # Ext + Size
    assert archive.Batch.get_relpath("0008", "80", size="l", ext="zip") == "l_covers_0008/l_covers_0008_80.zip"


def test_get_batch_end_id():
    assert archive.CoverDB._get_batch_end_id(start_id=8820500) == 8830000


def test_id_to_item_and_batch_id():
    assert archive.Cover.id_to_item_and_batch_id(987_654_321) == ("0987", "65")

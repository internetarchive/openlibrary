from time import sleep

import httpx2
import lxml.etree
from lxml import etree

from openlibrary.catalog.marc.marc_base import BadMARC
from openlibrary.catalog.marc.marc_binary import MarcBinary
from openlibrary.catalog.marc.marc_xml import MarcXml
from openlibrary.core import ia
from openlibrary.utils import server_timing

IA_DOWNLOAD_URL = f"{ia.IA_BASE_URL}/download/"
MAX_MARC_LENGTH = 100000


def urlopen_keep_trying(url: str, headers=None, **kwargs):
    """Tries to request the url three times, raises HTTPError if 403, 404, or 416.  Returns an httpx2.Response"""
    kwargs.setdefault("timeout", 10)
    kwargs.setdefault("follow_redirects", True)
    for i in range(3):
        try:
            with server_timing.timed("ia-download") as call:
                resp = httpx2.get(url, headers=headers, **kwargs)
                call.failed = resp.status_code >= 500
            resp.raise_for_status()
            return resp
        except httpx2.HTTPStatusError as error:
            if error.response is not None and error.response.status_code in (403, 404, 416):
                raise
        sleep(2)


def get_marc_record_from_ia(identifier: str, ia_metadata: dict | None = None) -> MarcBinary | MarcXml | None:
    """
    Takes IA identifiers and optional IA metadata and returns MARC record instance.
    08/2018: currently called by openlibrary/plugins/importapi/code.py
    when the /api/import/ia endpoint is POSTed to.

    :param ia_metadata: The full ia metadata; e.g. https://archive.org/metadata/goody,
                        not https://archive.org/metadata/goody/metadata
    """
    if ia_metadata is None:
        ia_metadata = ia.get_metadata(identifier)
    filenames = ia_metadata["_filenames"]  # type: ignore[index]

    marc_xml_filename = identifier + "_marc.xml"
    marc_bin_filename = identifier + "_meta.mrc"

    item_base = f"{IA_DOWNLOAD_URL}{identifier}/"

    # Try marc.bin first
    if marc_bin_filename in filenames:
        data = urlopen_keep_trying(item_base + marc_bin_filename).content
        return MarcBinary(data)

    # If that fails, try marc.xml
    if marc_xml_filename in filenames:
        data = urlopen_keep_trying(item_base + marc_xml_filename).content
        root = etree.fromstring(data, parser=lxml.etree.XMLParser(resolve_entities=False))
        return MarcXml(root)
    return None


def bulk_record_lengths(data: bytes, length: int) -> tuple[int, int | None]:
    """
    Takes bytes fetched from a bulk MARC file: a record, then the five bytes that start the next one.
    Returns the record's length as it states it, and the next record's length (None if there isn't one).
    """
    try:
        len_in_rec = int(data[:5])
    except ValueError:
        raise BadMARC("No MARC record at this offset")
    following = data[length : length + 5]
    next_length = int(following) if len(following) == 5 and following.strip().isdigit() else None
    return len_in_rec, next_length


def get_from_archive_bulk(locator):
    """
    Gets a single binary MARC record from within an Archive.org
    bulk MARC item, and return the offset and length of the next
    item.
    If offset or length are `None`, then there is no next record.

    :param str locator: Locator ocaid/filename:offset:length
    :rtype: (str|None, int|None, int|None)
    :return: (Binary MARC data, Next record offset, Next record length)
    """
    locator = locator.removeprefix("marc:")
    filename, offset, length = locator.split(":")
    offset = int(offset)
    length = min(int(length), MAX_MARC_LENGTH)

    r0, r1 = offset, offset + length - 1
    # get the next record's length in this request
    r1 += 5
    url = IA_DOWNLOAD_URL + filename

    response = urlopen_keep_trying(url, headers={"Range": f"bytes={r0}-{r1}"})
    if not response:
        return None, None, None
    len_in_rec, next_length = bulk_record_lengths(response.content, length)
    if len_in_rec != length:
        return get_from_archive_bulk(f"{filename}:{offset}:{len_in_rec}")
    next_offset = offset + length if next_length is not None else None
    return response.content[:length], next_offset, next_length

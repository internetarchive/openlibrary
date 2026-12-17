"""Code for handling /data/*.txt.gz URLs."""

import web

from infogami.utils import delegate
from infogami.utils.view import public  # noqa: F401 side effects may be needed
from openlibrary.core import async_cache
from openlibrary.core.ia import IA_BASE_URL, get_async_session
from openlibrary.utils.async_utils import async_bridge


# Keep the last successful listing in memory and refresh it in the background after 30 minutes.
@async_cache.local_cache.early(ttl=None, early_ttl="30m")
async def get_ol_dumps_async() -> list[str]:
    """Get list of all archive.org items in the ol_exports collection uploaded by archive.org staff."""
    url = IA_BASE_URL + "/advancedsearch.php?q=collection:ol_exports+AND+(ol_dump+OR+ol_cdump)&fl[]=identifier&output=json&rows=1000"
    response = await get_async_session().get(url, timeout=30, follow_redirects=True, extensions={"server_timing": "ia-search"})
    response.raise_for_status()
    docs = response.json()["response"]["docs"]
    return sorted(doc["identifier"] for doc in docs)


get_ol_dumps = async_bridge.wrap(get_ol_dumps_async)


def download_url(item, filename):
    return f"{IA_BASE_URL}/download/{item}/{filename}"


# Should include openlibrary/data/dump.py split_dump's types at least
DUMP_PREFIXES = (
    "",
    "_authors",
    "_covers_metadata",
    "_editions",
    "_works",
    "_redirects",
    "_deletes",
    "_lists",
    "_other",
    "_deworks",
    "_ratings",
    "_reading-log",
    "_wikidata",
)


class ol_dump_latest(delegate.page):
    path = f"/data/ol_dump({'|'.join(DUMP_PREFIXES)})_latest.txt.gz"

    def GET(self, prefix):
        items = [item for item in get_ol_dumps() if item.startswith("ol_dump")]
        if not items:
            raise web.notfound()

        item = items[-1]
        filename = item.replace("dump", "dump" + prefix) + ".txt.gz"
        raise web.found(download_url(item, filename))


class ol_cdump_latest(delegate.page):
    path = "/data/ol_cdump_latest.txt.gz"

    def GET(self):
        items = [item for item in get_ol_dumps() if item.startswith("ol_cdump")]
        if not items:
            raise web.notfound()

        item = items[-1]
        raise web.found(download_url(item, item + ".txt.gz"))


class ol_dumps(delegate.page):
    path = rf"/data/ol_dump({'|'.join(DUMP_PREFIXES)})_(\d\d\d\d-\d\d-\d\d).txt.gz"

    def GET(self, prefix, date):
        item = "ol_dump_" + date
        if item not in get_ol_dumps():
            raise web.notfound()
        else:
            filename = "ol_dump" + prefix + "_" + date + ".txt.gz"
            raise web.found(download_url(item, filename))


class ol_cdumps(delegate.page):
    path = r"/data/ol_cdump_(\d\d\d\d-\d\d-\d\d).txt.gz"

    def GET(self, date):
        item = "ol_cdump_" + date
        if item not in get_ol_dumps():
            raise web.notfound()
        else:
            raise web.found(download_url(item, item + ".txt.gz"))


def setup():
    pass

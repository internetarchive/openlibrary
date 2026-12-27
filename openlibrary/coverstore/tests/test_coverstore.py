from io import BytesIO
from os.path import abspath, dirname, exists, join, pardir

import pytest
import web
from PIL import Image

from openlibrary.coverstore import config, coverlib, utils

static_dir = abspath(join(dirname(__file__), pardir, pardir, pardir, "static"))

image_formats = [
    ["a", "images/homesplash.jpg"],
    ["b", "logos/logo-en.gif"],
    ["c", "logos/logo-en.png"],
]


@pytest.fixture
def image_dir(tmpdir, monkeypatch):
    tmpdir.mkdir("localdisk")
    tmpdir.mkdir("items")
    tmpdir.mkdir("items", "covers_0000")
    tmpdir.mkdir("items", "s_covers_0000")
    tmpdir.mkdir("items", "m_covers_0000")
    tmpdir.mkdir("items", "l_covers_0000")

    monkeypatch.setattr(config, "data_root", str(tmpdir))


@pytest.mark.parametrize(("prefix", "path"), image_formats)
def test_write_image(prefix, path, image_dir):
    """Test writing jpg, gif and png images"""
    with open(join(static_dir, path), "rb") as file:
        data = file.read()
    assert coverlib.write_image(data, prefix) is not None

    def _exists(filename):
        return exists(coverlib.find_image_path(filename))

    assert _exists(prefix + ".jpg")
    assert _exists(prefix + "-S.jpg")
    assert _exists(prefix + "-M.jpg")
    assert _exists(prefix + "-L.jpg")

    with open(coverlib.find_image_path(prefix + ".jpg"), "rb") as file:
        assert file.read() == data


def test_bad_image(image_dir):
    prefix = config.data_root + "/bad"
    assert coverlib.write_image(b"", prefix) is None

    prefix = config.data_root + "/bad"
    assert coverlib.write_image(b"not an image", prefix) is None


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_an_image_with_too_many_pixels_is_refused_and_removed(image_dir):
    data = BytesIO()
    Image.new("1", (12000, 12000)).save(data, "PNG")
    assert coverlib.write_image(data.getvalue(), "bomb") is None
    assert not exists(coverlib.find_image_path("bomb.jpg"))


def test_resize_image_aspect_ratio():
    """make sure the aspect-ratio is maintained"""
    img = Image.new("RGB", (100, 200))

    img2 = coverlib.resize_image(img, (40, 40))
    assert img2.size == (20, 40)

    img2 = coverlib.resize_image(img, (400, 400))
    assert img2.size == (100, 200)

    img2 = coverlib.resize_image(img, (75, 100))
    assert img2.size == (50, 100)

    img2 = coverlib.resize_image(img, (75, 200))
    assert img2.size == (75, 150)


def test_serve_file(image_dir):
    path = static_dir + "/logos/logo-en.png"

    assert coverlib.read_file("/dev/null") == b""
    with open(path, "rb") as file:
        assert coverlib.read_file(path) == file.read()

    with open(path, "rb") as file:
        assert coverlib.read_file(path + ":10:20") == file.read()[10 : 10 + 20]


def test_server_image(image_dir):
    def write(filename, data):
        with open(join(config.data_root, filename), "wb") as f:
            f.write(data)

    def do_test(d):
        def serve_image(d, size):
            return "".join(coverlib.read_image(d, size).decode("utf-8"))

        assert serve_image(d, "") == "main image"
        assert serve_image(d, None) == "main image"

        assert serve_image(d, "S") == "S image"
        assert serve_image(d, "M") == "M image"
        assert serve_image(d, "L") == "L image"

        assert serve_image(d, "s") == "S image"
        assert serve_image(d, "m") == "M image"
        assert serve_image(d, "l") == "L image"

    # test with regular images
    write("localdisk/a.jpg", b"main image")
    write("localdisk/a-S.jpg", b"S image")
    write("localdisk/a-M.jpg", b"M image")
    write("localdisk/a-L.jpg", b"L image")

    d = web.storage(
        id=1,
        filename="a.jpg",
        filename_s="a-S.jpg",
        filename_m="a-M.jpg",
        filename_l="a-L.jpg",
    )
    do_test(d)

    # test with offsets
    write("items/covers_0000/covers_0000_00.tar", b"xxmain imagexx")
    write("items/s_covers_0000/s_covers_0000_00.tar", b"xxS imagexx")
    write("items/m_covers_0000/m_covers_0000_00.tar", b"xxM imagexx")
    write("items/l_covers_0000/l_covers_0000_00.tar", b"xxL imagexx")

    d = web.storage(
        id=1,
        filename="covers_0000_00.tar:2:10",
        filename_s="s_covers_0000_00.tar:2:7",
        filename_m="m_covers_0000_00.tar:2:7",
        filename_l="l_covers_0000_00.tar:2:7",
    )
    do_test(d)


def test_image_path(image_dir):
    assert coverlib.find_image_path("a.jpg") == config.data_root + "/localdisk/a.jpg"
    assert coverlib.find_image_path("covers_0000_00.tar:1234:10") == config.data_root + "/items/covers_0000/covers_0000_00.tar:1234:10"


@pytest.mark.parametrize(
    "url",
    [
        # archive.org download page images (with and without .jpg, cover and title)
        "https://archive.org/download/goody/page/title",
        "https://archive.org/download/goody/page/title.jpg",
        "https://archive.org/download/goody/page/cover",
        "https://archive.org/download/goody/page/cover.jpg",
        "http://archive.org/download/goody/page/title.jpg",
        # with optional size suffix
        "https://archive.org/download/goody/page/cover_w500_h500",
        "https://archive.org/download/goody/page/cover_w500.jpg",
        "https://archive.org/download/goody/page/title_h800.jpg",
        # archive.org IIIF image service
        "https://archive.org/services/img/goody/full/pct:600/0/default.jpg",
        "http://archive.org/services/img/some/nested/id/full/pct:100/0/default.jpg",
        # covers.openlibrary.org
        "https://covers.openlibrary.org/b/id/15082914.jpg",
        "https://covers.openlibrary.org/b/id/15082914-M.jpg",
        "http://covers.openlibrary.org/b/olid/OL123M-L.jpg",
        # third-party hosts
        "https://books.google.com/books?id=foo&printsec=frontcover",
        "https://commons.wikimedia.org/wiki/File:Example.jpg",
        "https://m.media-amazon.com/images/I/51abc123.jpg",
        "https://www.gutenberg.org/cache/epub/1661/pg1661.cover.small.jpg",
        "https://www.gutenberg.org/cache/epub/1661/pg1661.cover.medium.jpg",
        # Book Dash (feed-harvested; covers under wp-content/uploads)
        "https://bookdash.org/wp-content/uploads/2016/01/a-beautiful-day_cover_20160104.jpg",
        "https://bookdash.org/wp-content/uploads/2021/02/a-beautiful-day_zu_20200602_cover-1.jpg",
        "http://bookdash.org/wp-content/uploads/2019/07/example_cover.png",
        "https://www.gutenberg.org/cache/epub/1661/images/cover.jpg",
        "https://cdn.sanity.io/images/3lm68n5v/production/e7ffe418212f76c942fe906ae66cff17867bd602-190x300.jpg?w=1920&q=75&auto=format",
        "https://cdn.sanity.io/images/3lm68n5v/production/e7ffe418212f76c942fe906ae66cff17867bd602-190x300.jpg",
        "https://cdn.sanity.io/images/otherproj/production/e7ffe418212f76c942fe906ae66cff17867bd602-190x300.png",
        # Standard Ebooks feed covers (#14748)
        "https://standardebooks.org/ebooks/jane-austen/pride-and-prejudice/downloads/cover.jpg",
        "https://standardebooks.org/ebooks/leo-tolstoy/what-is-art/aylmer-maude/downloads/cover-thumbnail.jpg",
        # DOAB cover bitstreams (#14819)
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/62823/Pieruccini_cover_rotomail.jpg?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/178529.2/3D_978-1-968794-04-0.jpeg?sequence=2",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/58032/9783034315760.png%3f200603?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/COVER.JPG?sequence=12",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/Calidad%20de%20la%20educaci%c3%b3n.webp?sequence=1",
    ],
)
def test_is_allowed_cover_url_allowed(url):
    assert utils.is_allowed_cover_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        # unrecognised domains
        "https://evil.com/image.jpg",
        "https://archive.org.evil.com/download/x/page/title",
        # SSRF attempts
        "file:///etc/passwd",
        "http://localhost/image.jpg",
        "http://169.254.169.254/latest/meta-data/",
        # archive.org paths that don't match the allowed patterns
        "https://archive.org/download/goody/page/script.php",
        "https://archive.org/download/goody/notpage/title",
        # ? and # injection into archive.org paths
        "https://archive.org/download/goody?evil=1/page/title",
        "https://archive.org/download/goody#evil/page/title",
        "https://archive.org/services/img/goody?evil/full/pct:600/0/default.jpg",
        "https://archive.org/services/img/goody#evil/full/pct:600/0/default.jpg",
        # covers.openlibrary.org with wrong extension
        "https://covers.openlibrary.org/b/id/15082914.png",
        # gutenberg.org outside /cache/
        "https://www.gutenberg.org/ebooks/1661.epub3.images",
        "https://www.gutenberg.org/cache/",
        "https://www.gutenberg.org/cache/epub/1661/pg1661.cover.small.jpg?evil=1",
        # bookdash.org outside wp-content/uploads, or with query injection
        "https://bookdash.org/books/a-beautiful-day/",
        "https://bookdash.org/wp-content/uploads/evil.jpg?x=1/a.jpg",
        "https://bookdash.org.evil.com/wp-content/uploads/a.jpg",
        # cdn.sanity.io outside /images/
        "https://cdn.sanity.io/files/3lm68n5v/production/e7ffe418212f76c942fe906ae66cff17867bd602.pdf",
        "https://cdn.sanity.io/",
        # standardebooks.org outside the /ebooks/.../downloads/cover path
        "https://standardebooks.org/ebooks/jane-austen/pride-and-prejudice",
        "https://standardebooks.org/ebooks/jane-austen/pride-and-prejudice/downloads/cover.jpg?evil=1",
        "https://standardebooks.org.evil.com/ebooks/x/downloads/cover.jpg",
        # directory.doabooks.org: not an image, not the direct bitstream form, extra query,
        # encoded path separators, a broken escape, whitespace, plain http or a look-alike host
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/172262/PORTADA%2069.pdf?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/48528/bitstream_1?sequence=1",
        "https://directory.doabooks.org/bitstream/20.500.12854/62823/1/Pieruccini_cover_rotomail.jpg",
        "https://directory.doabooks.org/handle/20.500.12854/62823",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/cover.jpg",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/cover.jpg?sequence=1&x=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/cover.jpg?sequence=1#x",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/..%2F..%2Fcover.jpg?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/..%5Ccover.jpg?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/../cover.jpg?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1..2/cover.jpg?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/cover.jpg?sequence=1\n",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/x%zz.jpg?sequence=1",
        "https://directory.doabooks.org/bitstream/handle/20.500.12854/1/my cover.jpg?sequence=1",
        "http://directory.doabooks.org/bitstream/handle/20.500.12854/1/cover.jpg?sequence=1",
        "https://directory.doabooks.org.evil.com/bitstream/handle/20.500.12854/1/cover.jpg?sequence=1",
        # empty string and bare domain
        "",
        "https://archive.org",
    ],
)
def test_is_allowed_cover_url_rejected(url):
    assert utils.is_allowed_cover_url(url) is False


def test_urldecode():
    assert utils.urldecode("http://google.com/search?q=bar&x=y") == (
        "http://google.com/search",
        {"q": "bar", "x": "y"},
    )
    assert utils.urldecode("google.com/search?q=bar&x=y") == (
        "google.com/search",
        {"q": "bar", "x": "y"},
    )
    assert utils.urldecode("http://google.com/search") == (
        "http://google.com/search",
        {},
    )
    assert utils.urldecode("http://google.com/") == ("http://google.com/", {})
    assert utils.urldecode("http://google.com/?") == ("http://google.com/", {})
    assert utils.urldecode("?q=bar") == ("", {"q": "bar"})


# ---------------------------------------------------------------------------
# Cover-upload URL restriction + redirect/address checks.
# Defect 1: look-alike hosts pass the allow-list because of unescaped regex dots.
# Defect 2: a once-validated URL follows redirects (and resolves) to internal
# hosts with no per-hop / private-IP guard.
# ---------------------------------------------------------------------------
import socket as _socket

import httpx2


def _fake_getaddrinfo(mapping):
    """Deterministic, offline getaddrinfo stub: hostname -> IP via `mapping`;
    IP literals pass straight through. Keeps these tests off the network."""

    def _resolver(host, *args, **kwargs):
        ip = mapping.get(host, host)
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (ip, 0))]

    return _resolver


@pytest.mark.parametrize(
    "url",
    [
        # attacker-owned look-alike hosts (dash where the allow-list regex has an
        # unescaped dot) — these are accepted on the unpatched tree (the bug).
        "https://books-google.com/books?id=foo",
        "https://m-media-amazon.com/images/I/51abc123.jpg",
        "https://commons-wikimedia.org/wiki/File:Example.jpg",
        "http://books-google.com/anything",
    ],
)
def test_is_allowed_cover_url_rejects_lookalike_hosts(url):
    # Defect 1: must be rejected once the regex dots are escaped.
    assert utils.is_allowed_cover_url(url) is False


@pytest.mark.asyncio
async def test_download_external_image_blocks_redirect_to_internal(monkeypatch):
    # Defect 2: an allow-listed URL that 302-redirects to an internal
    # (cloud-metadata) host must NOT have the internal bytes fetched/returned.
    def handler(request):
        if request.url.host == "archive.org":
            return httpx2.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx2.Response(200, content=b"INTERNAL-SECRET")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler), follow_redirects=True) as client:
        monkeypatch.setattr(utils, "get_async_session", lambda: client)
        monkeypatch.setattr(_socket, "getaddrinfo", _fake_getaddrinfo({"archive.org": "142.250.1.1"}))
        url = "https://archive.org/download/goody/page/cover.jpg"
        with pytest.raises(utils.DisallowedCoverUrl):
            await utils.download_external_image(url)


@pytest.mark.asyncio
async def test_download_external_image_blocks_allowed_host_resolving_to_private_ip(
    monkeypatch,
):
    # Defect 2 (DNS-rebinding flavour): an allow-listed host that
    # resolves to an RFC1918 address must be blocked before the connect.
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, content=b"INTERNAL-SECRET")),
        follow_redirects=True,
    ) as client:
        monkeypatch.setattr(utils, "get_async_session", lambda: client)
        monkeypatch.setattr(_socket, "getaddrinfo", _fake_getaddrinfo({"archive.org": "10.0.0.5"}))
        url = "https://archive.org/download/goody/page/cover.jpg"
        with pytest.raises(utils.DisallowedCoverUrl):
            await utils.download_external_image(url)


@pytest.mark.asyncio
async def test_download_external_image_allows_legit_public_cover(monkeypatch):
    # Regression guard: a genuine public cover host still downloads (no over-block,
    # no double-check breakage). Passes on both trees.
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, content=b"\xff\xd8JPEGDATA")),
        follow_redirects=True,
    ) as client:
        monkeypatch.setattr(utils, "get_async_session", lambda: client)
        monkeypatch.setattr(
            _socket,
            "getaddrinfo",
            _fake_getaddrinfo({"books.google.com": "142.250.1.1", "m.media-amazon.com": "143.204.1.1"}),
        )
        for url in (
            "https://books.google.com/books/content?id=x&img=1",
            "https://m.media-amazon.com/images/I/51abc123.jpg",
        ):
            body = await utils.download_external_image(url)
            assert body == b"\xff\xd8JPEGDATA"

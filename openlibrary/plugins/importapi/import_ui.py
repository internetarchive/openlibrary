import ipaddress
import json
import re
import socket
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final, Literal, cast, override
from urllib.parse import urljoin, urlsplit

import httpx2
import web

from infogami.utils import delegate
from infogami.utils.flash import add_flash_message
from infogami.utils.template import render_template
from openlibrary.catalog import add_book
from openlibrary.catalog.marc.marc_binary import MarcBinary
from openlibrary.catalog.marc.parse import read_edition
from openlibrary.core.vendors import get_amazon_metadata
from openlibrary.utils.request_context import site


class import_preview(delegate.page):
    path = "/import/preview"
    """Preview page for import API."""

    def GET(self):
        user = site.get().get_user()

        if user is None:
            raise web.unauthorized()
        has_access = user and user.is_librarian_or_higher()
        if not has_access:
            raise web.forbidden()

        req = ImportPreviewRequest.from_input(web.input(provider="amazon", identifier=""))
        # GET requests should not save the import
        req.save = False
        return render_template("import_preview.html", metadata_provider_factory, req)

    def POST(self):
        user = site.get().get_user()

        if user is None:
            raise web.unauthorized()
        has_access = user and user.is_librarian_or_higher()
        if not has_access:
            raise web.forbidden()

        try:
            req = ImportPreviewRequest.from_input(web.input())
        except ValueError as e:
            add_flash_message("error", str(e))
            return render_template("import_preview.html", metadata_provider_factory)

        try:
            result = req.metadata_provider.do_import(req.identifier, req.save)
        except ValueError as e:
            add_flash_message("error", str(e))
            return render_template("import_preview.html", metadata_provider_factory, req=req)

        if req.save:
            add_flash_message("success", "Import successful")
            return web.seeother(result["edition"]["key"])
        else:
            return render_template(
                "import_preview.html",
                metadata_provider_factory,
                req=req,
                result=result,
            )


@dataclass
class ImportPreviewRequest:
    metadata_provider: AbstractMetadataProvider
    identifier: str
    save: bool

    @staticmethod
    def from_input(i: dict) -> ImportPreviewRequest:
        source = cast(str | None, i.get("source"))
        provider = cast(str | None, i.get("provider"))

        if not source and not provider:
            raise ValueError("No provider specified")

        identifier: str | None = None
        if source:
            if ":" not in source:
                raise ValueError("Invalid source provided")

            provider_prefix, identifier = source.split(":", 1)
        elif provider:
            provider_prefix = provider
            identifier = cast(str | None, i.get("identifier"))

        metadata_provider = metadata_provider_factory.get_metadata_provider(provider_prefix)

        if not metadata_provider:
            raise ValueError("Invalid source provided")

        return ImportPreviewRequest(
            metadata_provider=metadata_provider,
            identifier=identifier or "",
            save=i.get("save", "false") == "true",
        )


class AbstractMetadataProvider:
    full_name: str
    id_name: str

    def do_import(self, identifier: str, save: bool):
        """Import metadata from the source."""
        raise NotImplementedError(f"do_import method not implemented for {self.__class__.__name__}")


class AmazonMetadataProvider(AbstractMetadataProvider):
    full_name = "Amazon"
    id_name = "amazon"

    @override
    def do_import(self, identifier: str, save: bool):
        id_type: Literal["asin", "isbn"] = "isbn" if identifier[0].isdigit() else "asin"
        import_record = get_amazon_metadata(id_=identifier, id_type=id_type, high_priority=True, stage_import=False)
        assert import_record, "No metadata found for the given identifier"
        return add_book.load(
            import_record,
            account_key="account/ImportBot",
            save=save,
        )


class IaMetadataProvider(AbstractMetadataProvider):
    full_name = "Internet Archive"
    id_name = "ia"

    @override
    def do_import(self, identifier: str, save: bool):
        # This appears to be causing a circular dependency... only in tests?
        from openlibrary.plugins.importapi.code import ia_importapi

        import_record, from_marc_record = ia_importapi.get_ia_import_record(
            identifier,
            require_marc=False,
            force_import=True,
            preview=not save,
        )
        assert import_record, "No metadata found for the given identifier"
        return add_book.load(
            import_record,
            account_key="account/ImportBot",
            from_marc_record=from_marc_record,
            save=save,
        )


# Raw MARC import fetches a caller-supplied URL server-side, so the whole URL
# (scheme + host) is caller-controlled. Restrict it to the Internet Archive
# download host it is meant for, re-validate every redirect hop, and refuse any
# URL that resolves to a non-public address (loopback / link-local / private /
# cloud-metadata ranges).
ALLOWED_MARC_HOSTS: Final = frozenset({"archive.org"})
MARC_FETCH_TIMEOUT: Final = 30
MARC_MAX_REDIRECTS: Final = 5

# A backslash, whitespace, or control character in the URL is the classic trigger
# for a validator/HTTP-client *parser differential*: ``urllib.parse`` (the guard)
# and ``httpx2`` (what dials) disagree on where the authority ends, so the host we
# check is not the host dialed. We reject these outright and then assert the two
# parsers agree on the host before trusting the allowlist, so the host validated
# below is byte-for-byte the host ``httpx2`` will connect to.
_MARC_URL_DISALLOWED_CHARS: Final = re.compile(r"[\\\s\x00-\x1f\x7f]")


def _marc_host_is_allowed(host: str | None) -> bool:
    """True only for an exact allowed host or a subdomain of one (host-anchored,
    never a substring): archive.org and its ``*.archive.org`` datanodes, but not
    ``archive.org.evil.com`` nor ``evil.com/?x=archive.org``."""
    if not host:
        return False
    host = host.lower()
    return any(host == h or host.endswith("." + h) for h in ALLOWED_MARC_HOSTS)


def _resolves_to_public_host(host: str | None) -> bool:
    """True only if ``host`` resolves and every resolved address is a globally
    routable public IP. Blocks DNS-rebinding and an allowlisted host that points
    at an internal address (``is_global`` is False for loopback, link-local,
    private and reserved ranges, including 169.254.169.254)."""
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        try:
            if not ipaddress.ip_address(info[4][0]).is_global:
                return False
        except ValueError:
            return False
    return bool(infos)


def _marc_host_parsers_agree(url: str) -> bool:
    """True only if the validator's URL parser (``urllib.parse.urlsplit``) and the
    HTTP client's parser (``httpx2.URL``, what actually dials) extract the *same*
    host. A disagreement means the allowlist below would be checked against one
    host while a different host is connected to, which would let the allowlist be
    satisfied for one host while ``httpx2`` dials another."""
    try:
        client_host = httpx2.URL(url).host
    except httpx2.InvalidURL:
        return False
    validator_host = urlsplit(url).hostname
    if validator_host is None or client_host is None:
        return False
    return validator_host.lower() == client_host.lower()


def _validate_marc_url(url: str) -> None:
    # Close the validator/HTTP-client parser differential first: reject URLs
    # carrying a backslash/whitespace/control char, and require the two parsers to
    # agree on the host, so the host validated below is the host httpx2 dials.
    # Without this, the allowlist/public-IP checks can be satisfied for archive.org
    # while httpx2 connects to an attacker host.
    if _MARC_URL_DISALLOWED_CHARS.search(url) or not _marc_host_parsers_agree(url):
        raise ValueError("Unsupported MARC record URL")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not _marc_host_is_allowed(parts.hostname):
        raise ValueError("Unsupported MARC record URL")
    if not _resolves_to_public_host(parts.hostname):
        raise ValueError("Unsupported MARC record URL")


def _fetch_marc(client: httpx2.Client, url: str, headers: dict[str, str]) -> httpx2.Response:
    """Restricted streaming GET for Raw MARC import: allowlisted public host only,
    with a timeout and no automatic redirects — each redirect hop is re-validated
    against the same allowlist before it is followed."""
    for _ in range(MARC_MAX_REDIRECTS + 1):
        _validate_marc_url(url)
        response = client.send(client.build_request("GET", url, headers=headers, timeout=MARC_FETCH_TIMEOUT), stream=True)
        if response.has_redirect_location:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("Failed to fetch MARC record")
            url = urljoin(url, location)
            continue
        return response
    raise ValueError("Failed to fetch MARC record")


class _ChunkReader:
    """Reads exact byte counts from a streaming response without buffering the whole body."""

    def __init__(self, chunks: Iterator[bytes]):
        self._chunks = chunks
        self._buffer = b""

    def read_exact(self, count: int) -> bytes:
        while len(self._buffer) < count:
            try:
                self._buffer += next(self._chunks)
            except StopIteration:
                break
        data, self._buffer = self._buffer[:count], self._buffer[count:]
        return data


class RawMarcMetadataProvider(AbstractMetadataProvider):
    full_name = "Raw MARC"
    id_name = "marc"

    @override
    def do_import(self, identifier: str, save: bool):
        # The "ID" is a url, with a byte offset for the start of the MARC record.
        # Example: "https://archive.org/download/harvard_bibliographic_metadata/20220215_007.bib.mrc:35217689"
        url, offset = identifier.rsplit(":", 1)

        headers = {"Range": f"bytes={offset}-"}
        with httpx2.Client(follow_redirects=False, max_redirects=30) as client:
            response = _fetch_marc(client, url, headers)
            try:
                if response.status_code != 206:
                    # Generic on purpose: echoing the upstream status back to the caller
                    # turns this into an oracle that probes which internal hosts respond.
                    raise ValueError("Failed to fetch MARC record")

                # The first 5 bytes are the length of the MARC record.
                reader = _ChunkReader(response.iter_bytes(chunk_size=64 * 1024))
                marc_data = reader.read_exact(5)
                if len(marc_data) < 5:
                    raise ValueError("Invalid MARC record data: less than 5 bytes received")
                length = int(marc_data[:5])
                if length < 5:
                    raise ValueError("Invalid MARC record data: invalid record length")
                marc_data += reader.read_exact(length - 5)
                if len(marc_data) < length:
                    raise ValueError("Invalid MARC record data: incomplete record")
                marc_record = MarcBinary(marc_data)
                import_record = read_edition(marc_record)
            finally:
                response.close()

        if "source_records" not in import_record:
            import_record["source_records"] = [f"marc:{url}:{offset}:{length}"]

        return add_book.load(
            import_record,
            account_key="account/ImportBot",
            from_marc_record=True,
            save=save,
        )


class GutenbergMetadataProvider(AbstractMetadataProvider):
    full_name = "Project Gutenberg"
    # Matches the ``source_records`` prefix and identifier type that the
    # BookWorm Gutenberg feed writes, so a preview and a harvest agree.
    id_name = "project_gutenberg"

    PUBLICATION_URL = "https://opds-test.pglaf.org/opds/publications?id={}"
    # A bare ebook number, or its gutenberg.org page URL.
    ID_RE = re.compile(r"^(?:https?://(?:www\.)?gutenberg\.org/ebooks/)?(\d+)/?$")

    @override
    def do_import(self, identifier: str, save: bool):
        from openlibrary.bookworm import opds
        from openlibrary.bookworm.harvest import build_session

        match = self.ID_RE.match(identifier.strip())
        if not match:
            raise ValueError(f"Invalid Project Gutenberg id: {identifier!r}")

        response = build_session().get(self.PUBLICATION_URL.format(match[1]), timeout=20)
        response.raise_for_status()
        feed = opds.Feed(provider_name=self.id_name, id_strategy="gutenberg")
        import_record = opds.to_import_record(opds.Publication(**response.json()), feed)
        assert import_record, "No metadata found for the given identifier"
        return add_book.load(
            import_record,
            account_key="account/ImportBot",
            save=save,
        )


class RawJsonMetadataProvider(AbstractMetadataProvider):
    full_name = "Raw import JSON"
    id_name = "json"

    @override
    def do_import(self, identifier: str, save: bool):
        # Avoids the same circular import as IaMetadataProvider.
        from openlibrary.plugins.importapi.code import json_edition_builder

        try:
            obj = json.loads(identifier)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON: {e}") from e
        if not isinstance(obj, dict):
            raise ValueError("The import record must be a JSON object")
        # Built like a JSON POST to /api/import, so the preview shows what that would do.
        import_record = json_edition_builder(obj).get_dict()
        return add_book.load(
            import_record,
            account_key="account/ImportBot",
            save=save,
        )


class MetadataProviderFactory:
    def __init__(self):
        providers = [
            AmazonMetadataProvider(),
            IaMetadataProvider(),
            # RawMarcMetadataProvider(),  # Temporarily disabled
            GutenbergMetadataProvider(),
            RawJsonMetadataProvider(),
        ]
        self.metadata_providers = {provider.id_name: provider for provider in providers}

    def get_metadata_provider(self, provider_name: str) -> AbstractMetadataProvider | None:
        if provider_name not in self.metadata_providers:
            return None
        return self.metadata_providers[provider_name]


metadata_provider_factory = MetadataProviderFactory()


def setup():
    pass


setup()

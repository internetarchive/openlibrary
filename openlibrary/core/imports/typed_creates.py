"""Typed create Patches: the Book Record import flow generalized to a typed tree (#13775).

A typed create is the public Book Record import (``openlibrary/catalog/add_book``)
generalized from a single edition record to an arbitrary typed OL record tree. The
root ``type`` names what is created; nested objects carry their own ``type``; a
nested object WITHOUT a ``key`` is resolved match-or-create, one WITH a ``key``
references an existing record. Every entity is matched with add_book's own matchers
and built with add_book's own doc-builders, so there is exactly one set of
match/create semantics, shared with the Book Record path — and the same status
vocabulary (``matched`` / ``modified`` / ``created``, plus ``referenced`` for a
by-key link).

Alpha-gated and always ``needs_review`` (see :mod:`openlibrary.core.imports.policy`).
Only ``/type/work``, ``/type/edition`` and ``/type/author`` may be created (plus the
``/type/author_role`` link add_book builds); any other type is rejected before a write.
"""

from __future__ import annotations

import json
import logging
import os
import uuid as uuid_lib
from dataclasses import dataclass, field
from functools import cache
from typing import Any

import jsonschema
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT4

from openlibrary.catalog.add_book import (
    build_pool,
    find_match,
    find_matching_work,
    new_work,
    normalize,
    subject_fields,
    update_edition_with_rec_data,
)
from openlibrary.catalog.add_book.load_book import author_import_record_to_author, import_record_to_edition
from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.imports")

WORK_TYPE = "/type/work"
EDITION_TYPE = "/type/edition"
AUTHOR_TYPE = "/type/author"
AUTHOR_ROLE_TYPE = "/type/author_role"

#: The only types a typed create may mint (a hard gate, enforced before any write).
#: ``/type/author_role`` is the internal link construct add_book builds, never a root.
CREATABLE_TYPES = frozenset({WORK_TYPE, EDITION_TYPE, AUTHOR_TYPE})

_ROOT_SCHEMA_FILE = {
    WORK_TYPE: "create.work.schema.json",
    EDITION_TYPE: "create.edition.schema.json",
    AUTHOR_TYPE: "create.author.schema.json",
}

_SCHEMATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "schemata")
_REF_FILES = (
    "shared_definitions.json",
    "work.schema.json",
    "edition.schema.json",
    "author.schema.json",
    "create.definitions.json",
    "create.work.schema.json",
    "create.edition.schema.json",
    "create.author.schema.json",
)
# Fields the Catalog assigns; never carried over from a submitted node.
_MANAGED_FIELDS = frozenset({"key", "type", "revision", "latest_revision", "created", "last_modified"})
# Link attributes that live on the author_role wrapper, not on the author record.
_AUTHOR_LINK_ATTRS = frozenset({"role", "as"})


@dataclass
class ResolvedNode:
    """One node's resolution: the real key it links to and how it got there."""

    type: str
    key: str
    status: str  # created | modified | matched | referenced


@dataclass
class _AuthorLink:
    """A resolved author plus the role they are credited with on a work."""

    resolved: ResolvedNode
    role: str | None


@dataclass
class TypedCreateResult:
    """The outcome (or dry-run plan) of a typed create: every node's match/create status."""

    success: bool
    root: ResolvedNode | None = None
    nodes: list[ResolvedNode] = field(default_factory=list)
    message: str | None = None

    def receipt(self) -> dict:
        """The per-node plan the always-review human approves (and preview returns)."""
        buckets: dict[str, list[dict]] = {"created": [], "modified": [], "matched": [], "referenced": []}
        for node in self.nodes:
            buckets[node.status].append({"type": node.type, "key": node.key})
        return {"root": self.root.key if self.root else None, **buckets}


class TypedCreateError(ValueError):
    """A typed create that cannot be resolved (a dangling reference, a forbidden type)."""


@cache
def _schema_contents(filename: str) -> dict:
    with open(os.path.join(_SCHEMATA_DIR, filename)) as f:
        return json.load(f)


@cache
def _registry() -> Registry:
    resources = [(name, Resource.from_contents(_schema_contents(name), default_specification=DRAFT4)) for name in _REF_FILES]
    return Registry().with_resources(resources)


def root_type(record: object) -> str | None:
    """The ``/type/...`` a record is rooted at, or ``None`` if it is not a typed record."""
    if not isinstance(record, dict):
        return None
    type_ref = record.get("type")
    return type_ref.get("key") if isinstance(type_ref, dict) else None


def is_typed_create(record: object) -> bool:
    """Whether ``record`` is a typed create (a root type a typed create may build)."""
    return root_type(record) in CREATABLE_TYPES


def validate_typed_create(record: dict) -> list[str]:
    """Submit-time validation against the per-type schema; returns errors (``[]`` = valid)."""
    rt = root_type(record)
    if rt not in _ROOT_SCHEMA_FILE:
        return [f"a typed create must be rooted at one of {', '.join(sorted(CREATABLE_TYPES))} via `type`"]
    validator = jsonschema.Draft4Validator(_schema_contents(_ROOT_SCHEMA_FILE[rt]), registry=_registry())
    return [e.message for e in validator.iter_errors(record)]


def _content(node: dict, drop: frozenset[str] = _MANAGED_FIELDS) -> dict:
    """A node's content fields, with Catalog-managed fields (and ``drop``) removed."""
    return {k: v for k, v in node.items() if k not in drop}


def _mint(type_key: str, save: bool) -> str:
    """A real key when saving, or a placeholder for a dry run (add_book's convention)."""
    if save:
        return site.get().new_key(type_key)
    prefix = {WORK_TYPE: "/works/", EDITION_TYPE: "/books/", AUTHOR_TYPE: "/authors/"}[type_key]
    return f"{prefix}__new__{uuid_lib.uuid4()}"


def _require_existing(key: str, expected_type: str) -> None:
    """Resolve a by-key reference to a live record of the expected type, or raise."""
    thing = site.get().get(key)
    if thing is None or thing.type.key != expected_type:
        raise TypedCreateError(f"no {expected_type} at {key!r}")


def _guard_type(node: dict) -> str:
    """The node's creatable type, or raise if it names a type a typed create may not touch."""
    node_type = root_type(node)
    if node_type not in CREATABLE_TYPES:
        raise TypedCreateError(f"a typed create may not create type {node_type!r}")
    return node_type


class _Resolver:
    """Resolves one typed-create tree to a save plan, reusing add_book match-or-create.

    ``edits`` accumulates every doc to write (created or enriched-on-match); the apply
    saves them in one ``save_many`` so the whole plan commits together or not at all.
    """

    def __init__(self, source: str | None, save: bool):
        self.source = source
        self.save = save
        self.edits: list[dict] = []
        self.nodes: list[ResolvedNode] = []

    def _record(self, resolved: ResolvedNode) -> ResolvedNode:
        self.nodes.append(resolved)
        return resolved

    def resolve_author(self, node: dict) -> ResolvedNode:
        _guard_type(node)
        if "key" in node:
            _require_existing(node["key"], AUTHOR_TYPE)
            return self._record(ResolvedNode(AUTHOR_TYPE, node["key"], "referenced"))
        # author_import_record_to_author matches by key/remote_ids/name+dates, returning
        # an existing Author (a Thing) or a new candidate dict — add_book's matcher.
        author = author_import_record_to_author(_content(node, _MANAGED_FIELDS | _AUTHOR_LINK_ATTRS))
        if isinstance(author, dict):  # no match: a new author candidate
            author["key"] = _mint(AUTHOR_TYPE, self.save)
            if self.source:
                author["source_records"] = [self.source]
            self.edits.append(author)
            return self._record(ResolvedNode(AUTHOR_TYPE, author["key"], "created"))
        stored = site.get().get(author["key"])
        if author.dict() != stored.dict():  # the matcher merged death_date / remote_ids
            self.edits.append(author.dict())
            return self._record(ResolvedNode(AUTHOR_TYPE, author["key"], "modified"))
        return self._record(ResolvedNode(AUTHOR_TYPE, author["key"], "matched"))

    def resolve_author_links(self, author_nodes: list[dict]) -> list[_AuthorLink]:
        """Resolve each author node once, keeping the role it is credited with."""
        return [_AuthorLink(self.resolve_author(a), a.get("role")) for a in author_nodes]

    def resolve_work(self, node: dict, authors: list[_AuthorLink]) -> ResolvedNode:
        _guard_type(node)
        if "key" in node:
            _require_existing(node["key"], WORK_TYPE)
            return self._record(ResolvedNode(WORK_TYPE, node["key"], "referenced"))
        # add_book keys work matching on the authors' catalogue of works, so a work is
        # only deduped when its authorship is known; a title-only work always creates.
        edition_like: dict[str, Any] = {"title": node["title"]}
        rec_like: dict[str, Any] = {"title": node["title"]}
        for subject in subject_fields:
            if subject in node:
                rec_like[subject] = node[subject]
        if authors:
            edition_like["authors"] = [{"key": link.resolved.key} for link in authors]
            rec_like["authors"] = [{"role": link.role} if link.role else {} for link in authors]
            if wkey := find_matching_work(edition_like):
                return self._merge_matched_work(wkey, rec_like)
        work = new_work(edition_like, rec_like, save=self.save)  # title + subjects + author_role links
        # Overlay the remaining work content fields new_work does not carry.
        for k, v in _content(node, _MANAGED_FIELDS | {"authors", "editions"}).items():
            work.setdefault(k, v)
        self.edits.append(work)
        return self._record(ResolvedNode(WORK_TYPE, work["key"], "created"))

    def _merge_matched_work(self, wkey: str, rec: dict) -> ResolvedNode:
        """Merge the create's new subjects into a matched work, as add_book's load_data does."""
        work = site.get().get(wkey).dict()
        changed = False
        for subject_field in subject_fields:
            existing = [normalize(s) for s in work.get(subject_field, [])]
            for subject in rec.get(subject_field, []):
                if normalize(subject) not in existing:
                    work.setdefault(subject_field, []).append(subject)
                    existing.append(normalize(subject))
                    changed = True
        if changed:
            self.edits.append(work)
            return self._record(ResolvedNode(WORK_TYPE, wkey, "modified"))
        return self._record(ResolvedNode(WORK_TYPE, wkey, "matched"))

    def resolve_edition(self, node: dict, work_key: str) -> ResolvedNode:
        _guard_type(node)
        if "key" in node:
            _require_existing(node["key"], EDITION_TYPE)
            return self._record(ResolvedNode(EDITION_TYPE, node["key"], "referenced"))
        rec = _content(node, _MANAGED_FIELDS | {"works"})
        if "source_records" not in rec and self.source:
            rec["source_records"] = [self.source]
        if (pool := build_pool(rec)) and (match := find_match(rec, pool)):
            existing = site.get().get(match)
            if update_edition_with_rec_data(rec, None, existing, self.save):
                self.edits.append(existing.dict())
                return self._record(ResolvedNode(EDITION_TYPE, match, "modified"))
            return self._record(ResolvedNode(EDITION_TYPE, match, "matched"))
        edition = import_record_to_edition(rec)
        edition["works"] = [{"key": work_key}]
        edition["key"] = _mint(EDITION_TYPE, self.save)
        self.edits.append(edition)
        return self._record(ResolvedNode(EDITION_TYPE, edition["key"], "created"))


def _source_of(record: dict) -> str | None:
    """The edition-anchored provenance a created node is stamped with (add_book stamps
    created authors with ``source_records[0]``), or ``None`` when the tree has no edition.
    """
    # XXX(provenance): edition-less typed creates have no source_records anchor — revisit with Mek before extending the schema.
    if sources := record.get("source_records"):  # an edition-rooted create
        return sources[0]
    for edition in record.get("editions", []):
        if sources := edition.get("source_records"):
            return sources[0]
    return None


def apply_typed_create(record: dict, *, save: bool = True) -> TypedCreateResult:
    """Resolve a typed create to a save plan and (unless ``save`` is false) write it.

    Every node is matched-or-created with add_book's matchers/builders in dependency
    order; children link to their parent's resolved key; the whole plan is saved with
    one ``save_many`` so a failure leaves no partial tree. A dry run (``save=False``)
    returns the same per-node plan without writing.
    """
    if errors := validate_typed_create(record):
        return TypedCreateResult(False, message="; ".join(errors))
    try:
        resolver = _Resolver(_source_of(record), save)
        root = _resolve_root(resolver, record)
    except TypedCreateError as e:
        return TypedCreateResult(False, message=str(e))

    if save and resolver.edits:
        site.get().save_many(resolver.edits, comment="BookWorm typed create", action="create")
    result = TypedCreateResult(True, root=root, nodes=resolver.nodes)
    logger.info("typed create applied: root=%s nodes=%d save=%s", root.key, len(resolver.nodes), save)
    return result


def _resolve_root(resolver: _Resolver, record: dict) -> ResolvedNode:
    """Resolve the tree in dependency order, keyed on the root type."""
    rt = root_type(record)
    if rt == WORK_TYPE:
        authors = resolver.resolve_author_links(record.get("authors", []))
        root = resolver.resolve_work(record, authors)
        for edition in record.get("editions", []):
            resolver.resolve_edition(edition, root.key)
        return root
    if rt == AUTHOR_TYPE:
        author = resolver.resolve_author(record)
        # The root author is resolved once; every nested work is credited to it.
        credit = [_AuthorLink(author, None)]
        for work in record.get("works", []):
            resolver.resolve_work(work, credit)
        return author
    # Edition root: the work is resolved first so the edition can link to its key.
    work = resolver.resolve_work(record["works"][0], [])
    return resolver.resolve_edition(record, work.key)

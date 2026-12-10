"""create-relational Patches: one new Work with new linked Authors and Editions (#13775).

A create-relational Patch creates several *new* records at once and links them:
one Work, the Authors that wrote it, and the Editions that realise it. The
Editions reference the new Work and the Authors attach to it, so the whole bundle
is minted and saved in a single transaction. Its envelope is
``{"op": "create-relational", "work": {...}, "authors": [...], "editions": [...]}``
and is validated against the published schema in ``openlibrary/schemata/``.
Alpha-gated and always ``needs_review`` (see :mod:`openlibrary.core.imports.policy`).

Creating a single standalone record is the create-raw Patch's job, and attaching a
new child to an *existing* parent (e.g. a new Edition under an existing Work) is a
create-raw too, since its key is already known. create-relational exists for the
case create-raw cannot express: children that reference a parent whose key is only
minted as the bundle is saved.
"""

import json
import logging
import os
from dataclasses import dataclass, field
from functools import cache

import jsonschema
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT4

from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.imports")

WORK_TYPE = "/type/work"
EDITION_TYPE = "/type/edition"
AUTHOR_TYPE = "/type/author"
AUTHOR_ROLE_TYPE = "/type/author_role"

_SCHEMATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "schemata")
_SCHEMA_FILE = "create_relational.schema.json"
# The entity schemas the create-relational schema $refs into, plus shared definitions.
_REF_FILES = (
    "shared_definitions.json",
    "work.schema.json",
    "edition.schema.json",
    "author.schema.json",
    _SCHEMA_FILE,
)
# Fields the Catalog assigns; never carried over from a submitted record.
_MANAGED_FIELDS = ("key", "type", "revision", "latest_revision", "created", "last_modified")


@dataclass
class RelationalCreateResult:
    """The outcome of applying a create-relational Patch to the live catalog."""

    created: bool
    keys: list[str] = field(default_factory=list)
    message: str | None = None


@cache
def _schema_contents(filename: str) -> dict:
    with open(os.path.join(_SCHEMATA_DIR, filename)) as f:
        return json.load(f)


@cache
def _registry() -> Registry:
    resources = [(name, Resource.from_contents(_schema_contents(name), default_specification=DRAFT4)) for name in _REF_FILES]
    return Registry().with_resources(resources)


def is_create_relational(record: object) -> bool:
    """Whether ``record`` is a create-relational envelope."""
    return isinstance(record, dict) and record.get("op") == "create-relational"


def validate_create_relational(record: dict) -> list[str]:
    """Submit-time validation; returns human-readable errors (``[]`` = valid)."""
    validator = jsonschema.Draft4Validator(_schema_contents(_SCHEMA_FILE), registry=_registry())
    if errors := [e.message for e in validator.iter_errors(record)]:
        return errors
    if not record.get("authors") and not record.get("editions"):
        return ["A create-relational patch must create at least one linked author or edition; to create a standalone work use op=create-raw."]
    return []


def _body(record: dict) -> dict:
    """A submitted record's content with the Catalog-assigned fields dropped."""
    return {k: v for k, v in record.items() if k not in _MANAGED_FIELDS}


def apply_create_relational(record: dict) -> RelationalCreateResult:
    """Create the new Work, Authors and Editions from a validated Patch in one save.

    Mints every key first (authors, then the work, then editions), links the
    editions to the new work and the authors onto it, and saves the whole bundle
    with ``save_many`` so any failure leaves no orphan records. A late validation
    failure returns ``created=False`` with the reason.
    """
    if errors := validate_create_relational(record):
        return RelationalCreateResult(False, message="; ".join(errors))

    s = site.get()
    authors = record.get("authors", [])
    editions = record.get("editions", [])

    author_keys = [s.new_key(AUTHOR_TYPE) for _ in authors]
    work_key = s.new_key(WORK_TYPE)
    edition_keys = [s.new_key(EDITION_TYPE) for _ in editions]

    docs = [{"key": key, "type": {"key": AUTHOR_TYPE}, **_body(author)} for key, author in zip(author_keys, authors)]
    work_doc = {"key": work_key, "type": {"key": WORK_TYPE}, **_body(record["work"])}
    if author_keys:
        work_doc["authors"] = [{"type": {"key": AUTHOR_ROLE_TYPE}, "author": {"key": key}} for key in author_keys]
    docs.append(work_doc)
    docs += [{"key": key, "type": {"key": EDITION_TYPE}, **_body(edition), "works": [{"key": work_key}]} for key, edition in zip(edition_keys, editions)]

    s.save_many(docs, comment="BookWorm create-relational", action="create-relational")
    keys = [*author_keys, work_key, *edition_keys]
    logger.info("create-relational applied: %s", ", ".join(keys))
    return RelationalCreateResult(True, keys=keys, message=f"created {len(keys)} linked record(s)")

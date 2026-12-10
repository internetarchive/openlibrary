"""create-raw Patches: direct standalone Work / Edition / Author creates (#13775).

A create-raw Patch writes one new record straight to the Catalog, bypassing the
Book Record matching of the ``create`` path. Its envelope is
``{"op": "create-raw", "entity": "work|edition|author", "record": {...}}`` and is
validated against the published per-entity schema in ``openlibrary/schemata/``.
Alpha-gated and always ``needs_review`` (see :mod:`openlibrary.core.imports.policy`).
"""

import json
import logging
import os
from dataclasses import dataclass
from functools import cache

import jsonschema
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT4

from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.imports")

# entity -> (infogami type, key prefix, published create-raw schema file).
CREATE_RAW_ENTITIES: dict[str, tuple[str, str, str]] = {
    "work": ("/type/work", "/works/", "create_raw.work.schema.json"),
    "edition": ("/type/edition", "/books/", "create_raw.edition.schema.json"),
    "author": ("/type/author", "/authors/", "create_raw.author.schema.json"),
}

_SCHEMATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "schemata")
# Entity schemas the create-raw schemas $ref into, plus shared definitions.
_REF_FILES = (
    "shared_definitions.json",
    "work.schema.json",
    "edition.schema.json",
    "author.schema.json",
    "create_raw.work.schema.json",
    "create_raw.edition.schema.json",
    "create_raw.author.schema.json",
)


@dataclass
class CreateRawResult:
    """The outcome of applying a create-raw Patch to the live catalog."""

    created: bool
    key: str | None = None
    message: str | None = None


@cache
def _schema_contents(filename: str) -> dict:
    with open(os.path.join(_SCHEMATA_DIR, filename)) as f:
        return json.load(f)


@cache
def _registry() -> Registry:
    resources = [(name, Resource.from_contents(_schema_contents(name), default_specification=DRAFT4)) for name in _REF_FILES]
    return Registry().with_resources(resources)


def create_raw_entity(record: object) -> str | None:
    """The entity a create-raw envelope targets, or ``None`` if it isn't one."""
    if not isinstance(record, dict):
        return None
    entity = record.get("entity")
    return entity if entity in CREATE_RAW_ENTITIES else None


def validate_create_raw(record: dict) -> list[str]:
    """Submit-time validation; returns human-readable errors (``[]`` = valid)."""
    entity = create_raw_entity(record)
    if entity is None:
        return [f"create-raw must target one of {', '.join(CREATE_RAW_ENTITIES)} via `entity`"]
    _type, _prefix, schema_file = CREATE_RAW_ENTITIES[entity]
    validator = jsonschema.Draft4Validator(_schema_contents(schema_file), registry=_registry())
    return [e.message for e in validator.iter_errors(record)]


def apply_create_raw(record: dict) -> CreateRawResult:
    """Create one new record from a validated create-raw Patch, saving it.

    Builds the entity doc from ``record['record']``, mints a key and saves. A late
    validation failure returns ``created=False`` with the reason.
    """
    if errors := validate_create_raw(record):
        return CreateRawResult(False, message="; ".join(errors))

    entity = record["entity"]
    type_key, _prefix, _schema = CREATE_RAW_ENTITIES[entity]
    body = {k: v for k, v in record["record"].items() if k not in ("key", "type", "revision", "latest_revision", "created", "last_modified")}

    s = site.get()
    key = s.new_key(type_key)
    doc = {"key": key, "type": {"key": type_key}, **body}
    s.save(doc, comment=f"BookWorm create-raw {entity}", action="create-raw")
    logger.info("create-raw applied: %s", key)
    return CreateRawResult(True, key=key, message=f"created {key}")

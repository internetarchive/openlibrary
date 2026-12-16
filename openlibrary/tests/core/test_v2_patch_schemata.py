"""Spec tests for the v2 import Patch schemata (``openlibrary/schemata/ops``).

Pure JSON Schema checks with no engine or site: each worked example validates against
the top-level ``patch.schema.json``, and the invariants the contract depends on
(required provenance, UUID id, explicit op, v2 version, no stray fields, clean oneOf
discrimination) each fail closed. The schemata are the v2 contract, so a green here is
the definition of the shape holding.
"""

import json
from pathlib import Path

import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT4

_SCHEMATA = Path(__file__).parents[2] / "schemata"
_V2 = _SCHEMATA / "v2"
_OPS = _V2 / "ops"

_PARENT = (
    "shared_definitions.json",
    "work.schema.json",
    "edition.schema.json",
    "author.schema.json",
    "create.definitions.json",
    "create.work.schema.json",
    "create.edition.schema.json",
    "create.author.schema.json",
)
_OPS_FILES = (
    "definitions.json",
    "create.schema.json",
    "edit.schema.json",
    "delete.schema.json",
    "patch.schema.json",
)


def _load(path: Path) -> dict:
    return json.loads(path.read_text())


@pytest.fixture(scope="module")
def registry() -> Registry:
    resources = [(n, Resource.from_contents(_load(_SCHEMATA / n), default_specification=DRAFT4)) for n in _PARENT]
    resources += [(n, Resource.from_contents(_load(_OPS / n), default_specification=DRAFT4)) for n in _OPS_FILES]
    return Registry().with_resources(resources)


@pytest.fixture(scope="module")
def validate(registry):
    patch = _load(_OPS / "patch.schema.json")
    validator = jsonschema.Draft4Validator(patch, registry=registry)

    def _validate(doc: dict) -> list[str]:
        return [e.message for e in validator.iter_errors(doc)]

    return _validate


def _example(name: str) -> dict:
    return _load(_OPS / "examples" / name)


@pytest.mark.parametrize("name", ["create.work.json", "edit.work.json", "delete.work.json"])
def test_examples_validate(validate, name):
    assert validate(_example(name)) == []


def test_every_schema_file_is_valid_json():
    for path in _V2.rglob("*.json"):
        _load(path)
    _load(_V2 / "context.jsonld")


def test_stray_patch_field_rejected(validate):
    doc = _example("create.work.json") | {"bogus": 1}
    assert validate(doc)


def test_provenance_required(validate):
    doc = _example("create.work.json")
    del doc["source_records"]
    assert validate(doc)


def test_op_must_be_known(validate):
    doc = _example("create.work.json") | {"op": "frobnicate"}
    assert validate(doc)


def test_id_must_be_uuid(validate):
    doc = _example("edit.work.json") | {"id": "not-a-uuid"}
    assert validate(doc)


def test_version_pins_to_v2(validate):
    doc = _example("edit.work.json") | {"version": "1"}
    assert validate(doc)


def test_version_required(validate):
    doc = _example("create.work.json")
    del doc["version"]
    assert validate(doc)


def test_edit_requires_operations(validate):
    doc = _example("edit.work.json")
    del doc["operations"]
    assert validate(doc)


def test_delete_target_must_be_a_reference(validate):
    doc = _example("delete.work.json")
    doc["record"] = {"type": {"key": "/type/work"}, "title": "not a reference"}
    assert validate(doc)

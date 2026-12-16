"""Spec tests for the v2 import Patch schemata (``openlibrary/schemata/v2/ops``).

Pure JSON Schema checks with no engine or site. Every ``$ref`` is resolved straight off
disk by on-disk relative path: this test pre-registers **no** schema files, so a ref that
points at an unshipped or mis-pathed schema fails to resolve here instead of silently
passing. Each worked example is validated against both the top-level ``patch.schema.json``
and its own per-op schema — end to end, through the frozen v1 ``create.*`` / ``shared_*``
schemata reached via ``../../`` — and the invariants the contract depends on (required
provenance, explicit ``op`` + ``version``, UUID ``id``, no stray fields, clean ``oneOf``
discrimination) each fail closed. The schemata are the v2 contract, so a green here is the
definition of the shape holding.
"""

import json
from pathlib import Path

import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.exceptions import NoSuchResource
from referencing.jsonschema import DRAFT4

_V2 = Path(__file__).parents[2] / "schemata" / "v2"
_OPS = _V2 / "ops"
_PATCH = _OPS / "patch.schema.json"

_FILE_PREFIX = "file://"

# example file -> the per-op schema it must also validate against standalone
_EXAMPLES = {
    "create.work.json": "create.schema.json",
    "edit.work.json": "edit.schema.json",
    "delete.work.json": "delete.schema.json",
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text())


def _retrieve(uri: str) -> Resource:
    # Fetch a $ref target straight off disk. Nothing is pre-registered, so a ref pointing
    # at a file that is not shipped (or at the wrong path) raises here rather than passing.
    if not uri.startswith(_FILE_PREFIX):
        raise NoSuchResource(ref=uri)
    return Resource.from_contents(_load(Path(uri[len(_FILE_PREFIX) :])), default_specification=DRAFT4)


def _validator(schema_path: Path) -> jsonschema.Draft4Validator:
    base = schema_path.resolve().as_uri()
    # Anchor the schema's base URI at its real file location so its relative $refs
    # (siblings by bare name; the frozen v1 schemata via ../../) resolve on disk.
    contents = _load(schema_path) | {"id": base}
    registry = Registry(retrieve=_retrieve).with_resource(
        uri=base, resource=Resource.from_contents(contents, default_specification=DRAFT4)
    )
    return jsonschema.Draft4Validator(contents, registry=registry)


def _errors(schema_path: Path, doc: dict) -> list[str]:
    return [e.message for e in _validator(schema_path).iter_errors(doc)]


def _example(name: str) -> dict:
    return _load(_OPS / "examples" / name)


@pytest.mark.parametrize("name", list(_EXAMPLES))
def test_example_validates_against_patch(name):
    assert _errors(_PATCH, _example(name)) == []


@pytest.mark.parametrize(("name", "op_schema"), list(_EXAMPLES.items()))
def test_example_validates_against_its_op_schema_end_to_end(name, op_schema):
    # Resolves every $ref from disk — including the frozen v1 create.*/shared schemata
    # reached via ../../ — with no pre-wired registry. Guards the unshipped-$ref gap.
    assert _errors(_OPS / op_schema, _example(name)) == []


def test_every_schema_file_is_valid_json():
    for path in _V2.rglob("*.json"):
        _load(path)
    _load(_V2 / "context.jsonld")


def test_stray_patch_field_rejected():
    assert _errors(_PATCH, _example("create.work.json") | {"bogus": 1})


def test_provenance_required():
    doc = _example("create.work.json")
    del doc["source_records"]
    assert _errors(_PATCH, doc)


def test_op_must_be_known():
    assert _errors(_PATCH, _example("create.work.json") | {"op": "frobnicate"})


def test_id_must_be_uuid():
    assert _errors(_PATCH, _example("edit.work.json") | {"id": "not-a-uuid"})


def test_version_pins_to_v2():
    assert _errors(_PATCH, _example("edit.work.json") | {"version": "1"})


def test_version_required():
    doc = _example("create.work.json")
    del doc["version"]
    assert _errors(_PATCH, doc)


def test_edit_requires_operations():
    doc = _example("edit.work.json")
    del doc["operations"]
    assert _errors(_PATCH, doc)


def test_delete_target_must_be_a_reference():
    doc = _example("delete.work.json")
    doc["record"] = {"type": {"key": "/type/work"}, "title": "not a reference"}
    assert _errors(_PATCH, doc)

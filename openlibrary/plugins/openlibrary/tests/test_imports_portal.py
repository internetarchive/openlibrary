"""Tests for the registries behind /developers/imports."""

import json
import re
from pathlib import Path

from openlibrary.plugins.openlibrary.imports_portal import (
    CATEGORIES,
    SCHEMA_FILES,
    SECTIONS,
    SUPPORTED,
    build_context,
    build_playground,
    imports_portal_section,
    load_schema,
)

TEMPLATES = Path(__file__).parents[3] / "templates"


def _cap(cap_id):
    return next(cap for category in CATEGORIES for cap in category.capabilities if cap.id == cap_id)


def test_every_section_has_a_template_and_a_route():
    for section in SECTIONS:
        assert (TEMPLATES / "imports" / f"{section.id}.html.jinja").is_file()
        assert re.fullmatch(imports_portal_section.path, f"/developers/imports/{section.id}")


def test_capability_ids_and_numbers_are_unique():
    caps = [cap for category in CATEGORIES for cap in category.capabilities]
    ids = [cap.id for cap in caps]
    numbers = [cap.number for cap in caps]
    assert len(ids) == len(set(ids))
    assert len(numbers) == len(set(numbers))


def test_exactly_the_book_record_is_supported_today():
    supported = [cap for category in CATEGORIES for cap in category.capabilities if cap.status is SUPPORTED]
    assert [cap.id for cap in supported] == ["book-record"]


def test_every_referenced_record_type_has_a_schema_on_disk():
    # The audit the page exists to make: a capability may only claim a schema we
    # actually ship (the "edit" type validates against the record schemas, which
    # are covered by the four files below).
    for category in CATEGORIES:
        for cap in category.capabilities:
            if cap.record_type and cap.record_type != "edit":
                assert cap.record_type in SCHEMA_FILES
                assert load_schema(cap.record_type) is not None


def test_each_schema_parses_into_fields():
    for record_type in SCHEMA_FILES:
        doc = load_schema(record_type)
        assert doc is not None
        assert doc.fields
        assert all(f.coarse in {"string", "number", "integer", "boolean", "array", "object", "any"} for f in doc.fields)


def test_book_record_playground_enforces_the_import_schema():
    spec = build_playground(_cap("book-record"))
    # Serializes to JSON the page can embed and the browser can parse.
    assert json.loads(json.dumps(spec)) == spec
    assert spec["mode"] == "schema"
    assert set(spec["required"]) == {"title", "source_records", "authors", "publishers", "publish_date"}
    assert spec["additionalProperties"] is False
    assert spec["example"]["title"]


def test_edit_playground_checks_the_ir_envelope_not_a_schema():
    spec = build_playground(_cap("edit-patch"))
    assert spec["mode"] == "edit"
    assert set(spec["targets"]) == {"work", "edition", "author"}
    assert set(spec["verbs"]) == {"set", "add", "remove", "unset"}


def test_planned_types_fall_back_to_a_json_check():
    spec = build_playground(_cap("edition-record"))
    assert spec["mode"] == "json"
    assert spec["example"]


def test_create_examples_only_use_fields_their_schema_allows():
    # Regression for examples contradicting the schema rendered beside them: when
    # a record schema forbids extra properties, the example must not carry a field
    # that schema does not define (caught _AUTHOR_RECORD_EXAMPLE's stray `works`).
    for category in CATEGORIES:
        for cap in category.capabilities:
            doc = load_schema(cap.record_type) if cap.record_type in SCHEMA_FILES else None
            if doc and cap.example and not doc.additional_properties:
                allowed = set(json.loads(doc.raw).get("properties", {}))
                extra = set(cap.example) - allowed
                assert not extra, f"{cap.id} example has fields not in the {cap.record_type} schema: {extra}"


def test_work_record_example_authors_use_the_author_role_wrapper():
    # work.schema.json's author_role requires the {type, author} wrapper.
    for entry in _cap("work-record").example["authors"]:
        assert entry["type"]["key"] == "/type/author_role"
        assert "author" in entry


def test_build_context_loads_only_what_a_section_needs():
    assert not build_context("overview").schemas
    patch_types = build_context("patch-types")
    assert patch_types.schemas
    # The schemas are keyed by record type for inline display, and every type's
    # playground is pre-serialized to embeddable JSON.
    assert "import" in patch_types.schemas
    assert "book-record" in patch_types.playgrounds
    assert "edit-patch" in patch_types.playgrounds
    assert json.loads(patch_types.playgrounds["book-record"])["mode"] == "schema"

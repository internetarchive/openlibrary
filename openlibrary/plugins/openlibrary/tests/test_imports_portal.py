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
    build_playground_spec,
    imports_portal_section,
    load_schema,
)

TEMPLATES = Path(__file__).parents[3] / "templates"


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


def test_playground_spec_is_valid_and_matches_the_import_schema():
    spec = build_playground_spec()
    # Serializes to JSON the page can embed and the browser can parse.
    assert json.loads(json.dumps(spec)) == spec
    assert set(spec["required"]) == {"title", "source_records", "authors", "publishers", "publish_date"}
    assert spec["additionalProperties"] is False
    assert spec["example"]["title"]


def test_build_context_loads_only_what_a_section_needs():
    assert not build_context("overview").schemas
    assert build_context("schemas").schemas
    assert build_context("playground").playground_spec

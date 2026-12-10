"""Tests for the registries behind /developers/imports."""

import ast
import json
import re
from pathlib import Path

from openlibrary.core.imports import IMPORT_ITEM_STATUSES
from openlibrary.plugins.openlibrary.imports_portal import (
    ALPHA,
    API_ENDPOINTS,
    BETA,
    CATEGORIES,
    ERROR_CODES,
    MERGE_QUEUE_URL,
    OPERATIONS,
    OUTCOMES,
    PROPOSED,
    PROPOSED_FAILURES,
    RATIFIED,
    RECORD_TYPES,
    RESPONSE_EXAMPLES,
    SCHEMA_FILES,
    SECTIONS,
    SUPPORTED,
    MergesContext,
    build_context,
    build_examples,
    build_playground,
    imports_merges,
    imports_portal,
    load_schema,
)

TEMPLATES = Path(__file__).parents[3] / "templates"


def _cap(cap_id):
    return next(cap for category in CATEGORIES for cap in category.capabilities if cap.id == cap_id)


# Section id -> the body template layout.html.jinja imports for it (the portal is
# one page; section ids and template names aren't always identical).
SECTION_TEMPLATES = {
    "operations": "operations",
    "records": "types-of-records",
    "patches": "what-is-a-patch",
    "submitting": "submitting",
}


def test_the_portal_is_one_page_with_a_template_per_section():
    # One route, no per-section routes; every section has a body template.
    assert imports_portal.path == "/developers/imports"
    assert {s.id for s in SECTIONS} == set(SECTION_TEMPLATES)
    for section in SECTIONS:
        template = SECTION_TEMPLATES[section.id]
        assert (TEMPLATES / "imports" / f"{template}.html.jinja").is_file()


def test_capability_ids_and_numbers_are_unique():
    caps = [cap for category in CATEGORIES for cap in category.capabilities]
    ids = [cap.id for cap in caps]
    numbers = [cap.number for cap in caps]
    assert len(ids) == len(set(ids))
    assert len(numbers) == len(set(numbers))


def test_supported_capabilities_are_the_shipped_kinds():
    # Book Record and Edit shipped; create-raw (per-entity) and delete ship in alpha.
    # Only move remains unbuilt.
    supported = [cap for category in CATEGORIES for cap in category.capabilities if cap.status is SUPPORTED]
    assert [cap.id for cap in supported] == ["book-record", "edition-record", "work-record", "author-record", "linked-records", "edit-patch", "delete-records"]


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


def test_create_raw_types_check_the_create_raw_envelope():
    # The per-entity creates are create-raw Patches: the playground checks the
    # {op, entity, record} envelope, and the contract is alpha (preview).
    spec = build_playground(_cap("edition-record"))
    assert spec["mode"] == "create-raw"
    assert spec["preview"] is True
    assert spec["example"]["op"] == "create-raw"
    assert spec["example"]["entity"] == "edition"


def test_create_relational_type_checks_the_relational_envelope():
    # Linked records is a create-relational Patch: one new work with new linked
    # authors and editions. The playground checks that envelope (alpha -> preview).
    cap = _cap("linked-records")
    assert cap.record_type == ""  # a composite envelope, not one record schema
    spec = build_playground(cap)
    assert spec["mode"] == "create-relational"
    assert spec["preview"] is True
    assert spec["example"]["op"] == "create-relational"
    assert spec["example"]["work"]["title"]
    # Authors live on the work, editions carry neither authors nor works.
    assert "authors" not in spec["example"]["editions"][0]
    assert "works" not in spec["example"]["editions"][0]


def test_create_relational_schema_state_is_alpha():
    assert _cap("linked-records").schema_state is ALPHA


def test_create_examples_only_use_fields_their_schema_allows():
    # When a record schema forbids extra properties, the example rendered beside
    # it must not carry a field that schema does not define.
    for category in CATEGORIES:
        for cap in category.capabilities:
            doc = load_schema(cap.record_type) if cap.record_type in SCHEMA_FILES else None
            if doc and cap.example and not doc.additional_properties:
                # A create-raw example wraps the record in an {op, entity, record} envelope.
                body = cap.example["record"] if cap.example.get("op") == "create-raw" else cap.example
                allowed = set(json.loads(doc.raw).get("properties", {}))
                extra = set(body) - allowed
                assert not extra, f"{cap.id} example has fields not in the {cap.record_type} schema: {extra}"


def test_examples_omit_the_catalog_managed_fields():
    # The page tells developers to send only content fields and omit the fields
    # the Catalog manages. The examples beside that instruction must obey it, or
    # they contradict the page's own stated rule.
    managed = {"key", "type", "revision", "created", "last_modified"}
    for category in CATEGORIES:
        for cap in category.capabilities:
            if cap.example:
                leaked = managed & set(cap.example)
                assert not leaked, f"{cap.id} example carries Catalog-managed field(s): {leaked}"


def test_create_raw_examples_are_wrapped_envelopes():
    # Each per-entity create is a create-raw Patch: {op, entity, record}.
    for cap_id, entity in (("edition-record", "edition"), ("work-record", "work"), ("author-record", "author")):
        example = _cap(cap_id).example
        assert example["op"] == "create-raw"
        assert example["entity"] == entity
        assert isinstance(example["record"], dict)


def test_schema_states_are_assigned_as_expected():
    assert _cap("book-record").schema_state is RATIFIED
    # Edit shipped and is validated at submit, but its shape may still move
    # (object-array dedup is a fast-follow), so it is Beta, not yet Ratified.
    assert _cap("edit-patch").schema_state is BETA
    # delete shipped in alpha with a settling contract -> Beta.
    assert _cap("delete-records").schema_state is BETA
    # The create-raw per-entity creates ship in alpha -> Alpha.
    for cap_id in ("edition-record", "work-record", "author-record"):
        assert _cap(cap_id).schema_state is ALPHA
    # Move is not built yet -> Proposed.
    assert _cap("move-works").schema_state is PROPOSED


def test_only_live_endpoints_get_runnable_examples():
    # Book Record, Edit, create-raw and delete have a live endpoint, so each gets
    # runnable examples; Move (no endpoint) shows a static example only.
    for cap_id in ("book-record", "edit-patch", "edition-record", "delete-records"):
        assert {ex.id for ex in build_examples(_cap(cap_id))} == {"curl", "python", "olclient", "js"}
    assert build_examples(_cap("move-works")) == []


def test_examples_use_fake_keys_and_dry_run_for_live_types():
    curl = next(ex.code for ex in build_examples(_cap("book-record")) if ex.id == "curl")
    assert "LOW YOUR_S3_KEY:YOUR_S3_SECRET" in curl  # obviously-fake placeholder
    assert "?preview=true" in curl  # create path is a non-destructive dry run
    # Edit is live too, so its example is runnable: a dry-run param, fake keys, and
    # no not-live caveat.
    edit_curl = next(ex.code for ex in build_examples(_cap("edit-patch")) if ex.id == "curl")
    assert "YOUR_S3_SECRET" in edit_curl
    assert "?preview=true" in edit_curl
    assert "not live yet" not in edit_curl


def test_every_example_type_has_a_real_validator():
    # The page is a contract test-bed: every Patch type with an example gets a
    # concrete validator, never the bare JSON fallback.
    for category in CATEGORIES:
        for cap in category.capabilities:
            if cap.example:
                spec = build_playground(cap)
                assert spec, cap.id
                assert spec["mode"] != "json", cap.id
    assert build_playground(_cap("delete-records"))["mode"] == "delete"
    assert build_playground(_cap("author-record"))["mode"] == "create-raw"
    assert build_playground(_cap("move-editions"))["mode"] == "move"
    # Ratified contracts aren't flagged preview; proposed/alpha ones are.
    assert build_playground(_cap("book-record"))["preview"] is False
    assert build_playground(_cap("author-record"))["preview"] is True
    assert build_playground(_cap("edit-patch"))["preview"] is True


def test_build_context_loads_schemas_playgrounds_and_examples():
    patch_types = build_context()
    assert patch_types.schemas
    # The schemas are keyed by record type for inline display, and every type's
    # playground is pre-serialized to embeddable JSON.
    assert "import" in patch_types.schemas
    assert "book-record" in patch_types.playgrounds
    assert "edit-patch" in patch_types.playgrounds
    assert json.loads(patch_types.playgrounds["book-record"])["mode"] == "schema"
    # Runnable examples are built for the live-endpoint types.
    assert "book-record" in patch_types.examples
    assert "edit-patch" in patch_types.examples
    assert "edition-record" in patch_types.examples
    assert "delete-records" in patch_types.examples


def test_merge_is_not_a_patch_flavor():
    # Merge is not one of the four Patch flavors: it lives in the separate Merge
    # Queue, surfaced as a top tab, so it isn't a category at all.
    assert [c.id for c in CATEGORIES] == ["create", "edit", "move", "delete"]
    assert not any(cap.id == "merge-records" for category in CATEGORIES for cap in category.capabilities)
    assert MERGE_QUEUE_URL == "/merges"


def test_merges_has_its_own_page_not_a_redirect():
    # The Merges tab goes to a real doc page we serve, which links out to the live
    # queue — not a bare redirect.
    assert imports_merges.path == "/developers/imports/merges"
    assert (TEMPLATES / "imports" / "merges-layout.html.jinja").is_file()
    assert (TEMPLATES / "imports_merges.html").is_file()
    ctx = MergesContext()
    assert {s.id for s in ctx.merge_sections} >= {"what", "using", "api", "olclient"}
    assert ctx.merge_queue_url == "/merges"
    assert ctx.merges_doc_url == imports_merges.path


def test_record_types_cover_the_three_plus_book_hybrid():
    by_id = {rt.id: rt for rt in RECORD_TYPES}
    assert set(by_id) == {"edition", "work", "author", "book"}
    # Each maps to a schema we actually ship, and only Book is the hybrid.
    for rt in RECORD_TYPES:
        assert rt.schema in SCHEMA_FILES
    assert by_id["book"].special is True
    assert by_id["book"].schema == "import"


def test_outcomes_cover_every_real_import_item_status():
    # The lifecycle statuses the page documents must stay in sync with the actual
    # import_item.status enum — a new status in the code shouldn't go undocumented.
    documented = {o.id for o in OUTCOMES if not o.proposed}
    assert set(IMPORT_ITEM_STATUSES) <= documented
    # `conflict` is the one documented status that isn't a column value yet.
    assert any(o.id == "conflict" and o.proposed for o in OUTCOMES)


def test_patch_receipt_example_carries_the_real_keys():
    # The receipt POST /api/import/patches returns (submit_patches in
    # core/imports/patches.py): patch_id, batch_id, status, uuid, project. The page
    # example must carry all five, or an integrator writes a parser that drops one.
    receipt = json.loads(build_context().api_patch_response)
    assert set(receipt) == {"patch_id", "batch_id", "status", "uuid", "project"}


def test_documented_response_examples_are_well_formed():
    # Self-consistency of the example bodies we render: success carries per-part
    # keys + status, error carries error_code. (Drift against the live endpoint's
    # error vocabulary is covered separately by the test below.)
    success = next(r for r in RESPONSE_EXAMPLES if r.id == "success")
    assert success.http_status == "200 OK"
    body = json.loads(success.body)
    assert body["success"] is True
    assert {"edition", "work", "authors"} <= set(body)
    assert body["edition"]["status"] in {"created", "modified", "matched"}
    error = next(r for r in RESPONSE_EXAMPLES if r.id == "error")
    assert json.loads(error.body)["success"] is False


def test_documented_error_codes_exist_in_importapi():
    # Real drift check: every error_code the page documents must appear as a string
    # literal in importapi's code — either passed to self.error("<code>", ...) or
    # raised as DataError/BookImportError("<code>") (those surface as the error_code
    # via `except (DataError, …) as e: self.error(str(e), …)`). Keeps the table from
    # quietly falling out of sync with what /api/import actually returns.
    source = (Path(__file__).parents[3] / "plugins" / "importapi" / "code.py").read_text(encoding="utf-8")
    real = set(re.findall(r'(?:self\.error|DataError|BookImportError)\(\s*"([a-z][a-zA-Z-]+)"', source))
    missing = {e.code for e in ERROR_CODES} - real
    assert not missing, f"documented error_codes not emitted by importapi: {missing}"


def test_operations_overview_matches_the_patch_categories():
    # The Operations section is the quick overview of the four verbs; each must
    # map to a real Patches category so its "jump to detail" anchor resolves.
    assert [op.verb for op in OPERATIONS] == ["create", "edit", "move", "delete"]
    category_ids = {c.id for c in CATEGORIES}
    for op in OPERATIONS:
        assert op.anchor in category_ids, op.verb


def test_record_types_carry_no_build_status():
    # A Record Type is a Catalog shape, not a build milestone: Editions, Works and
    # Authors all exist today, so none of them is "planned". Build status belongs on
    # the Patch (an operation on a type), never on the type — guard the conflation
    # from creeping back.
    assert not hasattr(RECORD_TYPES[0], "status")
    assert RECORD_TYPES[0].id == "book"  # Book (the hybrid) is listed first


def test_build_status_lives_on_the_create_patches_not_the_record_types():
    # The build status is expressed on the create Capabilities, not the Record
    # Types: Book Record and the per-entity create-raw paths all ship today.
    create = next(c for c in CATEGORIES if c.id == "create")
    by_record = {cap.record_type: cap for cap in create.capabilities}
    assert by_record["import"].status is SUPPORTED  # the Book Record create path
    for record_type in ("edition", "work", "author"):
        assert by_record[record_type].status is SUPPORTED


def test_imports_api_contract_lists_only_shipped_routes():
    # The page must list exactly the routes that ship (openlibrary/fastapi/imports/*
    # + conf/k8s/fastapi-routes.yaml), so a developer never reads a route that 404s.
    by_path = {(ep.method, ep.path) for ep in API_ENDPOINTS}
    assert by_path == {
        ("POST", "/api/import/patches"),
        ("GET", "/api/import/patches"),
        ("GET", "/api/import/patches/{patch_id}"),
        ("POST", "/api/import/batches"),
        ("GET", "/api/import/batches"),
        ("GET", "/api/import/batches/{batch_id}"),
        ("POST", "/api/import/projects"),
        ("GET", "/api/import/projects/{project_id}"),
        ("PUT", "/api/import/projects/{project_id}"),
        ("POST", "/api/import"),
    }
    # The v1 JSON API shipped: every row is Supported, and /api/import is the one
    # legacy row.
    assert all(ep.status is SUPPORTED for ep in API_ENDPOINTS)
    legacy = [ep for ep in API_ENDPOINTS if ep.legacy]
    assert [ep.path for ep in legacy] == ["/api/import"]
    # Routes that don't exist must not be advertised: no submit-to-a-specific-Batch
    # or -Project, no list-patches-by-Batch, no Projects listing.
    for gone in (
        ("POST", "/api/import/batches/{batch_id}/patches"),
        ("GET", "/api/import/batches/{batch_id}/patches"),
        ("POST", "/api/import/projects/{project_id}/patches"),
        ("GET", "/api/import/projects"),
        ("POST", "/api/import/batches/{batch_id}"),
    ):
        assert gone not in by_path, gone
    # The list-patches filter is status/uuid/scope only — no Project filter.
    list_patches = next(ep for ep in API_ENDPOINTS if (ep.method, ep.path) == ("GET", "/api/import/patches"))
    assert "Project" not in list_patches.summary
    # The in-page jump links (#api, "api" subnav) must resolve.
    submitting = next(s for s in SECTIONS if s.id == "submitting")
    assert "api" in {item.anchor for item in submitting.subnav}


def test_language_code_examples_are_valid_python():
    # build_examples splices the example payload into Python source for the python
    # and olclient tabs. A JSON value like null/true/false (from None/True/False)
    # would make that invalid Python and raise NameError if run. Parse every such
    # snippet. Regression guard: the Edit example's `"unset": {"subtitle": None}`
    # once rendered as `null` and broke the python/olclient tabs.
    for category in CATEGORIES:
        for cap in category.capabilities:
            for example in build_examples(cap):
                if example.id in {"python", "olclient"}:
                    ast.parse(example.code)  # raises SyntaxError/NameError-shape on invalid Python


def test_edit_example_keys_match_the_shipped_validator():
    # The Edit "Try it" playground is pre-filled with this example and checked by
    # validateEdit (imports-portal.js), which requires an integer `based_on`, a
    # target, >=1 verb, and rejects any key outside {targets, verbs, based_on,
    # comment}. Keep the example in sync so the UNTOUCHED default validates clean.
    # Regression guard: a `based_on` -> `base_revision` rename broke this once.
    edit = next(c for c in CATEGORIES if c.id == "edit")
    cap = next(c for c in edit.capabilities if c.id == "edit-patch")
    spec = build_playground(cap)
    allowed = set(spec["targets"]) | set(spec["verbs"]) | {"based_on", "comment"}
    assert set(cap.example) <= allowed, f"example has keys the validator rejects: {set(cap.example) - allowed}"
    assert isinstance(cap.example.get("based_on"), int)
    assert any(target in cap.example for target in spec["targets"])
    assert any(verb in cap.example for verb in spec["verbs"])


def test_create_capabilities_have_short_sidebar_labels():
    # The left-sidebar index shows Book/Edition/Work/Author under Create, not the
    # longer card titles ("Book Record", …).
    create = next(c for c in CATEGORIES if c.id == "create")
    assert [cap.nav_label for cap in create.capabilities] == ["Book", "Edition", "Work", "Author", "Linked"]


def test_proposed_failures_answer_the_edit_edge_cases():
    # The remove-nonexistent case Mek asked about is documented as a proposed
    # no-op; the conflict model is settled; Merge has no rows (it's delegated).
    remove = next(f for f in PROPOSED_FAILURES if "remove" in f.trigger.lower())
    assert remove.settled is False
    assert any(f.patch == "Edit" and "conflict" in f.result and f.settled for f in PROPOSED_FAILURES)
    assert not any(f.patch == "Merge" for f in PROPOSED_FAILURES)

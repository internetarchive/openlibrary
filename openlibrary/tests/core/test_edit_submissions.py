import pytest

from openlibrary.core.edit_submissions import (
    EditOutcome,
    OcaidLinkOutcome,
    _parse_version,
    apply_edit_submission,
    apply_patch,
    extract_patch,
    is_edit_submission,
    is_ocaid_sibling,
    link_repair_changes,
    parse_link_repair_record,
    resolve_ocaid_link,
    validate_edit_submission,
    validate_link_repair_record,
)


def _bucket_a_record(key="/books/OL43458706M", ocaid="goodytwoshoes0000yang", revision=3):
    """A clean add-only (#14775 bucket A) link-repair record."""
    return {
        "key": key,
        "base_version": {"revision": revision, "as_of": "2026-10-31"},
        "patch_type": "link-repair",
        "target_bucket": "A",
        "fields": {
            "source_records": {"op": "append", "value": f"ia:{ocaid}"},
            "ocaid": {"op": "set_if_absent", "value": ocaid},
        },
        "existing_ocaid": None,
        "labels": {"source": "reconcile", "batch": "inlibrary-link-repair-2026-11-29"},
    }


def _sibling_record(key="/books/OL43458706M", ocaid="goodytwoshoes0002yang", existing="goodytwoshoes0000yang"):
    """A sibling-scan (#14775 C-conflict) record: appends only, omits `ocaid`."""
    return {
        "key": key,
        "base_version": {"revision": 3, "as_of": "2026-10-31"},
        "patch_type": "link-repair",
        "target_bucket": "C-conflict",
        "fields": {"source_records": {"op": "append", "value": f"ia:{ocaid}"}},
        "existing_ocaid": existing,
        "labels": {"source": "reconcile"},
    }


class TestIsEditSubmission:
    def test_record_with_key_is_an_edit(self):
        assert is_edit_submission({"key": "/books/OL1M", "v": "1", "title": "x"}) is True

    def test_record_without_key_is_an_import(self):
        # Today's new-record import shape -- no `key`.
        assert is_edit_submission({"title": "x", "source_records": ["amazon:1"]}) is False

    def test_empty_key_is_not_an_edit(self):
        assert is_edit_submission({"key": "", "title": "x"}) is False

    def test_non_dict_is_not_an_edit(self):
        assert is_edit_submission(["key"]) is False
        assert is_edit_submission(None) is False


class TestValidateEditSubmission:
    def test_valid_submission_has_no_errors(self):
        assert validate_edit_submission({"key": "/books/OL1M", "v": "3", "title": "x"}) == []

    def test_integer_v_is_accepted(self):
        assert validate_edit_submission({"key": "/books/OL1M", "v": 3, "title": "x"}) == []

    def test_missing_key_is_an_error(self):
        errors = validate_edit_submission({"v": "3", "title": "x"})
        assert any("key" in e for e in errors)

    def test_key_without_leading_slash_is_an_error(self):
        errors = validate_edit_submission({"key": "books/OL1M", "v": "3", "title": "x"})
        assert any("key" in e for e in errors)

    def test_missing_base_version_is_an_error(self):
        errors = validate_edit_submission({"key": "/books/OL1M", "title": "x"})
        assert any("`v`" in e or "version" in e for e in errors)

    def test_non_integer_version_is_an_error(self):
        errors = validate_edit_submission({"key": "/books/OL1M", "v": "latest", "title": "x"})
        assert any("version" in e for e in errors)

    def test_empty_patch_is_an_error(self):
        # Only control fields, nothing to change.
        errors = validate_edit_submission({"key": "/books/OL1M", "v": "3"})
        assert any("change at least one field" in e for e in errors)

    @pytest.mark.parametrize("key", ["/books/OL1M", "/works/OL1W", "/authors/OL1A"])
    def test_editable_key_prefixes_are_accepted(self, key):
        assert validate_edit_submission({"key": key, "v": "1", "title": "x"}) == []

    @pytest.mark.parametrize("key", ["/people/foo", "/type/edition", "/templates/x", "/languages/eng"])
    def test_non_catalog_key_is_rejected(self, key):
        errors = validate_edit_submission({"key": key, "v": "1", "title": "x"})
        assert any("book, work, or author" in e for e in errors)

    def test_boolean_version_is_rejected(self):
        # bool is an int subclass; True must not coerce to version 1.
        errors = validate_edit_submission({"key": "/books/OL1M", "v": True, "title": "x"})
        assert any("version" in e for e in errors)


class TestParseVersion:
    @pytest.mark.parametrize(
        ("v", "expected"),
        [
            pytest.param(3, 3, id="int-3"),
            pytest.param("3", 3, id="str-3"),
            pytest.param(0, 0, id="int-0"),
            pytest.param("0", 0, id="str-0"),
        ],
    )
    def test_accepts_ints_and_digit_strings(self, v, expected):
        assert _parse_version(v) == expected

    @pytest.mark.parametrize(
        "v",
        [
            pytest.param(True, id="bool-true"),
            pytest.param(False, id="bool-false"),
            pytest.param(3.0, id="float"),
            pytest.param("3.0", id="float-str"),
            pytest.param("latest", id="word"),
            pytest.param(None, id="none"),
            pytest.param(-1, id="neg-int"),
            pytest.param("-1", id="neg-str"),
            pytest.param("", id="empty"),
            pytest.param("  3", id="padded"),
        ],
    )
    def test_rejects_non_integers(self, v):
        assert _parse_version(v) is None


class TestExtractPatch:
    def test_strips_control_and_structural_fields(self):
        record = {
            "key": "/books/OL1M",
            "v": "3",
            "type": {"key": "/type/edition"},
            "revision": 3,
            "created": {"value": "..."},
            "title": "New title",
            "subjects": ["a"],
        }
        assert extract_patch(record) == {"title": "New title", "subjects": ["a"]}


class TestApplyPatch:
    def test_scalar_field_is_replaced(self):
        doc = {"key": "/books/OL1M", "title": "Old", "revision": 1}
        assert apply_patch(doc, {"title": "New"})["title"] == "New"

    def test_patch_does_not_mutate_input_doc(self):
        doc = {"key": "/books/OL1M", "title": "Old"}
        apply_patch(doc, {"title": "New"})
        assert doc["title"] == "Old"

    def test_reserved_fields_in_patch_are_ignored(self):
        doc = {"key": "/books/OL1M", "revision": 5, "title": "Old"}
        merged = apply_patch(doc, {"revision": 99, "key": "/books/EVIL", "title": "New"})
        assert merged["revision"] == 5
        assert merged["key"] == "/books/OL1M"
        assert merged["title"] == "New"

    def test_list_field_is_union_added_not_replaced(self):
        doc = {"key": "/books/OL1M", "subjects": ["Fiction", "History"]}
        merged = apply_patch(doc, {"subjects": ["History", "Science"]})
        # Existing members kept; new member appended; no duplicate.
        assert merged["subjects"] == ["Fiction", "History", "Science"]

    def test_list_of_references_union_add(self):
        doc = {"key": "/works/OL1W", "authors": [{"key": "/authors/OL1A"}]}
        merged = apply_patch(doc, {"authors": [{"key": "/authors/OL1A"}, {"key": "/authors/OL2A"}]})
        assert merged["authors"] == [{"key": "/authors/OL1A"}, {"key": "/authors/OL2A"}]

    def test_new_field_is_added(self):
        doc = {"key": "/books/OL1M", "title": "T"}
        assert apply_patch(doc, {"subtitle": "S"})["subtitle"] == "S"

    def test_reference_is_not_duplicated_when_surrounding_fields_differ(self):
        # Live author carries extra fields; patch supplies the bare reference.
        # They denote the same author (same key) and must not duplicate.
        doc = {"key": "/works/OL1W", "authors": [{"type": "/type/author_role", "author": {"key": "/authors/OL1A"}, "key": "/authors/OL1A"}]}
        merged = apply_patch(doc, {"authors": [{"key": "/authors/OL1A"}]})
        assert len(merged["authors"]) == 1


class TestIsOcaidSibling:
    def test_shared_10char_prefix_is_sibling(self):
        # Copy-number variants: same first 10 chars, differ after.
        assert is_ocaid_sibling("goodytwoshoes0000yang", "goodytwoshoes0002yang") is True

    def test_equal_stem_is_sibling(self):
        # Rescan suffixes stripped by the stem rule.
        assert is_ocaid_sibling("mybook_x3x8", "mybook_h0u6") is True

    def test_identical_is_sibling(self):
        assert is_ocaid_sibling("samebook0000auth", "samebook0000auth") is True

    def test_unrelated_is_not_sibling(self):
        # Different first 10 chars and different stems.
        assert is_ocaid_sibling("warandpeace0000tols", "mobydick0000melv") is False


class TestResolveOcaidLink:
    def test_empty_existing_sets_the_field(self):
        result = resolve_ocaid_link("", "newscan0000auth")
        assert result.outcome == OcaidLinkOutcome.SET
        assert result.changes == {"ocaid": "newscan0000auth"}

    def test_none_existing_sets_the_field(self):
        result = resolve_ocaid_link(None, "newscan0000auth")
        assert result.outcome == OcaidLinkOutcome.SET

    def test_identical_is_already_linked_no_op(self):
        result = resolve_ocaid_link("samescan0000auth", "samescan0000auth")
        assert result.outcome == OcaidLinkOutcome.ALREADY_LINKED
        assert result.changes == {}

    def test_sibling_appends_source_record_and_keeps_ocaid(self):
        # Existing sibling scan is kept; the submitted scan is recorded, not clobbered.
        result = resolve_ocaid_link("goodytwoshoes0000yang", "goodytwoshoes0002yang")
        assert result.outcome == OcaidLinkOutcome.SIBLING
        assert result.changes == {"source_records": ["ia:goodytwoshoes0002yang"]}
        assert "ocaid" not in result.changes  # live ocaid is left untouched

    def test_divergent_routes_to_review_with_no_changes(self):
        result = resolve_ocaid_link("warandpeace0000tols", "mobydick0000melv")
        assert result.outcome == OcaidLinkOutcome.DIVERGENT
        assert result.changes == {}

    def test_sibling_changes_are_union_added_not_destructive(self):
        # The SIBLING patch, fed through apply_patch, never drops an existing link.
        doc = {"key": "/books/OL1M", "ocaid": "goodytwoshoes0000yang", "source_records": ["marc:x"]}
        result = resolve_ocaid_link(doc["ocaid"], "goodytwoshoes0002yang")
        merged = apply_patch(doc, result.changes)
        assert merged["ocaid"] == "goodytwoshoes0000yang"  # unchanged
        assert merged["source_records"] == ["marc:x", "ia:goodytwoshoes0002yang"]


class TestLinkRepairRecordSchema:
    def test_bucket_a_record_is_valid(self):
        assert validate_link_repair_record(_bucket_a_record()) == []

    def test_sibling_record_is_valid(self):
        assert validate_link_repair_record(_sibling_record()) == []

    def test_wrong_patch_type_is_rejected(self):
        rec = _bucket_a_record()
        rec["patch_type"] = "import"
        assert any("patch_type" in e for e in validate_link_repair_record(rec))

    def test_non_catalog_key_is_rejected(self):
        rec = _bucket_a_record(key="/people/evil")
        assert any("book/work/author" in e for e in validate_link_repair_record(rec))

    def test_missing_source_record_is_rejected(self):
        rec = _bucket_a_record()
        del rec["fields"]["source_records"]
        assert any("source_record" in e for e in validate_link_repair_record(rec))

    def test_source_record_must_be_ia_prefixed(self):
        rec = _bucket_a_record()
        rec["fields"]["source_records"]["value"] = "marc:whatever"
        assert any("ia:" in e for e in validate_link_repair_record(rec))

    def test_ocaid_op_must_be_set_if_absent(self):
        rec = _bucket_a_record()
        rec["fields"]["ocaid"]["op"] = "set"  # not an allowed op
        assert any("set_if_absent" in e for e in validate_link_repair_record(rec))

    def test_ocaid_value_must_match_appended_source_record(self):
        rec = _bucket_a_record()
        rec["fields"]["ocaid"]["value"] = "someotherscan0000x"
        assert any("must match" in e for e in validate_link_repair_record(rec))

    def test_declared_bucket_must_agree_with_guard(self):
        # Declared bucket A (empty→SET), but a non-null existing_ocaid that is a
        # sibling → guard says SIBLING. Set-gen and apply have drifted.
        rec = _bucket_a_record()
        rec["existing_ocaid"] = "goodytwoshoes0002yang"
        assert any("drifted" in e for e in validate_link_repair_record(rec))

    def test_parse_extracts_canonical_ocaid_from_source_record(self):
        parsed = parse_link_repair_record(_sibling_record())
        assert parsed.key == "/books/OL43458706M"
        assert parsed.submitted_ocaid == "goodytwoshoes0002yang"  # `ia:` stripped
        assert parsed.base_revision == 3
        assert parsed.as_of == "2026-10-31"
        assert parsed.target_bucket == "C-conflict"

    def test_link_repair_changes_uses_live_ocaid_not_record(self):
        # Record's stale existing_ocaid says empty; live doc already has a sibling.
        # The guard runs on the LIVE value → SIBLING (append only), not SET.
        parsed = parse_link_repair_record(_bucket_a_record(ocaid="goodytwoshoes0002yang"))
        result = link_repair_changes(parsed, live_existing_ocaid="goodytwoshoes0000yang")
        assert result.outcome == OcaidLinkOutcome.SIBLING
        assert result.changes == {"source_records": ["ia:goodytwoshoes0002yang"]}

    def test_link_repair_changes_sets_when_live_is_empty(self):
        parsed = parse_link_repair_record(_bucket_a_record(ocaid="freshscan0000auth"))
        result = link_repair_changes(parsed, live_existing_ocaid=None)
        assert result.outcome == OcaidLinkOutcome.SET
        assert result.changes == {"ocaid": "freshscan0000auth"}


@pytest.mark.usefixtures("mock_site")
class TestApplyEditSubmission:
    def _save(self, mock_site, key, **fields):
        mock_site.save({"key": key, "type": {"key": "/type/edition"}, **fields})

    def test_applies_patch_when_version_matches(self, mock_site):
        self._save(mock_site, "/books/OL1M", title="Old title")  # revision 1
        result = apply_edit_submission({"key": "/books/OL1M", "v": "1", "title": "New title"})
        assert result.outcome == EditOutcome.APPLIED
        doc = mock_site.get("/books/OL1M")
        assert doc.title == "New title"
        assert doc.revision == 2  # a new version was written

    def test_attributing_comment_is_recorded(self, mock_site):
        self._save(mock_site, "/books/OL1M", title="Old")
        apply_edit_submission(
            {"key": "/books/OL1M", "v": "1", "title": "New"},
            comment="BookWorm edit via Openshelf (patron p42)",
        )
        assert mock_site.changesets[-1]["comment"] == "BookWorm edit via Openshelf (patron p42)"

    def test_conflict_when_live_version_has_drifted(self, mock_site):
        self._save(mock_site, "/books/OL1M", title="v1")  # revision 1
        mock_site.save({"key": "/books/OL1M", "type": {"key": "/type/edition"}, "title": "v2"})  # revision 2
        result = apply_edit_submission({"key": "/books/OL1M", "v": "1", "title": "patch"})
        assert result.outcome == EditOutcome.CONFLICT
        # Live doc is untouched.
        assert mock_site.get("/books/OL1M").title == "v2"

    def test_missing_target_is_reported(self, mock_site):
        result = apply_edit_submission({"key": "/books/OL404M", "v": "1", "title": "x"})
        assert result.outcome == EditOutcome.MISSING

    def test_redirect_target_is_not_editable(self, mock_site):
        # A redirect can share a /books/ key; patching it would corrupt it.
        mock_site.save({"key": "/books/OL1M", "type": {"key": "/type/redirect"}, "location": "/books/OL2M"})
        result = apply_edit_submission({"key": "/books/OL1M", "v": "1", "title": "x"})
        assert result.outcome == EditOutcome.INVALID
        assert mock_site.get("/books/OL1M").type.key == "/type/redirect"  # untouched
        assert mock_site.get("/books/OL1M").revision == 1

    def test_deleted_target_is_not_editable(self, mock_site):
        mock_site.save({"key": "/books/OL1M", "type": {"key": "/type/delete"}})
        result = apply_edit_submission({"key": "/books/OL1M", "v": "1", "title": "x"})
        assert result.outcome == EditOutcome.INVALID

    def test_invalid_submission_is_reported_and_not_saved(self, mock_site):
        self._save(mock_site, "/books/OL1M", title="Old")
        result = apply_edit_submission({"key": "/books/OL1M", "title": "no version"})
        assert result.outcome == EditOutcome.INVALID
        assert mock_site.get("/books/OL1M").revision == 1  # unchanged

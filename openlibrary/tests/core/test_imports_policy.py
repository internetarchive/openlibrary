"""Unit tests for the declarative imports patch policy and the new-kind validators.

Covers the one policy spot (``openlibrary.core.imports.policy``) and the submit-time
validators for the ``delete`` and ``create-raw`` kinds. Apply paths that touch the
live catalog are exercised in the queue/integration tests.
"""

from dataclasses import dataclass

from openlibrary.core.imports import deletions, policy, raw_creates, relational_creates


@dataclass
class Caps:
    is_alpha: bool = False
    is_import_exempt: bool = False


class TestDetectPatchKind:
    def test_explicit_op_wins(self):
        assert policy.detect_patch_kind({"op": "delete", "keys": ["/works/OL1W"]}) == "delete"
        assert policy.detect_patch_kind({"op": "create-raw", "entity": "work", "record": {}}) == "create-raw"
        assert policy.detect_patch_kind({"op": "create-relational", "work": {"title": "T"}}) == "create-relational"
        assert policy.detect_patch_kind({"op": "move"}) == "move"

    def test_edit_keys_infer_edit(self):
        assert policy.detect_patch_kind({"work": "/works/OL1W", "set": {"title": "x"}}) == "edit"

    def test_plain_record_is_create(self):
        assert policy.detect_patch_kind({"title": "A book"}) == "create"

    def test_delete_and_create_raw_need_an_explicit_op(self):
        # Without op, a keys/entity body is not auto-classified as delete/create-raw.
        assert policy.detect_patch_kind({"keys": ["/works/OL1W"]}) == "create"


class TestAccessGate:
    def test_create_is_public(self):
        assert policy.may_submit("create", Caps(is_alpha=False)) is True

    def test_alpha_kinds_require_alpha(self):
        for kind in ("edit", "delete", "create-raw", "create-relational"):
            assert policy.may_submit(kind, Caps(is_alpha=False)) is False
            assert policy.may_submit(kind, Caps(is_alpha=True)) is True

    def test_unknown_kind_is_refused(self):
        assert policy.may_submit("bogus", Caps(is_alpha=True)) is False


class TestSubmitStatus:
    def test_create_is_reviewed_unless_exempt(self):
        assert policy.submit_status("create", Caps(is_import_exempt=False)) == "needs_review"
        assert policy.submit_status("create", Caps(is_import_exempt=True)) == "pending"

    def test_edit_and_create_raw_always_reviewed_even_for_exempt(self):
        for kind in ("edit", "create-raw", "create-relational"):
            assert policy.submit_status(kind, Caps(is_alpha=True, is_import_exempt=True)) == "needs_review"

    def test_delete_is_never_exempt(self):
        # The locked rule: delete is ALWAYS needs_review, for anyone, irrespective of exemption.
        assert policy.submit_status("delete", Caps(is_alpha=True, is_import_exempt=True)) == "needs_review"


class TestValidateDelete:
    def test_valid_keys(self):
        assert deletions.validate_delete({"op": "delete", "keys": ["/works/OL1W", "/books/OL1M", "/authors/OL1A"]}) == []

    def test_empty_keys_is_rejected(self):
        assert deletions.validate_delete({"op": "delete", "keys": []})
        assert deletions.validate_delete({"op": "delete"})

    def test_bad_key_prefix_is_rejected(self):
        errors = deletions.validate_delete({"op": "delete", "keys": ["/tags/OL1T"]})
        assert errors
        assert "must be a /works/" in errors[0]


class TestValidateCreateRaw:
    def test_valid_author(self):
        assert raw_creates.validate_create_raw({"op": "create-raw", "entity": "author", "record": {"name": "Kenneth Grahame"}}) == []

    def test_unknown_entity_is_rejected(self):
        assert raw_creates.validate_create_raw({"op": "create-raw", "entity": "subject", "record": {}})

    def test_missing_required_field_is_rejected(self):
        errors = raw_creates.validate_create_raw({"op": "create-raw", "entity": "edition", "record": {"title": "T"}})
        assert any("works" in e for e in errors)

    def test_unknown_record_field_is_rejected(self):
        errors = raw_creates.validate_create_raw({"op": "create-raw", "entity": "author", "record": {"name": "X", "revision": 3}})
        assert errors


class TestValidateCreateRelational:
    def _patch(self, **overrides):
        patch = {"op": "create-relational", "work": {"title": "A Work"}, "authors": [{"name": "Jane Doe"}]}
        patch.update(overrides)
        return patch

    def test_valid_work_with_author(self):
        assert relational_creates.validate_create_relational(self._patch()) == []

    def test_valid_work_with_edition_only(self):
        patch = {"op": "create-relational", "work": {"title": "A Work"}, "editions": [{"title": "A Work"}]}
        assert relational_creates.validate_create_relational(patch) == []

    def test_bare_work_is_rejected_and_points_to_create_raw(self):
        errors = relational_creates.validate_create_relational({"op": "create-relational", "work": {"title": "A Work"}})
        assert errors
        assert "create-raw" in errors[0]

    def test_missing_work_is_rejected(self):
        assert relational_creates.validate_create_relational({"op": "create-relational", "authors": [{"name": "X"}]})

    def test_author_on_work_is_rejected(self):
        # Authorship comes from the top-level authors list, never inline on the work.
        assert relational_creates.validate_create_relational(self._patch(work={"title": "A Work", "authors": []}))

    def test_edition_carrying_works_is_rejected(self):
        # Editions link to the new work automatically; a `works` field is not allowed.
        patch = self._patch(editions=[{"title": "A Work", "works": [{"key": "/works/OL1W"}]}])
        assert relational_creates.validate_create_relational(patch)

    def test_edition_carrying_authors_is_rejected(self):
        # Authorship is on the work, not the edition (OL's data model).
        patch = self._patch(editions=[{"title": "A Work", "authors": [{"name": "X"}]}])
        assert relational_creates.validate_create_relational(patch)

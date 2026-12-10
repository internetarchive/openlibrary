"""Unit tests for the declarative imports patch policy and the new-kind validators.

Covers the one policy spot (``openlibrary.core.imports.policy``) and the submit-time
validators for the ``delete`` and ``create-raw`` kinds. Apply paths that touch the
live catalog are exercised in the queue/integration tests.
"""

from dataclasses import dataclass

from openlibrary.core.imports import deletions, policy, raw_creates


@dataclass
class Caps:
    is_alpha: bool = False
    is_import_exempt: bool = False


class TestDetectPatchKind:
    def test_explicit_op_wins(self):
        assert policy.detect_patch_kind({"op": "delete", "keys": ["/works/OL1W"]}) == "delete"
        assert policy.detect_patch_kind({"op": "create-raw", "entity": "work", "record": {}}) == "create-raw"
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
        for kind in ("edit", "delete", "create-raw"):
            assert policy.may_submit(kind, Caps(is_alpha=False)) is False
            assert policy.may_submit(kind, Caps(is_alpha=True)) is True

    def test_unknown_kind_is_refused(self):
        assert policy.may_submit("bogus", Caps(is_alpha=True)) is False


class TestSubmitStatus:
    def test_create_is_reviewed_unless_exempt(self):
        assert policy.submit_status("create", Caps(is_import_exempt=False)) == "needs_review"
        assert policy.submit_status("create", Caps(is_import_exempt=True)) == "pending"

    def test_edit_and_create_raw_always_reviewed_even_for_exempt(self):
        for kind in ("edit", "create-raw"):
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

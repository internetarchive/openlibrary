"""Unit tests for the declarative imports patch policy and its decision points.

Covers the one policy spot (``openlibrary.core.imports.policy``): kind detection,
the access gate, the submit-review rule, and the apply-method dispatch lookup, plus
the submit-time ``delete`` validator. Typed-create schema validation and the engine's
match-or-create logic live in ``test_typed_creates``; apply paths that touch the live
catalog are exercised in the queue and integration tests.
"""

from dataclasses import dataclass

from openlibrary.core.imports import deletions, policy
from openlibrary.core.imports.queue import ImportItem


@dataclass
class Caps:
    is_alpha: bool = False
    is_import_exempt: bool = False


class TestDetectPatchKind:
    def test_typed_root_is_create_typed(self):
        for type_key in ("/type/work", "/type/edition", "/type/author"):
            record = {"type": {"key": type_key}, "title": "T", "name": "N"}
            assert policy.detect_patch_kind(record) == "create-typed"

    def test_typed_root_with_explicit_op_create_is_still_typed(self):
        record = {"op": "create", "type": {"key": "/type/author"}, "name": "N"}
        assert policy.detect_patch_kind(record) == "create-typed"

    def test_untyped_book_record_is_create(self):
        assert policy.detect_patch_kind({"title": "A book"}) == "create"
        assert policy.detect_patch_kind({"op": "create", "title": "A book"}) == "create"

    def test_edit_keys_infer_edit(self):
        assert policy.detect_patch_kind({"key": "/works/OL1W", "set": {"title": "x"}}) == "edit"
        assert policy.detect_patch_kind({"key": "/works/OL1W", "based_on": 3, "add": {"subjects": ["x"]}}) == "edit"

    def test_op_delete_and_move_are_explicit(self):
        assert policy.detect_patch_kind({"op": "delete", "keys": ["/works/OL1W"]}) == "delete"
        assert policy.detect_patch_kind({"op": "move"}) == "move"

    def test_delete_needs_an_explicit_op(self):
        # Without op, a bare keys body is not auto-classified as a delete.
        assert policy.detect_patch_kind({"keys": ["/works/OL1W"]}) == "create"

    def test_unknown_op_is_rejected(self):
        assert policy.detect_patch_kind({"op": "frobnicate"}) is None
        # The internal kind name is not a submittable op — only `op:create` is canonical.
        assert policy.detect_patch_kind({"op": "create-typed", "type": {"key": "/type/work"}}) is None


class TestAccessGate:
    def test_create_is_public(self):
        assert policy.may_submit("create", Caps(is_alpha=False)) is True

    def test_alpha_kinds_require_alpha(self):
        for kind in ("create-typed", "edit", "delete"):
            assert policy.may_submit(kind, Caps(is_alpha=False)) is False
            assert policy.may_submit(kind, Caps(is_alpha=True)) is True

    def test_unknown_kind_is_refused(self):
        assert policy.may_submit("bogus", Caps(is_alpha=True)) is False


class TestSubmitStatus:
    def test_create_is_reviewed_unless_exempt(self):
        assert policy.submit_status("create", Caps(is_import_exempt=False)) == "needs_review"
        assert policy.submit_status("create", Caps(is_import_exempt=True)) == "pending"

    def test_alpha_kinds_always_reviewed_even_for_exempt(self):
        for kind in ("create-typed", "edit"):
            assert policy.submit_status(kind, Caps(is_alpha=True, is_import_exempt=True)) == "needs_review"

    def test_delete_is_never_exempt(self):
        # The locked rule: delete is ALWAYS needs_review, for anyone, irrespective of exemption.
        assert policy.submit_status("delete", Caps(is_alpha=True, is_import_exempt=True)) == "needs_review"


class TestApplyDispatchLookup:
    def test_each_kind_names_its_apply_method(self):
        assert policy.policy_for("create").apply == "apply_create"
        assert policy.policy_for("create-typed").apply == "apply_create_typed"
        assert policy.policy_for("edit").apply == "apply_edit"
        assert policy.policy_for("delete").apply == "apply_delete"

    def test_apply_methods_exist_on_the_import_item(self):
        for kind in ("create", "create-typed", "edit", "delete"):
            assert callable(getattr(ImportItem, policy.policy_for(kind).apply))

    def test_move_is_reserved_and_unimplemented(self):
        assert policy.policy_for("move").implemented is False

    def test_unknown_kind_has_no_policy(self):
        assert policy.policy_for("bogus") is None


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

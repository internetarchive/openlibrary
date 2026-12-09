import pytest

from openlibrary.core.imports.edit_submissions import (
    EditOutcome,
    _introduced_field_errors,
    apply_edit_submission,
    apply_patch,
    edit_target,
    edit_target_key,
    is_edit_submission,
    validate_edit_submission,
)


class TestEditTargetAndDetection:
    def test_work_target(self):
        assert edit_target({"work": "/works/OL1W", "set": {"title": "x"}}) == ("work", "/type/work")

    def test_edition_target(self):
        assert edit_target({"edition": "/books/OL1M", "add": {"subjects": ["x"]}}) == ("edition", "/type/edition")

    def test_author_target(self):
        assert edit_target({"author": "/authors/OL1A", "set": {"name": "x"}}) == ("author", "/type/author")

    def test_two_targets_is_not_an_edit(self):
        assert edit_target({"work": "/works/OL1W", "edition": "/books/OL1M", "set": {"title": "x"}}) == (None, None)

    def test_import_record_is_not_an_edit(self):
        # Today's new-record import shape -- no work/edition/author target.
        assert is_edit_submission({"title": "x", "authors": [{"name": "A"}], "source_records": ["amazon:1"]}) is False

    def test_target_without_a_verb_is_not_an_edit(self):
        assert is_edit_submission({"work": "/works/OL1W", "based_on": 1}) is False

    def test_target_with_a_verb_is_an_edit(self):
        assert is_edit_submission({"work": "/works/OL1W", "based_on": 1, "set": {"title": "x"}}) is True

    def test_edit_target_key(self):
        assert edit_target_key({"edition": "/books/OL1M", "set": {"title": "x"}}) == "/books/OL1M"
        assert edit_target_key({"title": "x"}) is None


class TestValidateEditSubmission:
    def test_valid_set(self):
        assert validate_edit_submission({"work": "/works/OL1W", "based_on": 2, "set": {"title": "x"}}) == []

    def test_valid_add_remove_list_without_based_on(self):
        # List membership ops are version-independent, so based_on is optional.
        rec = {"work": "/works/OL1W", "add": {"subjects": ["a"]}, "remove": {"subjects": ["b"]}}
        assert validate_edit_submission(rec) == []

    def test_set_requires_based_on(self):
        errors = validate_edit_submission({"work": "/works/OL1W", "set": {"title": "x"}})
        assert any("based_on" in e for e in errors)

    def test_unset_requires_based_on(self):
        errors = validate_edit_submission({"work": "/works/OL1W", "unset": {"subtitle": None}})
        assert any("based_on" in e for e in errors)

    def test_no_verb_is_an_error(self):
        errors = validate_edit_submission({"work": "/works/OL1W", "based_on": 1})
        assert any("verb" in e for e in errors)

    def test_field_not_in_allowlist_is_rejected(self):
        errors = validate_edit_submission({"work": "/works/OL1W", "based_on": 1, "set": {"revision": 99}})
        assert any("editable field" in e for e in errors)

    def test_set_on_a_list_field_is_rejected(self):
        errors = validate_edit_submission({"work": "/works/OL1W", "based_on": 1, "set": {"subjects": ["a"]}})
        assert any("scalar-only" in e for e in errors)

    def test_remove_on_a_scalar_field_is_rejected(self):
        errors = validate_edit_submission({"work": "/works/OL1W", "based_on": 1, "remove": {"title": "x"}})
        assert any("list fields only" in e for e in errors)

    def test_value_shape_number_field(self):
        ok = validate_edit_submission({"edition": "/books/OL1M", "based_on": 1, "set": {"number_of_pages": 3}})
        bad = validate_edit_submission({"edition": "/books/OL1M", "based_on": 1, "set": {"number_of_pages": "three"}})
        assert ok == []
        assert any("number_of_pages" in e for e in bad)

    def test_value_shape_add_list_must_be_list(self):
        errors = validate_edit_submission({"work": "/works/OL1W", "based_on": 1, "add": {"subjects": "notalist"}})
        assert any("list of values" in e for e in errors)

    def test_value_shape_ocaid_pattern_rejected_at_submit(self):
        # ocaid schema pattern is ^[^ ]{,50}$ -> a >50-char value is invalid.
        errors = validate_edit_submission({"edition": "/books/OL1M", "based_on": 1, "add": {"ocaid": "x" * 60}})
        assert any("ocaid" in e for e in errors)

    def test_isbn_13_internal_ref_resolves(self):
        # isbn_13 items use an internal #/definitions ref; an empty list must validate.
        assert validate_edit_submission({"edition": "/books/OL1M", "based_on": 1, "add": {"isbn_13": []}}) == []

    def test_wrong_key_prefix_is_rejected(self):
        errors = validate_edit_submission({"work": "/books/OL1M", "based_on": 1, "set": {"title": "x"}})
        assert any("/works/" in e for e in errors)

    def test_based_on_must_be_integer(self):
        assert any("based_on" in e for e in validate_edit_submission({"work": "/works/OL1W", "based_on": "latest", "set": {"title": "x"}}))

    def test_boolean_based_on_is_rejected(self):
        assert any("based_on" in e for e in validate_edit_submission({"work": "/works/OL1W", "based_on": True, "set": {"title": "x"}}))

    # --- author validation (Mek's scope: update-Author must be covered) ---
    def test_author_valid_set_scalar(self):
        assert validate_edit_submission({"author": "/authors/OL1A", "based_on": 2, "set": {"name": "Jane Doe"}}) == []

    def test_author_valid_list_ops_without_based_on(self):
        rec = {"author": "/authors/OL1A", "add": {"alternate_names": ["J. Doe"]}, "remove": {"alternate_names": ["Old"]}}
        assert validate_edit_submission(rec) == []

    def test_author_non_editable_field_rejected(self):
        errors = validate_edit_submission({"author": "/authors/OL1A", "based_on": 1, "set": {"latest_revision": 9}})
        assert any("editable field" in e for e in errors)

    def test_author_set_on_list_field_rejected(self):
        errors = validate_edit_submission({"author": "/authors/OL1A", "based_on": 1, "set": {"alternate_names": ["x"]}})
        assert any("scalar-only" in e for e in errors)

    def test_author_remove_on_scalar_field_rejected(self):
        errors = validate_edit_submission({"author": "/authors/OL1A", "based_on": 1, "remove": {"name": "x"}})
        assert any("list fields only" in e for e in errors)

    def test_author_wrong_key_prefix_is_rejected(self):
        errors = validate_edit_submission({"author": "/works/OL1W", "based_on": 1, "set": {"name": "x"}})
        assert any("/authors/" in e for e in errors)

    # --- object-array guard (Guillermo #4: idempotent add must not duplicate
    # object entries). v1 ships scalar + scalar-list; object arrays are guarded
    # (fail loud) until identity-based dedup lands. ---
    def test_add_on_object_array_languages_is_rejected(self):
        errors = validate_edit_submission({"edition": "/books/OL1M", "add": {"languages": [{"key": "/languages/eng"}]}})
        assert any("languages" in e and "identity" in e for e in errors)

    def test_add_on_object_array_work_authors_is_rejected(self):
        rec = {"work": "/works/OL1W", "add": {"authors": [{"author": {"key": "/authors/OL1A"}, "type": {"key": "/type/author_role"}}]}}
        assert any("authors" in e and "identity" in e for e in validate_edit_submission(rec))

    def test_remove_on_object_array_links_is_rejected(self):
        rec = {"author": "/authors/OL1A", "remove": {"links": [{"url": "http://x", "title": "x"}]}}
        assert any("links" in e and "identity" in e for e in validate_edit_submission(rec))

    def test_add_on_isbn_scalar_ref_array_is_allowed(self):
        # isbn_13 items resolve to a string def -> scalar list -> stays editable.
        assert validate_edit_submission({"edition": "/books/OL1M", "add": {"isbn_13": ["9780000000001"]}}) == []

    def test_add_on_scalar_string_list_is_allowed(self):
        assert validate_edit_submission({"work": "/works/OL1W", "add": {"subjects": ["Fiction"]}}) == []

    def test_unset_on_object_array_is_allowed(self):
        # unset empties the whole field (-> []); no duplication risk, so allowed.
        assert validate_edit_submission({"edition": "/books/OL1M", "based_on": 1, "unset": {"languages": None}}) == []


class TestApplyPatchVerbs:
    """The pure apply seam: verb x field-kind x conflict, on plain dicts."""

    def _work(self, **fields):
        return {"key": "/works/OL1W", "type": {"key": "/type/work"}, "revision": 3, **fields}

    # --- add (scalar) ---
    def test_add_scalar_fills_when_empty(self):
        res = apply_patch("work", self._work(), {"work": "/works/OL1W", "based_on": 3, "add": {"title": "New"}})
        assert res.outcome == EditOutcome.APPLIED
        assert res.changed
        assert res.doc["title"] == "New"

    def test_add_scalar_already_target_is_noop(self):
        res = apply_patch("work", self._work(title="New"), {"work": "/works/OL1W", "based_on": 3, "add": {"title": "New"}})
        assert res.outcome == EditOutcome.APPLIED
        assert not res.changed

    def test_add_scalar_filled_differently_conflicts(self):
        # Mek's example: based_on had no title; by apply the field is filled -> fail.
        res = apply_patch("work", self._work(title="Theirs"), {"work": "/works/OL1W", "based_on": 1, "add": {"title": "Mine"}})
        assert res.outcome == EditOutcome.CONFLICT
        assert res.doc["title"] == "Theirs"  # untouched

    # --- set (scalar) ---
    def test_set_applies_when_live_equals_base(self):
        live = self._work(title="Old")
        base = self._work(title="Old")
        res = apply_patch("work", live, {"work": "/works/OL1W", "based_on": 3, "set": {"title": "New"}}, base=base)
        assert res.outcome == EditOutcome.APPLIED
        assert res.doc["title"] == "New"

    def test_set_conflicts_when_changed_since_base(self):
        live = self._work(title="Changed")
        base = self._work(title="Old")
        res = apply_patch("work", live, {"work": "/works/OL1W", "based_on": 2, "set": {"title": "New"}}, base=base)
        assert res.outcome == EditOutcome.CONFLICT
        assert res.doc["title"] == "Changed"

    def test_set_already_target_is_noop(self):
        live = self._work(title="New")
        res = apply_patch("work", live, {"work": "/works/OL1W", "based_on": 3, "set": {"title": "New"}}, base=self._work(title="Old"))
        assert res.outcome == EditOutcome.APPLIED
        assert not res.changed

    def test_set_without_base_conflicts(self):
        res = apply_patch("work", self._work(title="Old"), {"work": "/works/OL1W", "based_on": 2, "set": {"title": "New"}}, base=None)
        assert res.outcome == EditOutcome.CONFLICT

    # --- add / remove (list): idempotent, version-independent ---
    def test_add_list_preserves_concurrent_additions(self):
        # Live gained "Concurrent" since based_on; our add must not drop it.
        live = self._work(subjects=["A", "Concurrent"])
        res = apply_patch("work", live, {"work": "/works/OL1W", "based_on": 1, "add": {"subjects": ["B"]}})
        assert res.outcome == EditOutcome.APPLIED
        assert res.doc["subjects"] == ["A", "Concurrent", "B"]

    def test_add_list_value_already_present_is_noop(self):
        res = apply_patch("work", self._work(subjects=["A"]), {"work": "/works/OL1W", "based_on": 1, "add": {"subjects": ["A"]}})
        assert not res.changed

    def test_add_list_when_field_absent_creates_it(self):
        res = apply_patch("work", self._work(), {"work": "/works/OL1W", "based_on": 1, "add": {"subjects": ["A"]}})
        assert res.doc["subjects"] == ["A"]

    def test_remove_list_takes_value_out(self):
        res = apply_patch("work", self._work(subjects=["A", "B"]), {"work": "/works/OL1W", "based_on": 1, "remove": {"subjects": ["B"]}})
        assert res.doc["subjects"] == ["A"]

    def test_remove_absent_value_is_noop(self):
        res = apply_patch("work", self._work(subjects=["A"]), {"work": "/works/OL1W", "based_on": 1, "remove": {"subjects": ["Z"]}})
        assert not res.changed

    # --- unset ---
    def test_unset_list_empties_it(self):
        live = self._work(subjects=["A"])
        res = apply_patch("work", live, {"work": "/works/OL1W", "based_on": 3, "unset": {"subjects": None}}, base=self._work(subjects=["A"]))
        assert res.doc["subjects"] == []

    def test_unset_scalar_removes_field(self):
        live = self._work(subtitle="Sub")
        res = apply_patch("work", live, {"work": "/works/OL1W", "based_on": 3, "unset": {"subtitle": None}}, base=self._work(subtitle="Sub"))
        assert "subtitle" not in res.doc

    def test_unset_already_empty_is_noop(self):
        res = apply_patch("work", self._work(), {"work": "/works/OL1W", "based_on": 3, "unset": {"subtitle": None}}, base=self._work())
        assert not res.changed

    def test_unset_conflicts_when_changed_since_base(self):
        live = self._work(subtitle="Changed")
        res = apply_patch("work", live, {"work": "/works/OL1W", "based_on": 2, "unset": {"subtitle": None}}, base=self._work(subtitle="Old"))
        assert res.outcome == EditOutcome.CONFLICT
        assert res.doc["subtitle"] == "Changed"

    def test_input_doc_is_not_mutated(self):
        live = self._work(subjects=["A"])
        apply_patch("work", live, {"work": "/works/OL1W", "based_on": 1, "add": {"subjects": ["B"]}})
        assert live["subjects"] == ["A"]


class TestIntroducedFieldErrors:
    """Delta validation: only violations the patch introduces in touched fields."""

    def test_pre_existing_violation_in_untouched_field_is_ignored(self):
        # Grandfathered edition: ocaid exceeds the schema cap. Patch touches only subjects.
        live = {"key": "/books/OL1M", "ocaid": "x" * 60, "subjects": ["ok"]}
        resulting = {"key": "/books/OL1M", "ocaid": "x" * 60, "subjects": ["ok", "new"]}
        record = {"edition": "/books/OL1M", "based_on": 1, "add": {"subjects": ["new"]}}
        assert _introduced_field_errors("edition", live, resulting, record) == []

    def test_violation_introduced_in_touched_field_is_reported(self):
        live = {"key": "/books/OL1M"}  # ocaid empty
        resulting = {"key": "/books/OL1M", "ocaid": "x" * 60}
        record = {"edition": "/books/OL1M", "based_on": 1, "set": {"ocaid": "x" * 60}}
        assert any("ocaid" in e for e in _introduced_field_errors("edition", live, resulting, record))


@pytest.mark.usefixtures("mock_site")
class TestApplyEditSubmission:
    def _save_work(self, mock_site, key="/works/OL1W", **fields):
        mock_site.save({"key": key, "type": {"key": "/type/work"}, **fields})

    def test_set_applies_when_live_matches_based_on(self, mock_site):
        self._save_work(mock_site, title="Old")  # revision 1
        result = apply_edit_submission({"work": "/works/OL1W", "based_on": 1, "set": {"title": "New"}})
        assert result.outcome == EditOutcome.APPLIED
        doc = mock_site.get("/works/OL1W")
        assert doc.title == "New"
        assert doc.revision == 2

    def test_set_conflicts_when_live_drifted(self, mock_site):
        self._save_work(mock_site, title="Old")  # rev 1
        self._save_work(mock_site, title="Changed")  # rev 2
        result = apply_edit_submission({"work": "/works/OL1W", "based_on": 1, "set": {"title": "New"}})
        assert result.outcome == EditOutcome.CONFLICT
        assert mock_site.get("/works/OL1W").title == "Changed"  # untouched

    def test_mek_add_title_conflict_when_filled_since_based_on(self, mock_site):
        self._save_work(mock_site, subjects=["x"])  # rev 1, no title
        self._save_work(mock_site, subjects=["x"], title="Theirs")  # rev 2, title filled
        result = apply_edit_submission({"work": "/works/OL1W", "based_on": 1, "add": {"title": "Mine"}})
        assert result.outcome == EditOutcome.CONFLICT
        assert mock_site.get("/works/OL1W").title == "Theirs"

    def test_add_list_survives_a_version_bump(self, mock_site):
        self._save_work(mock_site, subjects=["A"])  # rev 1
        self._save_work(mock_site, subjects=["A", "Concurrent"])  # rev 2
        result = apply_edit_submission({"work": "/works/OL1W", "based_on": 1, "add": {"subjects": ["B"]}})
        assert result.outcome == EditOutcome.APPLIED
        assert mock_site.get("/works/OL1W").subjects == ["A", "Concurrent", "B"]

    def test_scalar_list_add_is_idempotent_on_resubmit(self, mock_site):
        # Guillermo #4: resubmitting the same add must not grow the list.
        self._save_work(mock_site, subjects=["A"])  # rev 1
        first = apply_edit_submission({"work": "/works/OL1W", "add": {"subjects": ["B"]}})
        assert first.outcome == EditOutcome.APPLIED
        assert mock_site.get("/works/OL1W").subjects == ["A", "B"]
        second = apply_edit_submission({"work": "/works/OL1W", "add": {"subjects": ["B"]}})
        assert second.outcome == EditOutcome.APPLIED  # no-op success
        assert mock_site.get("/works/OL1W").subjects == ["A", "B"]  # not ["A","B","B"]

    def test_comment_is_recorded(self, mock_site):
        self._save_work(mock_site, title="Old")
        apply_edit_submission({"work": "/works/OL1W", "based_on": 1, "set": {"title": "New"}}, comment="BookWorm edit (patron p42)")
        assert mock_site.changesets[-1]["comment"] == "BookWorm edit (patron p42)"

    def test_missing_target_is_reported(self, mock_site):
        result = apply_edit_submission({"work": "/works/OL404W", "based_on": 1, "set": {"title": "x"}})
        assert result.outcome == EditOutcome.MISSING

    def test_wrong_live_type_is_invalid(self, mock_site):
        # A redirect can share a /works/ key; patching it would corrupt it.
        mock_site.save({"key": "/works/OL1W", "type": {"key": "/type/redirect"}, "location": "/works/OL2W"})
        result = apply_edit_submission({"work": "/works/OL1W", "based_on": 1, "set": {"title": "x"}})
        assert result.outcome == EditOutcome.INVALID

    def test_edit_to_grandfathered_record_is_not_blocked(self, mock_site):
        # impa's case: a pre-existing schema violation in an untouched field must
        # not strand an unrelated valid edit.
        mock_site.save({"key": "/books/OL1M", "type": {"key": "/type/edition"}, "ocaid": "x" * 60})  # bad ocaid, rev 1
        result = apply_edit_submission({"edition": "/books/OL1M", "based_on": 1, "add": {"subjects": ["New"]}})
        assert result.outcome == EditOutcome.APPLIED
        assert mock_site.get("/books/OL1M").subjects == ["New"]

    def test_invalid_submission_is_reported_and_not_saved(self, mock_site):
        self._save_work(mock_site, title="Old")
        result = apply_edit_submission({"work": "/works/OL1W", "set": {"title": "no based_on"}})
        assert result.outcome == EditOutcome.INVALID
        assert mock_site.get("/works/OL1W").revision == 1


@pytest.mark.usefixtures("mock_site")
class TestApplyEditSubmissionAuthor:
    """Update-Author end-to-end against real infobase versioning (Mek's scope)."""

    def _save_author(self, mock_site, key="/authors/OL1A", **fields):
        mock_site.save({"key": key, "type": {"key": "/type/author"}, **fields})

    def test_set_scalar_applies_when_live_matches_based_on(self, mock_site):
        self._save_author(mock_site, name="Jane Doe")  # rev 1
        result = apply_edit_submission({"author": "/authors/OL1A", "based_on": 1, "set": {"name": "Jane A. Doe"}})
        assert result.outcome == EditOutcome.APPLIED
        doc = mock_site.get("/authors/OL1A")
        assert doc.name == "Jane A. Doe"
        assert doc.revision == 2

    def test_set_scalar_conflicts_when_live_drifted(self, mock_site):
        self._save_author(mock_site, name="Jane Doe")  # rev 1
        self._save_author(mock_site, name="Jane Smith")  # rev 2
        result = apply_edit_submission({"author": "/authors/OL1A", "based_on": 1, "set": {"name": "Jane A. Doe"}})
        assert result.outcome == EditOutcome.CONFLICT
        assert mock_site.get("/authors/OL1A").name == "Jane Smith"  # untouched

    def test_add_scalar_conflicts_when_filled_since_based_on(self, mock_site):
        self._save_author(mock_site, name="Jane")  # rev 1, no birth_date
        self._save_author(mock_site, name="Jane", birth_date="1900")  # rev 2, filled
        result = apply_edit_submission({"author": "/authors/OL1A", "based_on": 1, "add": {"birth_date": "1901"}})
        assert result.outcome == EditOutcome.CONFLICT
        assert mock_site.get("/authors/OL1A").birth_date == "1900"

    def test_add_list_survives_a_version_bump(self, mock_site):
        self._save_author(mock_site, name="J", alternate_names=["J. Doe"])  # rev 1
        self._save_author(mock_site, name="J", alternate_names=["J. Doe", "Concurrent"])  # rev 2
        result = apply_edit_submission({"author": "/authors/OL1A", "based_on": 1, "add": {"alternate_names": ["Janie"]}})
        assert result.outcome == EditOutcome.APPLIED
        assert mock_site.get("/authors/OL1A").alternate_names == ["J. Doe", "Concurrent", "Janie"]

    def test_remove_list_takes_value_out(self, mock_site):
        self._save_author(mock_site, name="J", alternate_names=["Keep", "Drop"])  # rev 1
        result = apply_edit_submission({"author": "/authors/OL1A", "add": {"alternate_names": []}, "remove": {"alternate_names": ["Drop"]}})
        assert result.outcome == EditOutcome.APPLIED
        assert mock_site.get("/authors/OL1A").alternate_names == ["Keep"]

    def test_unset_scalar_removes_field(self, mock_site):
        self._save_author(mock_site, name="J", birth_date="1900")  # rev 1
        result = apply_edit_submission({"author": "/authors/OL1A", "based_on": 1, "unset": {"birth_date": None}})
        assert result.outcome == EditOutcome.APPLIED
        assert "birth_date" not in mock_site.get("/authors/OL1A").dict()

    def test_missing_author_is_reported(self, mock_site):
        result = apply_edit_submission({"author": "/authors/OL404A", "based_on": 1, "set": {"name": "x"}})
        assert result.outcome == EditOutcome.MISSING

    def test_wrong_live_type_is_invalid(self, mock_site):
        mock_site.save({"key": "/authors/OL1A", "type": {"key": "/type/redirect"}, "location": "/authors/OL2A"})
        result = apply_edit_submission({"author": "/authors/OL1A", "based_on": 1, "set": {"name": "x"}})
        assert result.outcome == EditOutcome.INVALID

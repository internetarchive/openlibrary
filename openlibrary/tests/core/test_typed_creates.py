"""Unit tests for the typed-create engine (``openlibrary.core.imports.typed_creates``).

Fast, mock-site tests pinning each critical decision point: detection, per-type schema
validation (the accept/reject set), the creatable-type allowlist gate, managed-field
stripping, and the match-or-create resolve/link logic with its status vocabulary. The
end-to-end path through the real endpoint and Courier is covered in the integration tests.
"""

import pytest

from openlibrary.catalog.add_book import load
from openlibrary.core.imports import typed_creates as tc


class TestDetection:
    def test_root_type_reads_the_discriminator(self):
        assert tc.root_type({"type": {"key": "/type/work"}}) == "/type/work"
        assert tc.root_type({"title": "no type"}) is None
        assert tc.root_type("not a dict") is None

    def test_is_typed_create_only_for_creatable_roots(self):
        assert tc.is_typed_create({"type": {"key": "/type/work"}})
        assert tc.is_typed_create({"type": {"key": "/type/author"}})
        assert tc.is_typed_create({"type": {"key": "/type/edition"}})
        assert not tc.is_typed_create({"type": {"key": "/type/tag"}})
        assert not tc.is_typed_create({"title": "book record"})


class TestSchemaValidation:
    """The per-type schema is the contract: the accept/reject set, as discrete cases."""

    def test_accepts_work_root_with_authors_and_editions(self):
        record = {
            "type": {"key": "/type/work"},
            "title": "T",
            "authors": [{"type": {"key": "/type/author"}, "name": "A"}],
            "editions": [{"type": {"key": "/type/edition"}, "title": "T", "source_records": ["ia:x"]}],
        }
        assert tc.validate_typed_create(record) == []

    def test_accepts_author_root_and_edition_root(self):
        assert tc.validate_typed_create({"type": {"key": "/type/author"}, "name": "A"}) == []
        edition = {
            "type": {"key": "/type/edition"},
            "title": "T",
            "source_records": ["ia:x"],
            "works": [{"type": {"key": "/type/work"}, "title": "T"}],
        }
        assert tc.validate_typed_create(edition) == []

    def test_accepts_an_existing_record_reference(self):
        record = {
            "type": {"key": "/type/work"},
            "title": "T",
            "authors": [{"type": {"key": "/type/author"}, "key": "/authors/OL1A"}],
        }
        assert tc.validate_typed_create(record) == []

    def test_rejects_edition_without_works(self):
        assert tc.validate_typed_create({"type": {"key": "/type/edition"}, "title": "T"})

    def test_rejects_root_carrying_a_key(self):
        assert tc.validate_typed_create({"type": {"key": "/type/work"}, "key": "/works/OL1W", "title": "T"})

    def test_rejects_edition_node_carrying_authors(self):
        record = {
            "type": {"key": "/type/work"},
            "title": "T",
            "editions": [{"type": {"key": "/type/edition"}, "title": "T", "authors": [{"name": "X"}]}],
        }
        assert tc.validate_typed_create(record)

    def test_rejects_reference_node_with_extra_content(self):
        record = {
            "type": {"key": "/type/work"},
            "title": "T",
            "authors": [{"type": {"key": "/type/author"}, "key": "/authors/OL1A", "name": "New"}],
        }
        assert tc.validate_typed_create(record)

    def test_rejects_deeper_than_one_level_of_new_nesting(self):
        record = {
            "type": {"key": "/type/work"},
            "title": "T",
            "editions": [
                {
                    "type": {"key": "/type/edition"},
                    "title": "T",
                    "works": [{"type": {"key": "/type/work"}, "title": "deep"}],
                }
            ],
        }
        assert tc.validate_typed_create(record)

    def test_rejects_wrong_nested_type(self):
        record = {
            "type": {"key": "/type/work"},
            "title": "T",
            "authors": [{"type": {"key": "/type/work"}, "name": "X"}],
        }
        assert tc.validate_typed_create(record)

    def test_rejects_a_non_creatable_root_type(self):
        assert tc.validate_typed_create({"type": {"key": "/type/tag"}, "name": "T"})


class TestHardGates:
    """Belt-and-suspenders gates that run before any write, independent of the schema."""

    def test_allowlist_rejects_a_forbidden_type(self):
        with pytest.raises(tc.TypedCreateError):
            tc._guard_type({"type": {"key": "/type/tag"}, "name": "X"})

    def test_managed_fields_are_stripped_from_a_created_node(self, mock_site):
        # A node carrying Catalog-managed fields must not smuggle them into the write.
        resolver = tc._Resolver(source="ia:x", save=True)
        resolver.resolve_author({"type": {"key": "/type/author"}, "name": "Forged", "revision": 99, "latest_revision": 99})
        (author_doc,) = resolver.edits
        assert "revision" not in author_doc
        assert "latest_revision" not in author_doc
        assert author_doc["name"] == "Forged"


class TestResolveAndLink:
    def test_work_root_links_authors_and_editions(self, mock_site):
        record = {
            "type": {"key": "/type/work"},
            "title": "A Brand New Work",
            "subjects": ["Testing"],
            "authors": [{"type": {"key": "/type/author"}, "name": "Jane Novelist"}],
            "editions": [
                {
                    "type": {"key": "/type/edition"},
                    "title": "A Brand New Work",
                    "source_records": ["bwb:9999999999999"],
                    "publishers": ["Test Press"],
                }
            ],
        }
        result = tc.apply_typed_create(record, save=True)
        assert result.success, result.message
        work = mock_site.get(result.root.key)
        author_key = next(n.key for n in result.nodes if n.type == "/type/author")
        edition_key = next(n.key for n in result.nodes if n.type == "/type/edition")
        # work.authors -> author_role -> author
        assert work["authors"][0]["author"]["key"] == author_key
        assert work["authors"][0]["type"]["key"] == "/type/author_role"
        # edition.works -> the new work
        edition = mock_site.get(edition_key)
        assert [w["key"] for w in edition["works"]] == [result.root.key]
        statuses = {n.type: n.status for n in result.nodes}
        assert statuses == {"/type/work": "created", "/type/author": "created", "/type/edition": "created"}

    def test_author_root_credits_each_work_once(self, mock_site):
        record = {
            "type": {"key": "/type/author"},
            "name": "Solo Author",
            "works": [{"type": {"key": "/type/work"}, "title": "First Solo Work"}],
        }
        result = tc.apply_typed_create(record, save=True)
        assert result.success, result.message
        # The root author is resolved exactly once (not re-created per work).
        created_authors = [n for n in result.nodes if n.type == "/type/author"]
        assert len(created_authors) == 1
        work_key = next(n.key for n in result.nodes if n.type == "/type/work")
        work = mock_site.get(work_key)
        assert work["authors"][0]["author"]["key"] == result.root.key

    def test_edition_root_links_to_its_work(self, mock_site):
        record = {
            "type": {"key": "/type/edition"},
            "title": "Edition Rooted",
            "source_records": ["bwb:2222222222222"],
            "works": [{"type": {"key": "/type/work"}, "title": "Edition Rooted"}],
        }
        result = tc.apply_typed_create(record, save=True)
        assert result.success, result.message
        edition = mock_site.get(result.root.key)
        work_key = next(n.key for n in result.nodes if n.type == "/type/work")
        assert [w["key"] for w in edition["works"]] == [work_key]

    def test_existing_record_is_referenced_not_recreated(self, mock_site):
        existing = load({"title": "Seed", "source_records": ["ia:seed00xxxx"], "authors": [{"name": "Ref Author"}]})
        author_key = existing["authors"][0]["key"]
        record = {
            "type": {"key": "/type/work"},
            "title": "Another Work By Ref",
            "authors": [{"type": {"key": "/type/author"}, "key": author_key}],
        }
        result = tc.apply_typed_create(record, save=False)
        assert result.success, result.message
        author_node = next(n for n in result.nodes if n.type == "/type/author")
        assert author_node.status == "referenced"
        assert author_node.key == author_key

    def test_dangling_reference_is_rejected(self, mock_site):
        record = {
            "type": {"key": "/type/work"},
            "title": "T",
            "authors": [{"type": {"key": "/type/author"}, "key": "/authors/OL404A"}],
        }
        result = tc.apply_typed_create(record, save=False)
        assert not result.success
        assert "/authors/OL404A" in result.message


class TestMatchOrCreate:
    def test_existing_author_is_matched_not_duplicated(self, mock_site):
        load({"title": "Seeded Title", "source_records": ["ia:seededtitle00xxxx"], "authors": [{"name": "Repeat Author"}]})
        result = tc.apply_typed_create({"type": {"key": "/type/author"}, "name": "Repeat Author"}, save=False)
        assert result.success, result.message
        assert result.root.status == "matched"

    def test_existing_edition_is_matched_by_isbn(self, mock_site):
        load(
            {
                "title": "ISBN Seed",
                "source_records": ["ia:isbnseed00xxxx"],
                "isbn_13": ["9780000000001"],
                "authors": [{"name": "ISBN Author"}],
            }
        )
        record = {
            "type": {"key": "/type/edition"},
            "title": "ISBN Seed",
            "isbn_13": ["9780000000001"],
            "source_records": ["bwb:6666666666666"],
            "works": [{"type": {"key": "/type/work"}, "title": "ISBN Seed"}],
        }
        result = tc.apply_typed_create(record, save=False)
        assert result.success, result.message
        assert result.root.status in {"matched", "modified"}

    def test_matched_work_gains_new_subjects(self, mock_site):
        load(
            {
                "title": "Merge Target",
                "source_records": ["ia:mergetarget00xxxx"],
                "authors": [{"name": "Merge Author"}],
                "subjects": ["Existing Subject"],
            }
        )
        record = {
            "type": {"key": "/type/work"},
            "title": "Merge Target",
            "subjects": ["Existing Subject", "Fresh Subject"],
            "authors": [{"type": {"key": "/type/author"}, "name": "Merge Author"}],
        }
        result = tc.apply_typed_create(record, save=True)
        assert result.success, result.message
        assert result.root.status == "modified"
        work = mock_site.get(result.root.key)
        assert "Fresh Subject" in work["subjects"]
        assert work["subjects"].count("Existing Subject") == 1


class TestReceipt:
    def test_receipt_buckets_every_node_by_status(self, mock_site):
        record = {
            "type": {"key": "/type/work"},
            "title": "Receipt Work",
            "authors": [{"type": {"key": "/type/author"}, "name": "Receipt Author"}],
            "editions": [{"type": {"key": "/type/edition"}, "title": "Receipt Work", "source_records": ["bwb:7777777777777"]}],
        }
        receipt = tc.apply_typed_create(record, save=False).receipt()
        assert receipt["root"].startswith("/works/")
        kinds = {entry["type"] for entry in receipt["created"]}
        assert kinds == {"/type/work", "/type/author", "/type/edition"}
        assert receipt["matched"] == []
        assert receipt["modified"] == []

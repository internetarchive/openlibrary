from openlibrary.core import ia


class TestQuoteQueryValue:
    def test_plain_token_left_bare(self):
        assert ia._quote_query_value("periodicals") == "periodicals"

    def test_already_quoted_passed_through(self):
        assert ia._quote_query_value('"*report*"') == '"*report*"'

    def test_whitespace_value_gets_quoted(self):
        assert ia._quote_query_value("annual report") == '"annual report"'

    def test_colon_value_gets_quoted(self):
        # The EXCLUDED_CREATORS entry that is unquoted in the notebook.
        assert ia._quote_query_value("United States.: National Recovery Administration") == '"United States.: National Recovery Administration"'


class TestGroupedOr:
    def test_groups_values_with_or(self):
        assert ia.grouped_or("subject", ["newspaper", "magazine"]) == "subject:(newspaper OR magazine)"

    def test_quotes_members_needing_quotes(self):
        assert ia.grouped_or("title", ["census", '"annual report"']) == 'title:(census OR "annual report")'


class TestWhatIsABookQuery:
    def test_required_clauses_present(self):
        q = ia.build_what_is_a_book_query()
        for clause in ("mediatype:texts", "format:pdf", "date:*", "creator:*", "title:*", "scanningcenter:*"):
            assert clause in q

    def test_repub_states_include_23_and_exclude_6(self):
        # Follows the notebook's executable REQUIRED_FIELDS (adds 23, omits 6).
        q = ia.build_what_is_a_book_query()
        assert "repub_state:(4 OR 19 OR 20 OR 22 OR 23)" in q
        assert "repub_state:6" not in q

    def test_min_length_clause_toggles(self):
        assert ia.MIN_LENGTH in ia.build_what_is_a_book_query()
        assert ia.MIN_LENGTH not in ia.build_what_is_a_book_query(require_min_length=False)

    def test_approved_and_exempt_collections_are_a_membership_group(self):
        q = ia.build_what_is_a_book_query()
        assert "collection:(internetarchivebooks OR" in q
        # exempt escape hatch OR-ed into the same membership group
        assert "OR collection:(thoth-archiving-network))" in q

    def test_serials_hard_excluded(self):
        q = ia.build_what_is_a_book_query()
        assert "-issn:*" in q  # serials carry an ISSN
        assert '"[serial]"' in q  # serial-marked titles

    def test_excluded_kinds_negated_against_subject(self):
        q = ia.build_what_is_a_book_query()
        assert "-subject:(newspaper OR magazine)" in q

    def test_excluded_subjects_creators_titles_collections_negated(self):
        q = ia.build_what_is_a_book_query()
        assert "-subject:(journal OR logbook OR report OR thesis OR theses OR yearbook)" in q
        assert '-creator:(court OR "United States.: National Recovery Administration" OR "*census")' in q
        assert '-title:(census OR "annual report" OR "[serial]")' in q
        assert "-collection:(sim_microfilm OR" in q

    def test_noindex_and_bad_metadata_excluded(self):
        q = ia.build_what_is_a_book_query()
        assert "-(noindex:true AND neverindex:*)" in q
        assert "-source:folio" in q
        assert "-simplelists__flagged_as_bad_metadata:*" in q

    def test_extra_clauses_appended(self):
        q = ia.build_what_is_a_book_query(extra_clauses=["-openlibrary_edition:*"])
        assert q.endswith("-openlibrary_edition:*")
        assert " AND -openlibrary_edition:*" in q

    def test_valid_ready_repub_states_backcompat_alias(self):
        # Prior consumers import this name; it now tracks REPUB_STATES.
        assert ia.VALID_READY_REPUB_STATES == ia.REPUB_STATES == ["4", "19", "20", "22", "23"]

    def test_exempt_collections_backcompat_shape(self):
        # Prior shape was a list of pre-prefixed `collection:` clauses.
        assert ia.EXEMPT_COLLECTIONS == ["collection:thoth-archiving-network"]


class TestRepubStateReadiness:
    """repub_state 23 is now "ready" not just for the cron, but for the
    single-item import gate (`get_item_status`) too -- one definition, two
    consumers. These lock that intended cross-consumer behavior."""

    def test_repub_state_23_is_ready(self):
        metadata = {"mediatype": "texts", "repub_state": "23", "imagecount": "50"}
        assert ia.ItemEdition.get_item_status("foo23bar", metadata) == "ok"

    def test_repub_state_6_is_not_ready(self):
        # `6` is deliberately excluded (notebook code omits it; see PR).
        metadata = {"mediatype": "texts", "repub_state": "6", "imagecount": "50"}
        assert ia.ItemEdition.get_item_status("foo06bar", metadata) == "bad-repub-state"


def test_get_metadata(monkeypatch, mock_memcache):
    metadata = {
        "metadata": {
            "title": "Foo",
            "identifier": "foo00bar",
            "collection": ["printdisabled", "inlibrary"],
        }
    }

    monkeypatch.setattr(ia, "get_api_response", lambda *args: metadata)
    assert ia.get_metadata("foo00bar") == {
        "title": "Foo",
        "identifier": "foo00bar",
        "collection": ["printdisabled", "inlibrary"],
        "access-restricted": False,
        "_filenames": [],
    }


def test_get_metadata_empty(monkeypatch, mock_memcache):
    monkeypatch.setattr(ia, "get_api_response", lambda *args: {})
    assert ia.get_metadata("foo02bar") == {}

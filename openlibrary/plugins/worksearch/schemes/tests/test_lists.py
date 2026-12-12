import pytest

from openlibrary.plugins.worksearch.code import _prepare_solr_query_params
from openlibrary.plugins.worksearch.schemes.lists import ListSearchScheme


def test_q_to_solr_params_includes_qf():
    s = ListSearchScheme()
    params = dict(s.q_to_solr_params("library journal", set(), []))
    assert params["qf"] == "subject place person time name^10"
    assert params["defType"] == "edismax"
    assert params["q.op"] == "AND"


def test_q_to_solr_params_seed_count_filter_added_by_default():
    s = ListSearchScheme()
    params = s.q_to_solr_params("library journal", set(), [])
    fq_values = [v for k, v in params if k == "fq"]
    assert "seed_count:[2 TO *] OR list_type:series" in fq_values


def test_q_to_solr_params_seed_count_filter_skipped_when_queried():
    s = ListSearchScheme()
    params = s.q_to_solr_params("seed_count:[5 TO *]", set(), [])
    fq_values = [v for k, v in params if k == "fq"]
    assert not fq_values


@pytest.mark.parametrize(
    ("list_type", "expected_fq"),
    [
        ("user_list", "list_type:user_list"),
        ("community_list", "list_type:community_list"),
        ("series", "list_type:series"),
        ("all", None),
    ],
)
def test_type_param_filters_by_list_type(list_type, expected_fq):
    params, _ = _prepare_solr_query_params(ListSearchScheme(), {"q": "dogs", "type": list_type})
    type_fqs = [v for k, v in params if k == "fq" and v.startswith("list_type:")]
    assert type_fqs == ([expected_fq] if expected_fq else [])

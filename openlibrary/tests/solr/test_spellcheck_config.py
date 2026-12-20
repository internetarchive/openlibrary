"""Guards on Solr spellcheck dictionary configuration.

DirectSolrSpellChecker builds suggestions from indexed terms of a configured field.
If that field's analyzer stems, suggestions come back as stems ("televis") rather than
real words. These tests read conf/solr/conf (the deployed configset) so they fail when
configuration would produce broken suggestions.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

CONF_DIR = Path(__file__).resolve().parents[3] / "conf" / "solr" / "conf"
SOLRCONFIG = CONF_DIR / "solrconfig.xml"
SCHEMA = CONF_DIR / "managed-schema.xml"

STEMMERS = {"porterStem", "SnowballPorterStemmer", "stemmer"}


@pytest.fixture(scope="module")
def solrconfig():
    return ET.parse(SOLRCONFIG).getroot()


@pytest.fixture(scope="module")
def schema():
    return ET.parse(SCHEMA).getroot()


def direct_solr_spellchecker_dictionaries(solrconfig):
    component = solrconfig.find(".//searchComponent[@name='spellcheck']")
    assert component is not None, "no spellcheck searchComponent in solrconfig.xml"
    dictionaries = []
    for checker in component.findall("lst[@name='spellchecker']"):
        if checker.findtext("str[@name='classname']") != "solr.DirectSolrSpellChecker":
            continue
        name = checker.findtext("str[@name='name']") or "<unnamed>"
        field = checker.findtext("str[@name='field']")
        assert field, f"DirectSolrSpellChecker {name!r} declares no <str name='field'>"
        dictionaries.append({"name": name, "field": field})
    assert dictionaries, "no DirectSolrSpellChecker dictionaries configured in solrconfig.xml"
    return dictionaries


def field_type_name(schema, field_name):
    for field in schema.findall(".//field"):
        if field.get("name") == field_name:
            return field.get("type")
    return None


def index_analyzer_filters(schema, type_name):
    for field_type in schema.findall(".//fieldType"):
        if field_type.get("name") != type_name:
            continue
        analyzer = field_type.find("analyzer[@type='index']")
        assert analyzer is not None, f"fieldType {type_name!r} has no index analyzer"
        return {f.get("name") for f in analyzer.findall("filter")}
    return None


def test_direct_solr_spellchecker_dictionaries_use_existing_unstemmed_fields(solrconfig, schema):
    for checker in direct_solr_spellchecker_dictionaries(solrconfig):
        name = checker["name"]
        field = checker["field"]
        type_name = field_type_name(schema, field)
        assert type_name, f"spellchecker {name!r} uses field {field!r}, but that field is not declared in managed-schema.xml"
        filters = index_analyzer_filters(schema, type_name)
        assert filters is not None, f"spellchecker {name!r} field {field!r} uses unknown fieldType {type_name!r}"
        stemmers = filters & STEMMERS
        assert not stemmers, (
            f"spellchecker {name!r} field {field!r} (fieldType {type_name!r}) uses stemming filters {sorted(stemmers)}; "
            "a stemmed dictionary returns word stems instead of real suggestions"
        )


def test_dictionary_fields_receive_title_and_author_names(solrconfig, schema):
    copies = {(cf.get("source"), cf.get("dest")) for cf in schema.findall(".//copyField")}
    for checker in direct_solr_spellchecker_dictionaries(solrconfig):
        field = checker["field"]
        for source in ("title", "author_name", "author_alternative_name"):
            assert (source, field) in copies, f"{source!r} is not copied into spellchecker field {field!r}; spellcheck suggestions would miss that content"


def test_dictionary_fields_accept_multiple_values(solrconfig, schema):
    for checker in direct_solr_spellchecker_dictionaries(solrconfig):
        field = checker["field"]
        field_def = next((f for f in schema.findall(".//field") if f.get("name") == field), None)
        assert field_def is not None, f"spellchecker field {field!r} is not declared in managed-schema.xml"
        assert field_def.get("multiValued") == "true", f"spellchecker field {field!r} must be multiValued because multiple source fields copy into it"


def test_dictionary_fields_are_excluded_from_work_and_edition_query_fields(solrconfig):
    source = (CONF_DIR.parents[2] / "openlibrary/plugins/worksearch/schemes/works.py").read_text()

    def query_field_list(name: str) -> list[str]:
        match = re.search(rf'\b{name}\s*=\s*"([^"]*)"', source)
        assert match, f"could not find {name} definition in openlibrary/plugins/worksearch/schemes/works.py"
        return match.group(1).split()

    solr_qf = query_field_list("solr_qf")
    ed_qf = query_field_list("ed_qf")

    for checker in direct_solr_spellchecker_dictionaries(solrconfig):
        field = checker["field"]

        assert field not in solr_qf, (
            f"Spellchecker field {field!r} appears in work query fields (solr_qf); it must not affect normal work search matching or ranking"
        )
        assert field not in ed_qf, (
            f"Spellchecker field {field!r} appears in edition query fields (ed_qf); it must not affect normal edition search matching or ranking"
        )

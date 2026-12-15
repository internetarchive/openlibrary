from pathlib import Path

from pymarc import Field, Record, Subfield

from openlibrary.catalog.marc.html import html_record

TEST_DATA = Path(__file__).with_name("test_data") / "bin_input"


def test_html_line_marc8():
    filepath = TEST_DATA / "uoft_4351105_1626.mrc"
    expected_utf8 = "<b>700</b> <code>1  <b>$a</b>Ovsi︠a︡nnikov, Mikhail Fedotovich.</code><br>"
    record = html_record(filepath.read_bytes())
    result = record.html()
    assert expected_utf8 in result


def test_html_escapes_tags_indicators_and_subfield_codes():
    record = Record(force_utf8=True)
    record.add_field(Field(tag="<i>", indicators=['"', "<"], subfields=[Subfield(code="<", value='a"<b>')]))
    result = html_record(record.as_marc()).html()
    assert "<i>" not in result
    assert "<b>$<</b>" not in result
    assert "<b>&lt;i&gt;</b> <code>&#34;&lt; <b>$&lt;</b>a&#34;&lt;b&gt;</code>" in result

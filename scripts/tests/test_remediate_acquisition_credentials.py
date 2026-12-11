"""Pure-logic tests for the acquisition-credential remediation scan (#14974).

The DB walk is exercised through the acquisitions/import model tests; here we
pin the tree walk and the redaction, which must never surface a secret.
"""

import json

from ..remediate_acquisition_credentials import _redact, scrub_tree


def test_scrub_tree_strips_userinfo_from_every_href_key():
    data = {
        "acquisitions": [
            {
                "access": "buy",
                "url": "https://KEY:@buy.test/b.epub",
                "source_url": "https://USER:PASS@feed.test/pub/1",
                "link": {"rel": "buy", "href": "https://TOKEN@buy.test/b.epub"},
            }
        ]
    }
    scrubbed, changed = scrub_tree(data, [], None)
    assert changed == 3
    acq = scrubbed["acquisitions"][0]
    assert acq["url"] == "https://buy.test/b.epub"
    assert acq["source_url"] == "https://feed.test/pub/1"
    assert acq["link"]["href"] == "https://buy.test/b.epub"
    # No secret survives anywhere in the structure.
    blob = json.dumps(scrubbed)
    for secret in ("KEY", "USER", "PASS", "TOKEN"):
        assert secret not in blob


def test_scrub_tree_leaves_clean_hrefs_untouched():
    data = {"url": "https://buy.test/b.epub", "link": {"href": "https://buy.test/b.epub"}}
    scrubbed, changed = scrub_tree(data, [], None)
    assert changed == 0
    assert scrubbed == data


def test_scrub_tree_ignores_non_url_string_keys():
    data = {"title": "A@B", "note": "user:pass@host"}
    _, changed = scrub_tree(data, [], None)
    assert changed == 0


def test_scrub_tree_collects_redacted_samples_only():
    samples: list[str] = []
    scrub_tree({"url": "https://SECRET:@buy.test/x"}, samples, None)
    assert samples == ["https://***@buy.test/x"]
    assert "SECRET" not in samples[0]


def test_redact_hides_the_credential_but_keeps_the_host():
    assert _redact("https://KEY:PASS@host.test/path?x=1") == "https://***@host.test/path?x=1"
    assert _redact("https://host.test/path") == "https://host.test/path"

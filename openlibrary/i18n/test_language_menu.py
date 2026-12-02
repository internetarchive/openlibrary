"""Keep the site's language menu in step with the languages that are translated.

The i18n_upstream CI job runs this after pulling openlibrary-i18n, so it sees every language
production ships. A plain checkout only has the older files committed here.
"""

import os
import re

import pytest

from openlibrary.i18n import get_locales
from openlibrary.plugins.openlibrary.code import get_supported_languages

# Translated, but deliberately left out of the language menu, each with the reason. For example:
#     "xx": "Machine translation only; waiting for a native speaker to review it",
NOT_IN_MENU: dict[str, str] = {
    "sv": "Empty catalog until the AI translation run fills it (openlibrary-i18n#448)",
}

PULLED = os.path.exists(os.path.join(os.path.dirname(__file__), "openlibrary-i18n.txt"))


def menu() -> set[str]:
    return set(get_supported_languages()) - {"en"}


def test_every_translated_language_is_in_the_menu():
    missing = set(get_locales()) - menu() - set(NOT_IN_MENU)
    assert not missing, (
        f"Translated but not in the language menu: {sorted(missing)}. Add them to get_supported_languages() "
        "in openlibrary/plugins/openlibrary/code.py, or to NOT_IN_MENU in this file with a reason."
    )


def test_exceptions_are_not_in_the_menu():
    both = set(NOT_IN_MENU) & menu()
    assert not both, f"In the menu, so remove them from NOT_IN_MENU: {sorted(both)}"


@pytest.mark.skipif(not PULLED, reason="needs the translations pulled from openlibrary-i18n")
def test_menu_only_lists_translated_languages():
    extra = menu() - set(get_locales())
    assert not extra, f"In the language menu but not translated: {sorted(extra)}"


@pytest.mark.skipif(not PULLED, reason="needs the translations pulled from openlibrary-i18n")
def test_exceptions_are_translated():
    stale = set(NOT_IN_MENU) - set(get_locales())
    assert not stale, f"In NOT_IN_MENU but not translated, so remove them: {sorted(stale)}"


def test_every_menu_language_has_a_marc_code():
    """The search modal maps the site language to a MARC code (UI_LANG_TO_MARC) to flag results in another language."""
    path = os.path.join(os.path.dirname(__file__), "..", "plugins", "openlibrary", "js", "search-modal", "constants.js")
    with open(path) as f:
        block = re.search(r"export const UI_LANG_TO_MARC = \{(.*?)\};", f.read(), re.DOTALL)
    assert block, "UI_LANG_TO_MARC not found in search-modal/constants.js"
    mapped = set(re.findall(r"^\s*(\w+):", block.group(1), re.MULTILINE))
    missing = set(get_supported_languages()) - mapped
    assert not missing, f"In the language menu but not in UI_LANG_TO_MARC in search-modal/constants.js: {sorted(missing)}"

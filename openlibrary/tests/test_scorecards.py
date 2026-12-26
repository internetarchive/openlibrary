import json
import os
from dataclasses import dataclass

from openlibrary import i18n
from openlibrary.edition_scorecard import EditionScorecard
from openlibrary.scorecards import ScorecardCheck, ScorecardSection, generate_scorecard


@dataclass
class SectionA(ScorecardSection):
    passing_check = ScorecardCheck(name="passing_check", score=10, description="Passing", details="Passing details")
    failing_check = ScorecardCheck(name="failing_check", score=5, description="Failing", details="Failing details")


root = os.path.dirname(__file__)


def test_edition_scorecard_up_to_date():
    yml_path = os.path.join(root, "..", "edition_scorecard.yml")
    py_path = os.path.join(root, "..", "edition_scorecard.py")
    with open(py_path) as f:
        assert generate_scorecard(yml_path).strip() == f.read().strip(), """
    This auto-generated file is out-of-date. Run:
    ./openlibrary/scorecards.py generate openlibrary/edition_scorecard.yml
    """


def test_scorecard_section_to_dict():
    section = SectionA(name="Section A")
    section.set_check(SectionA.passing_check, True)

    assert section.to_dict() == {
        "name": "Section A",
        "score": 10,
        "maxScore": 15,
        "checks": [
            {"description": "Failing", "details": "Failing details", "score": 5, "passing": False},
            {"description": "Passing", "details": "Passing details", "score": 10, "passing": True},
        ],
    }


def test_edition_scorecard_follows_each_requests_language(request_context_fixture, monkeypatch):
    """The checks are created once per process, so their text must not keep the language of the first request."""

    class Spanish:
        def ugettext(self, text):
            return f"es:{text}"

    monkeypatch.setattr(i18n, "load_translations", lambda lang: Spanish() if lang == "es" else None)

    request_context_fixture(lang="es")
    spanish = json.loads(json.dumps(EditionScorecard().to_dict()))
    request_context_fixture(lang="en")
    english = json.loads(json.dumps(EditionScorecard().to_dict()))

    def texts(card):
        checks = [check for section in card["sections"] for check in section["checks"]]
        return [card["name"], *(s["name"] for s in card["sections"]), *(c[k] for c in checks for k in ("description", "details"))]

    assert english["name"] == "Edition Scorecard"
    assert texts(spanish) == [f"es:{text}" for text in texts(english)]

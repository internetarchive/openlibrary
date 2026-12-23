import logging
from dataclasses import dataclass

import requests

from infogami import config
from openlibrary.core import cache
from openlibrary.core.pd import make_pd_request_query
from openlibrary.i18n import gettext as _
from openlibrary.utils import server_timing
from openlibrary.utils.dateutil import DAY_SECS

logger = logging.getLogger("openlibrary.pd")


@dataclass
class PDOption:
    """Represents an option in a print-disability qualifying organization select element"""

    label: str
    value: str


def get_pd_options() -> list[PDOption]:
    """Returns a list of all print-disability qualifying organization options"""
    options = [
        PDOption("BARD", "ia_nlsbardaccess_disabilityresources"),
        PDOption("BookShare", "ia_bookshareaccess_disabilityresources"),
        PDOption("ACE", "aceportalocul_disabilityresources"),
        PDOption(_("I don't have one yet"), "unqualified"),
    ]

    pd_orgs = cached_pd_org_query()
    options += [PDOption(org.get("title"), org.get("identifier")) for org in pd_orgs]

    return options


def get_pd_org(identifier: str) -> dict:
    """Returns a dict containing the name and identifier of the
    organization associated with the given identifier.

    Falls back to vtmas_disabilityresources if no match is found.
    """
    orgs = cached_pd_org_query()
    vtmas = {
        "identifier": "vtmas_disabilityresources",
        "title": "Vermont Mutual Aid Society",
    }
    for org in orgs:
        if org["identifier"] == identifier:
            return org

    return vtmas


def make_pd_org_query() -> list:
    """Returns a list of items found in the "Qualifying Authorities for Print-Disabled Access" collection

    Raises rather than returning an empty list on failure, so a failed refresh keeps the cached list.
    """
    base_url = config.get("bookreader_host", "")
    if not base_url:
        return []
    params = "q=collection:print_disability_access&fl[]=identifier,title&rows=1000&page=1&output=json"
    url = f"https://{base_url}/advancedsearch.php?{params}"
    # Logged here because background_memoize refreshes on a thread, where no caller sees the exception.
    try:
        with server_timing.timed("ia-pd-orgs") as call:
            response = requests.get(url, timeout=5)
            call.failed = response.status_code >= 500
        response.raise_for_status()
        if not (org_list := response.json().get("response", {}).get("docs")):
            raise ValueError("archive.org returned no print disability organizations")
        return sorted(org_list, key=lambda org: org.get("title", "").lower())
    except Exception:
        logger.exception("Could not fetch the print disability organizations from archive.org.")
        raise


def cached_pd_org_query() -> list:
    mc = cache.background_memoize(make_pd_org_query, "pd-org-query", timeout=DAY_SECS)
    try:
        return mc()
    except requests.RequestException, ValueError, AttributeError, TypeError:  # already logged; the last two are malformed replies
        return []


def get_pd_dashboard_data() -> dict:
    def calc_totals(_request_data):
        results = {
            "requested": 0,
            "emailed": 0,
            "fulfilled": 0,
            "total": 0,
        }
        for row in _request_data:
            results["requested"] += row["requested"]
            results["emailed"] += row["emailed"]
            results["fulfilled"] += row["fulfilled"]
            results["total"] += row["requested"] + row["emailed"] + row["fulfilled"]
        return results

    def enrich_data(_request_data):
        for d in _request_data:
            pda = d["qualifying_org"]
            d["display_name"] = "No Qualifying Authority Selected" if pda == "unqualified" else get_pd_org(pda)["title"]

    request_data = make_pd_request_query()
    totals = calc_totals(request_data)
    enrich_data(request_data)
    return {
        "data": request_data,
        "totals": totals,
    }


def setup():
    pass

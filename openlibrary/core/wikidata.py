"""
The purpose of this file is to:
1. Interact with the Wikidata API
2. Store the results
3. Make the results easy to access from other files
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime

import httpx2

from openlibrary.core import db  # noqa: TID251
from openlibrary.core.helpers import days_since
from openlibrary.i18n import gettext as _
from openlibrary.utils import server_timing

logger = logging.getLogger("core.wikidata")

WIKIDATA_API_URL = "https://www.wikidata.org/w/rest.php/wikibase/v1/entities/items/"
WIKIDATA_CACHE_TTL_DAYS = 30
WIKIDATA_TIMEOUT_SECONDS = 5
# Wikimedia rate-limits clients whose User-Agent has no contact details to 10 requests a minute:
# https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits
WIKIDATA_USER_AGENT = f"OpenLibrary/1.0 (https://openlibrary.org/; openlibrary@archive.org) python-httpx2/{httpx2.__version__}"

# TODO: Pull the icon, label, and base_url from wikidata itself
SOCIAL_PROFILE_CONFIGS = [
    {
        "icon_name": "google_scholar.svg",
        "wikidata_property": "P1960",
        "label": "Google Scholar",
        "base_url": "https://scholar.google.com/citations?user=",
    }
]


@dataclass
class WikidataEntity:
    """
    This is the model of the api response from WikiData plus the updated field
    https://www.wikidata.org/wiki/Wikidata:REST_API
    """

    id: str
    type: str
    labels: dict[str, str]
    descriptions: dict[str, str]
    aliases: dict[str, list[str]]
    statements: dict[str, list[dict]]
    sitelinks: dict[str, dict]
    _updated: datetime  # This is when we fetched the data, not when the entity was changed in Wikidata

    @classmethod
    def from_dict(cls, response: dict, updated: datetime) -> WikidataEntity:
        return cls(
            **response,
            _updated=updated,
        )

    def to_wikidata_api_json_format(self) -> str:
        """
        Transforms the dataclass a JSON string like we get from the Wikidata API.
        This is used for storing the json in the database.
        """
        entity_dict = {
            "id": self.id,
            "type": self.type,
            "labels": self.labels,
            "descriptions": self.descriptions,
            "aliases": self.aliases,
            "statements": self.statements,
            "sitelinks": self.sitelinks,
        }
        return json.dumps(entity_dict)

    def get_description(self, language: str = "en") -> str | None:
        """If a description isn't available in the requested language default to English"""
        return self.descriptions.get(language) or self.descriptions.get("en")

    def get_external_profiles(self, language: str = "en") -> list[dict]:
        """
        Get formatted social profile data for all configured social profiles.

        Returns:
            List of dicts containing url, icon_url, and label for all social profiles
        """
        profiles = []
        profiles.extend(self._get_wiki_profiles(language))

        for profile_config in SOCIAL_PROFILE_CONFIGS:
            values = self._get_statement_values(profile_config["wikidata_property"])
            profiles.extend(
                [
                    {
                        "url": f"{profile_config['base_url']}{value}",
                        "icon_url": f"/static/images/identifier_icons/{profile_config['icon_name']}",
                        "label": profile_config["label"],
                    }
                    for value in values
                ]
            )
        return profiles

    def _get_wiki_profiles(self, language: str) -> list[dict]:
        """
        Get formatted Wikipedia and Wikidata profile data for rendering.

        Args:
            language: The preferred language code (e.g., 'en')

        Returns:
            List of dicts containing url, icon_url, and label for Wikipedia and Wikidata profiles, and
            track, an untranslated name for analytics, where the label is translated
        """
        profiles = []

        # Add Wikipedia link if available
        if wiki_link := self._get_wikipedia_link(language):
            url, lang = wiki_link
            label = "Wikipedia" if lang == language else _("Wikipedia (in %(lang)s)", lang=lang)
            profiles.append(
                {
                    "url": url,
                    "icon_url": "/static/images/identifier_icons/wikipedia.svg",
                    "label": label,
                    "track": "Wikipedia" if lang == language else f"Wikipedia (in {lang})",
                }
            )

        # Add Wikidata link
        profiles.append(
            {
                "url": f"https://www.wikidata.org/wiki/{self.id}",
                "icon_url": "/static/images/identifier_icons/wikidata.svg",
                "label": "Wikidata",
            }
        )

        return profiles

    def get_image_urls(self) -> list[str]:
        """
        Get all image URLs for the entity.
        Images are typically stored on Wikimedia Commons.
        Property P18 is used for images.
        """
        image_filenames = self._get_statement_values("P18")
        base_url = "https://commons.wikimedia.org/wiki/Special:FilePath/"
        return [f"{base_url}{filename.replace(' ', '_')}" for filename in image_filenames]

    def _get_wikipedia_link(self, language: str = "en") -> tuple[str, str] | None:
        """
        Get the Wikipedia URL and language for a given language code.
        Falls back to English if requested language is unavailable.
        """
        requested_wiki = f"{language}wiki"
        english_wiki = "enwiki"

        if requested_wiki in self.sitelinks:
            return self.sitelinks[requested_wiki]["url"], language
        elif english_wiki in self.sitelinks:
            return self.sitelinks[english_wiki]["url"], "en"
        return None

    def _get_statement_values(self, property_id: str) -> list[str]:
        """
        Get all values for a given property statement (e.g., P2038).
        Returns an empty list if the property doesn't exist.
        """
        if property_id not in self.statements:
            return []

        return [statement["value"]["content"] for statement in self.statements[property_id] if "value" in statement and "content" in statement["value"]]


def _cache_expired(entity: WikidataEntity) -> bool:
    return days_since(entity._updated) > WIKIDATA_CACHE_TTL_DAYS


def get_wikidata_entity(qid: str, bust_cache: bool = False, fetch_missing: bool = False) -> WikidataEntity | None:
    """
    This only supports QIDs, if we want to support PIDs we need to use different endpoints
    By default this will only use the cache (unless it is expired).
    This is to avoid overwhelming Wikidata servers with requests from every visit to an author page.
    bust_cache must be set to True if you want to fetch new items from Wikidata.
    # TODO: After bulk data imports we should set fetch_missing to true (or remove it).
    """
    if bust_cache:
        return _get_from_web(qid)

    if entity := _get_from_cache(qid):
        if _cache_expired(entity):
            return _get_from_web(qid)
        return entity
    elif fetch_missing:
        return _get_from_web(qid)

    return None


def _get_from_web(id: str) -> WikidataEntity | None:
    headers = {"User-Agent": WIKIDATA_USER_AGENT}
    try:
        with server_timing.timed("wikidata") as call:
            # Merged items redirect to the item they were merged into.
            response = httpx2.get(f"{WIKIDATA_API_URL}{id}", headers=headers, timeout=WIKIDATA_TIMEOUT_SECONDS, follow_redirects=True)
            call.failed = response.status_code >= 500
        response.raise_for_status()
        if response.status_code == 200:
            entity = WikidataEntity.from_dict(response=response.json(), updated=datetime.now())
            _add_to_cache(entity)
            return entity
    except (httpx2.HTTPError, ValueError) as err:
        from openlibrary.plugins.openlibrary.sentry import sentry

        if sentry and sentry.enabled:
            sentry.capture_exception(err)

        logger.error(f"Wikidata request failed, id: {id}: {err}")

    return None
    # Responses documented here https://doc.wikimedia.org/Wikibase/master/js/rest-api/


def _get_from_cache_by_ids(ids: list[str]) -> list[WikidataEntity]:
    response = list(
        db.get_db().query(
            "select * from wikidata where id IN ($ids)",
            vars={"ids": ids},
        )
    )
    return [WikidataEntity.from_dict(response=r.data, updated=r.updated) for r in response]


def _get_from_cache(id: str) -> WikidataEntity | None:
    """
    The cache is OpenLibrary's Postgres instead of calling the Wikidata API
    """
    if result := _get_from_cache_by_ids([id]):
        return result[0]
    return None


def _add_to_cache(entity: WikidataEntity) -> None:
    oldb = db.get_db()
    json_data = entity.to_wikidata_api_json_format()

    oldb.query(
        """
        INSERT INTO wikidata (id, data, updated)
        VALUES ($id, $data, $updated)
        ON CONFLICT (id) DO UPDATE SET
            data = EXCLUDED.data,
            updated = EXCLUDED.updated
        """,
        vars={"id": entity.id, "data": json_data, "updated": entity._updated},
    )

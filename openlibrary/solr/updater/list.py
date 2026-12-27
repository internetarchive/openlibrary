import logging
import re
from collections import defaultdict
from functools import cached_property
from typing import TYPE_CHECKING, cast

import httpx2

from openlibrary.plugins.openlibrary.lists import (
    SeedType,
    seed_key_to_seed_type,
)
from openlibrary.solr.solr_types import SolrDocument
from openlibrary.solr.updater.abstract import AbstractSolrBuilder, AbstractSolrUpdater
from openlibrary.solr.utils import SolrUpdateRequest, get_solr_base_url
from openlibrary.utils import normalize_subject_name

if TYPE_CHECKING:
    from openlibrary.core.models import SubjectType

logger = logging.getLogger("openlibrary.solr")


class ListSolrUpdater(AbstractSolrUpdater):
    key_prefix = "/lists/"
    thing_type = "/type/list"

    def key_test(self, key: str) -> bool:
        return bool(re.match(r"^(/people/[^/]+)?/(lists|series)/[^/]+$", key))

    async def update_key(self, list: dict) -> tuple[SolrUpdateRequest, list[str]]:
        seeds = ListSolrBuilder(list).seed
        lst = ListSolrBuilder(list, await fetch_seeds_facets(seeds))
        doc = lst.build()
        return SolrUpdateRequest(adds=[doc]), []


async def fetch_seeds_facets(seeds: list[str]):
    base_url = get_solr_base_url() + "/select"
    facet_fields: list[SubjectType] = ["subject", "time", "person", "place"]

    seeds_by_type: defaultdict[SeedType, list] = defaultdict(list)
    for seed in seeds:
        try:
            seeds_by_type[seed_key_to_seed_type(seed)].append(seed)
        except ValueError:
            # seed_key_to_seed_type throws for unrecognized seed key types
            logger.warning(f"Unrecognized seed key type for seed {seed}")
            continue

    query: list[str] = []
    for seed_type, seed_values in seeds_by_type.items():
        match seed_type:
            case "edition" | "author":
                edition_olids = " OR ".join(key.split("/")[-1] for key in seed_values)
                query.append(f"edition_key:( {edition_olids} )")
            case "work":
                seed_keys = " OR ".join(f'"{key}"' for key in seed_values)
                query.append(f"key:( {seed_keys} )")
            case "subject":
                pass
            case _:
                raise NotImplementedError(f"Unknown seed type {seed_type}")

    async with httpx2.AsyncClient() as client:
        response = await client.post(
            base_url,
            timeout=30,
            data={
                "wt": "json",
                "json.nl": "arrarr",
                "q": " OR ".join(query),
                "fq": "type:work",
                "rows": 0,
                "facet": "true",
                "facet.mincount": 1,
                "facet.limit": 50,
                "facet.field": [f"{field}_facet" for field in facet_fields],
            },
        )
        return response.json()


class ListSolrBuilder(AbstractSolrBuilder):
    def __init__(self, list: dict, solr_reply: dict | None = None):
        self._list = list
        self._solr_reply = solr_reply

    def build(self, exclude: list[str] | None = None) -> SolrDocument:
        doc = cast(dict, super().build(exclude=exclude))
        doc |= self.build_subjects()
        return cast(SolrDocument, doc)

    def build_subjects(self) -> dict:
        if not self._solr_reply:
            return {}

        doc: dict = {}
        for facet, counts in self._solr_reply["facet_counts"]["facet_fields"].items():
            subject_type = cast("SubjectType", facet.split("_")[0])
            subjects = [s for s, count in counts]
            doc |= {
                subject_type: subjects,
                f"{subject_type}_facet": subjects,
                f"{subject_type}_key": [normalize_subject_name(s) for s in subjects],
            }
        return doc

    @property
    def key(self) -> str:
        return self._list["key"]

    @property
    def type(self) -> str:
        list_key = self._list["key"]
        if list_key.startswith("/series/"):
            return "series"
        else:
            return "list"

    @property
    def list_type(self) -> str:
        list_key = self._list["key"]
        if list_key.startswith("/series/"):
            return "series"
        elif list_key.startswith("/people/"):
            return "user_list"
        else:
            return "community_list"

    @property
    def name(self) -> str | None:
        return self._list.get("name")

    @cached_property
    def seed(self) -> list[str]:
        return [((seed.get("key") or seed["thing"]["key"]) if isinstance(seed, dict) else seed) for seed in self._list.get("seeds", [])]

    @property
    def last_modified(self) -> str:
        # Solr expects UTC ISO 8601 with 'Z' suffix, e.g. 2024-12-09T12:57:14.074200Z
        return self._list["last_modified"]["value"] + "Z"

    @property
    def seed_count(self) -> int:
        return len(self.seed)

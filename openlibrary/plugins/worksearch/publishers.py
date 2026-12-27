"""Publisher pages"""

from dataclasses import dataclass
from typing import override

from . import search, subjects


@dataclass
class PublisherEngine(subjects.SubjectEngine):
    name: str = "publisher"
    key: str = "publishers"
    prefix: str = "/publishers/"
    facet: str = "publisher_facet"
    facet_key: str = "publisher_facet"

    @override
    def normalize_key(self, key):
        return key

    def get_ebook_count(self, name, value, publish_year):
        # Query solr for this publish_year and publish_year combination and read the has_fulltext=true facet
        solr = search.get_solr()
        q = {"publisher_facet": value}

        if isinstance(publish_year, list):
            q["publish_year"] = tuple(publish_year)  # range
        elif publish_year:
            q["publish_year"] = publish_year

        result = solr.select(q, facets=["has_fulltext"], rows=0)
        counts = {v.value: v.count for v in result["facets"]["has_fulltext"]}
        return counts.get("true")


def setup():
    subjects.SUBJECTS.append(PublisherEngine())

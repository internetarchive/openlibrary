"""The JSON of stored things, as ``infobase_async`` returns it, for code that reads it without the ``Thing`` classes.

Only what is stored: a property computed by a ``Thing`` class, like ``User.name``, isn't here. ``cast`` to one of these
where a document is loaded, and mypy checks every field read from it.
"""

from typing import NotRequired, TypedDict

from openlibrary.core.models import ListSeedMetadata, ThingKey, ThingReferenceDict


class StoredValue(TypedDict):
    """A ``/type/text`` or ``/type/datetime``."""

    type: str
    value: str


class StoredThing(TypedDict):
    key: ThingKey
    type: ThingReferenceDict
    last_modified: StoredValue


class StoredUser(StoredThing):
    displayname: NotRequired[str]


class StoredAnnotatedSeed(ListSeedMetadata):
    thing: ThingReferenceDict


class StoredList(StoredThing):
    """A list, or a series, which has no ``seeds``: its works refer to it."""

    name: NotRequired[str]
    description: NotRequired[str | StoredValue]
    cover: NotRequired[int]
    seeds: NotRequired[list[ThingReferenceDict | StoredAnnotatedSeed | str]]


class StoredSeriesEdge(ListSeedMetadata):
    series: ThingReferenceDict


class StoredSeed(StoredThing):
    """What a list can hold, other than subjects: a work, edition or author."""

    covers: NotRequired[list[int | None]]  # works and editions; -1 for a removed cover
    photos: NotRequired[list[int | None]]  # authors
    series: NotRequired[list[StoredSeriesEdge]]  # works; an edition's are strings

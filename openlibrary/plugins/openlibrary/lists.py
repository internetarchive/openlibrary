"""Lists implementation."""

import json
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Literal, cast
from urllib.parse import parse_qs

import web
from markupsafe import escape
from pydantic import BaseModel
from starlette.datastructures import URL

import openlibrary.core.helpers as h
from infogami.infobase import client, common
from infogami.utils import delegate
from infogami.utils.app import find_mode
from infogami.utils.view import public, query_param, render_template, require_login, safeint
from openlibrary.accounts import get_current_user
from openlibrary.core import cache, formats
from openlibrary.core.jinja import render_jinja_template
from openlibrary.core.lending import get_availabilities
from openlibrary.core.lists.model import (
    AnnotatedSeedDict,
    List,
    SeedSubjectString,
    Series,
    ThingReferenceDict,
)
from openlibrary.core.lists.model import Seed as ListSeed
from openlibrary.core.models import (
    Thing,
    ThingKey,
    Work,
    WorkSeriesEdgeDB,
    update_list_seed_metadata,
)
from openlibrary.coverstore.code import render_list_preview_image
from openlibrary.i18n import gettext as _
from openlibrary.plugins.openlibrary.lists_landing import landing_context
from openlibrary.plugins.upstream import spamcheck, utils
from openlibrary.plugins.upstream.account import MyBooksTemplate
from openlibrary.plugins.upstream.addbook import safe_seeother
from openlibrary.plugins.worksearch import subjects
from openlibrary.plugins.worksearch.code import get_solr_works
from openlibrary.utils import olid_to_key
from openlibrary.utils.request_context import site

# One pattern for every seed type: delegate keys its `pages` registry by the raw
# regex text, so both handlers below must register the identical string.
SEED_LISTS_PATH = r"(/(?:people|books|works|authors|subjects)/[^/]+)/lists"


def subject_key_to_seed(key: subjects.SubjectPseudoKey) -> SeedSubjectString:
    name_part = key.split("/")[-1].replace(",", "_").replace("__", "_")
    if name_part.split(":")[0] in ("place", "person", "time"):
        return name_part
    else:
        return "subject:" + name_part


def is_seed_subject_string(seed: str) -> bool:
    subject_type = seed.split(":", maxsplit=1)[0]
    return subject_type in ("subject", "place", "person", "time")


def is_empty_annotated_seed(seed: AnnotatedSeedDict) -> bool:
    """
    An empty seed can be represented as a simple SeedDict
    """
    return not seed.get("notes") and not seed.get("position")


Seed = ThingReferenceDict | SeedSubjectString | AnnotatedSeedDict
"""
The JSON-friendly seed representation (as opposed to `openlibrary.core.lists.model.Seed`).
Can either a thing reference, a subject key, or an annotated seed.
"""
SeedInput = ThingReferenceDict | AnnotatedSeedDict | str | list[Seed] | tuple[Seed, ...] | None


@dataclass
class ListRecord:
    key: str | None = None
    name: str = ""
    description: str = ""
    seeds: list[Seed] = field(default_factory=list)
    comment_: str = ""

    @staticmethod
    def _flatten_seeds(
        seeds: SeedInput,
    ):
        if seeds is None:
            return
        if isinstance(seeds, (list, tuple)):
            for seed in seeds:
                yield from ListRecord._flatten_seeds(seed)
            return
        if isinstance(seeds, str):
            for seed in seeds.split(","):
                stripped = seed.strip()
                if stripped:
                    yield stripped
            return
        yield seeds

    @staticmethod
    def normalize_input_seed(
        seed: ThingReferenceDict | AnnotatedSeedDict | str,
    ) -> Seed:
        if isinstance(seed, str):
            if not seed.strip():
                raise ValueError("Seed key cannot be empty")
            if seed.startswith("/subjects/"):
                return subject_key_to_seed(seed)
            elif seed.startswith("/"):
                return {"key": seed}
            elif is_seed_subject_string(seed):
                return seed
            else:
                return {"key": olid_to_key(seed)}
        elif "thing" in seed:
            annotated_seed = cast(AnnotatedSeedDict, seed)  # Appease mypy

            # Validate that the key is not empty
            if not annotated_seed["thing"]["key"].strip():
                raise ValueError("Seed key cannot be empty")

            if is_empty_annotated_seed(annotated_seed):
                return ListRecord.normalize_input_seed(annotated_seed["thing"])
            elif annotated_seed["thing"]["key"].startswith("/subjects/"):
                return subject_key_to_seed(annotated_seed["thing"]["key"])
            else:
                return annotated_seed
        elif "key" in seed:
            # Validate that the key is not empty
            if not seed["key"].strip():
                raise ValueError("Seed key cannot be empty")

            if seed["key"].startswith("/subjects/"):
                thing_ref = cast(ThingReferenceDict, seed)  # Appease mypy
                return subject_key_to_seed(thing_ref["key"])
            else:
                return seed
        else:
            raise ValueError("Invalid seed")

    def get_annotated_seeds(self) -> Generator[AnnotatedSeedDict]:
        for seed in self.seeds:
            if isinstance(seed, dict):
                if "thing" in seed:
                    annotated_seed_dict = cast(AnnotatedSeedDict, seed)  # Appease mypy
                    yield annotated_seed_dict
                else:
                    yield {"thing": seed}
            else:
                yield {"thing": {"key": seed}}

    @staticmethod
    def from_input():
        DEFAULTS = {
            "key": None,
            "name": "",
            "description": "",
            "seeds": [],
        }
        if data := web.data():
            # If the requests has data, parse it and use it to populate the list
            if getattr(web.ctx, "env", {}).get("CONTENT_TYPE") == "application/json":
                i = {} | DEFAULTS | json.loads(data)
            else:
                form_data = {
                    # By default all the values are lists
                    k: v[0]
                    for k, v in parse_qs(bytes.decode(data)).items()
                }
                i = {} | DEFAULTS | utils.unflatten(form_data)
        else:
            # Otherwise read from the query string
            i = utils.unflatten(web.input(**DEFAULTS))

        normalized_seeds = [
            ListRecord.normalize_input_seed(seed)
            for seed in ListRecord._flatten_seeds(i["seeds"])
        ]
        normalized_seeds = [
            seed
            for seed in normalized_seeds
            if seed and (isinstance(seed, str) or seed.get("key") or seed.get("thing"))
        ]
        normalized_seeds = [seed for seed in normalized_seeds if seed and (isinstance(seed, str) or seed.get("key") or seed.get("thing"))]
        return ListRecord(
            key=i["key"],
            name=i["name"],
            description=i["description"],
            seeds=normalized_seeds,
        )

    def to_thing_json(self):
        return {
            "key": self.key,
            "type": {"key": ("/type/series" if (self.key and "/series/" in self.key) else "/type/list")},
            "name": self.name,
            "description": self.description,
            "seeds": self.seeds,
        }


class SpamListError(ValueError):
    """Raised when a list is detected as spam."""


class lists_home(delegate.page):
    path = "/lists"

    def GET(self):
        delegate.context.setdefault("cssfile", "lists-home")
        delegate.context.setdefault("bodyclass", []).append("full-width")
        body = render_jinja_template("lists/home.html.jinja", **landing_context(get_current_user()))
        # web.py's layout reads the title off the result, already escaped, as from Templetor's $var.
        return web.template.TemplateResult(__body__=body, title=escape(_("Lists")))


SeedType = Literal["subject", "author", "work", "edition"]


def seed_key_to_seed_type(key: str) -> SeedType:
    if not key:
        raise ValueError("Seed key cannot be empty")

    if "/" not in key:
        # E.g. "subject:foo" or "place:bar"
        return "subject"

    match key.split("/")[1]:
        case "subjects":
            return "subject"
        case "authors":
            return "author"
        case "works":
            return "work"
        case "books":
            return "edition"
        case _:
            raise ValueError(f"Invalid seed key: {key}")


@public
def get_list_data(list, seed, include_cover_url=True):
    list_items = []
    for s in list.get_seeds():
        list_items.append(s.key)

    d = web.storage(
        {
            "name": list.name or "",
            "key": list.key,
            "url": list.url(),
            "add_url": list.url("/add"),
            "active": list.has_seed(seed) if seed else False,
            "list_items": list_items,
        }
    )
    if include_cover_url:
        cover = list.get_cover() or list.get_default_cover()

        d["cover_url"] = (cover and cover.url("S")) or "/static/images/icons/avatar_book-sm.png"
        if "None" in d["cover_url"]:
            d["cover_url"] = "/static/images/icons/avatar_book-sm.png"

    d["owner"] = None
    if owner := list.get_owner():
        d["owner"] = web.storage(displayname=owner.displayname or "", key=owner.key)
    return d


def evict_user_lists(user_key: str) -> None:
    """Drop the memoised list keys of a user, so the next read sees a list just made or deleted.

    The infobase edit hook evicts the same entry, but not reliably in every environment.
    """
    cache.memcache_cache.delete("d" + user_key)


@public
def get_user_lists(seed_info):
    user = get_current_user()
    if not user:
        return []
    # The default limit is the memcached path; the list write paths below evict it.
    user_lists = user.get_lists(sort=True)
    seed = seed_info["seed"] if seed_info else None
    return [get_list_data(user_list, seed, include_cover_url=False) for user_list in user_lists]


def _seed_identifier(seed: Seed) -> str | None:
    if isinstance(seed, str):
        return seed
    if isinstance(seed, dict):
        if "thing" in seed:
            annotated_seed = cast(AnnotatedSeedDict, seed)
            return annotated_seed["thing"]["key"]
        thing_ref = cast(ThingReferenceDict, seed)
        return thing_ref["key"]
    return None


def _list_record_with_added_seeds(lst: List, seeds: SeedInput) -> ListRecord:
    existing_seed_json = [seed.to_json() for seed in lst.get_seeds()]
    existing_identifiers = {
        ident
        for seed in existing_seed_json
        if (ident := _seed_identifier(seed))
    }

    combined_seeds: list[Seed] = list(existing_seed_json)
    for seed in ListRecord._flatten_seeds(seeds):
        normalized_seed = ListRecord.normalize_input_seed(seed)
        identifier = _seed_identifier(normalized_seed)
        if identifier and identifier not in existing_identifiers:
            combined_seeds.append(normalized_seed)
            existing_identifiers.add(identifier)

    return ListRecord(
        key=lst.key,
        name=lst.name or "",
        description=lst.description or "",
        seeds=combined_seeds,
        comment_=getattr(lst, "comment_", ""),
    )


class account_user_lists(delegate.page):
    path = r"/account/lists/user_lists"
    encoding = "json"
    content_type = "application/json"

    def GET(self):
        if not get_current_user():
            raise web.HTTPError(
                "401 Unauthorized",
                data=json.dumps({"message": "Authentication required."}),
                headers={"Content-Type": self.content_type},
            )

        user_lists = get_user_lists(None)
        serializable_lists = []
        for user_list in user_lists:
            entry = dict(user_list)
            if owner := entry.get("owner"):
                entry["owner"] = dict(owner)
            serializable_lists.append(entry)

        web.header("Content-Type", self.content_type)
        return delegate.RawText(json.dumps({"lists": serializable_lists}))


@public
def convert_list(list):
    _site = site.get()
    data = _site._load(list)
    newList = List(_site, list, data)
    return newList


class lists(delegate.page):
    """Controller for displaying lists of a seed or lists of a person."""

    path = SEED_LISTS_PATH

    def GET(self, path):
        # If logged in patron is viewing their lists page, use MyBooksTemplate
        if path.startswith("/people/"):
            username = path.split("/")[-1]

            mb = MyBooksTemplate(username, "lists")
            if not mb.user:
                raise web.notfound()

            template = render_template("lists/lists.html", mb.user, mb.user.get_lists(), show_header=False)
            return mb.render(
                template=template,
                header_title=_("Lists (%(count)d)", count=len(mb.lists)),
            )
        else:
            doc = self.get_doc(path)
            if not doc:
                raise web.notfound()

            lists = doc.get_lists()
            return render_template("lists/lists.html", doc, lists, show_header=True)

    def get_doc(self, key):
        if key.startswith("/subjects/"):
            s = subjects.get_subject(key, request_label="SUBJECT_LISTS")
            if s.work_count > 0:
                return s
            else:
                return None
        else:
            return site.get().get(key)


class lists_edit(delegate.page):
    path = r"(/people/[^/]+)?/(lists|series)/(OL\d+L)/edit"

    def GET(self, user_key: str | None, list_type_plural: Literal["lists", "series"], list_id: str):  # type: ignore[override]
        list_type = "list" if list_type_plural == "lists" else "series"
        if user_key and list_type == "series":
            # Not allowed to have user-specific series
            return web.badrequest("Invalid URL.")

        key = (user_key or "") + f"/{list_type_plural}/{list_id}"
        if not site.get().can_write(key):
            return render_template(
                "permission_denied",
                web.ctx.fullpath,
                f"Permission denied to edit {key}.",
            )

        lst = cast(List | None, site.get().get(key))
        if lst is None:
            raise web.notfound()

        if list_type == "list":
            i = web.input(seeds=None)
            if seeds_param := i.get("seeds"):
                list_record = _list_record_with_added_seeds(lst, seeds_param)
                return render_template("type/list/edit", list_record, list_type=list_type, new=False)

        return render_template("type/list/edit", lst, list_type=list_type, new=False)

    def POST(self, user_key: str | None, list_type_plural: Literal["lists", "series"], list_id: str | None):  # type: ignore[override]
        list_key = (user_key or "") + f"/{list_type_plural}/{list_id or ''}"

        if not site.get().can_write(list_key):
            return render_template(
                "permission_denied",
                web.ctx.fullpath,
                f"Permission denied to edit {list_key}.",
            )

        list_record = ListRecord.from_input()
        if not list_record.name:
            raise web.badrequest("A list name is required.")

        # Block spam lists at creation time (issue #11905)
        if spamcheck.is_spam(list_record.to_thing_json()):
            return render_template("message.html", "Oops", "Something went wrong. Please try again later.")

        # Creating a new list
        if not list_id:
            list_num = site.get().seq.next_value("list")
            list_key += f"OL{list_num}L"
            list_record.key = list_key

        thing_json = list_record.to_thing_json()

        records_to_save = [thing_json]
        if list_type_plural == "series":
            # Don't save seeds on this record
            thing_json["seeds"] = []

            # Edit the works to add series edges
            work_key_to_list_seed = {seed["thing"]["key"]: seed for seed in list_record.get_annotated_seeds()}

            works_to_remove: set[str] = set()
            if list_id:
                old_series = cast(Series, site.get().get(list_key))
                works_to_remove = {seed.key for seed in old_series.get_seeds() if seed.key not in work_key_to_list_seed}

            works = cast(
                list[Work],
                site.get().get_many(list(work_key_to_list_seed) + list(works_to_remove)),
            )
            for work in works:
                if work.key in works_to_remove:
                    # Remove the series edge from the work
                    work.remove_series_edge(list_key)
                else:
                    list_seed = work_key_to_list_seed[work.key]
                    work_series_edge = work.find_series_edge(list_key)
                    already_has_series = bool(work_series_edge)

                    if not work_series_edge:
                        # Note: The type is actually WorkSeriesEdgeDict, but internally inside infogami
                        # these behave sort of the same, since a full `Thing` object is replaced with
                        # a ThingReference (eg `{'key': '/works/OL123W'}`) when saved to the DB.
                        work_series_edge = cast(WorkSeriesEdgeDB, {"series": {"key": list_key}})

                    # Update the edge with any metadata from the list seed
                    update_list_seed_metadata(work_series_edge, list_seed)

                    if not already_has_series:
                        if not work.series:
                            work.series = []

                        work.series.append(work_series_edge)

                # Cast is needed since the infogami code isn't typed yet
                records_to_save.append(cast(dict, work.dict()))

        action = "create-series" if list_type_plural == "series" else "create-list"
        site.get().save_many(
            records_to_save,
            action=action,
            comment=web.input(_comment="")._comment or None,
        )

        # If content type json, return json response
        if getattr(web.ctx, "env", {}).get("CONTENT_TYPE") == "application/json":
            return delegate.RawText(json.dumps({"key": list_key}))
        else:
            return safe_seeother(list_key)


class lists_add_account(delegate.page):
    path = r"/account/lists/add"

    @require_login
    def GET(self):
        return web.seeother(f"{get_current_user().key}/lists/add{web.ctx.query}")

    @require_login
    def POST(self):
        list_record = ListRecord.from_input()
        return render_template(
            "type/list/edit",
            list_record,
            new=True,
            action=f"{get_current_user().key}/lists/add",
        )


class lists_add(delegate.page):
    path = r"(/people/[^/]+)?/(lists|series)(?:/(OL\d+L)(?:/[^/]+)?)?/add"

    def _get_list_or_permission_error(self, user_key: str | None, list_type_plural: Literal["lists", "series"], list_id: str):
        if list_type_plural != "lists":
            return None, web.badrequest("Invalid URL.")

        list_key = (user_key or "") + f"/{list_type_plural}/{list_id}"
        lst = cast(List | None, site.get().get(list_key))
        if lst is None or lst.type.key != "/type/list":
            raise web.notfound()

        if not site.get().can_write(list_key):
            return None, render_template(
                "permission_denied",
                web.ctx.fullpath,
                f"Permission denied to edit {list_key}.",
            )

        return lst, None

    def GET(self, user_key: str | None, list_type_plural: Literal["lists", "series"], list_id: str | None = None):  # type: ignore[override]
        list_type = "list" if list_type_plural == "lists" else "series"

        if list_id:
            i = web.input(seeds=None)
            lst, permission_error = self._get_list_or_permission_error(user_key, list_type_plural, list_id)
            if permission_error:
                return permission_error

            return render_template(
                "type/list/edit",
                _list_record_with_added_seeds(lst, i.get("seeds")),
                list_type=list_type,
                new=False,
                action=lst.url("/edit"),
            )

        if list_type == "series" and user_key:
            # Not allowed to have user-specific series
            return web.badrequest("Invalid URL.")

        if user_key and not site.get().can_write(user_key):
            return render_template(
                "permission_denied",
                web.ctx.fullpath,
                f"Permission denied to edit {user_key}.",
            )

        list_record = ListRecord.from_input()
        return render_template(
            "type/list/edit",
            list_record,
            list_type=list_type,
            new=True,
            community=list_type == "list" and not user_key,
        )

    def POST(self, user_key: str | None, list_type_plural: Literal["lists", "series"], list_id: str | None = None):  # type: ignore[override]
        list_type = "list" if list_type_plural == "lists" else "series"
        if list_id:
            lst, permission_error = self._get_list_or_permission_error(user_key, list_type_plural, list_id)
            if permission_error:
                return permission_error

            return render_template(
                "type/list/edit",
                _list_record_with_added_seeds(lst, ListRecord.from_input().seeds),
                list_type=list_type,
                new=False,
                action=lst.url("/edit"),
            )

        return lists_edit().POST(user_key, list_type_plural, None)


class lists_delete:
    """Legacy helper for the FastAPI list delete endpoints.

    POST /people/{username}/lists/{list_id}/delete.json is served by FastAPI
    (openlibrary/fastapi/lists.py) and reuses this helper.
    """

    @staticmethod
    def process_delete(doc, key: str):
        # Deletes list preview from memcache, if it exists
        cache_key = "core.patron_lists.%s" % web.safestr(doc.key)
        cache.memcache_cache.delete(cache_key)

        delete_doc = {"key": key, "type": {"key": "/type/delete"}}
        site.get().save(delete_doc, action="delete-list", comment="Deleted list.")
        if key.startswith("/people/"):
            evict_user_lists(key.rsplit("/lists/", 1)[0])


def build_pagination_links(
    page_url: URL,
    total: int,
    count: int,
    offset: int,
    limit: int,
) -> dict[str, str]:
    """Build pagination links (next and prev) for list endpoints.

    Args:
        page_url: The page URL used as the base for constructing next/prev links.
        total: Total number of items available.
        count: Number of items returned in the current page.
        offset: Current pagination offset.
        limit: Page size.

    Returns:
        Dict with optional "next" and "prev" keys containing paginated URLs.
    """
    links: dict[str, str] = {}

    if offset + count < total:
        next_offset = offset + limit
        links["next"] = _pagination_url(page_url, limit=limit, offset=next_offset)

    if offset:
        prev_offset = max(0, offset - limit)
        links["prev"] = _pagination_url(page_url, limit=limit, offset=prev_offset)

    return links


class lists_json:
    """Legacy helper for the FastAPI lists.json endpoints.

    GET and POST */lists.json are served by FastAPI (openlibrary/fastapi/lists.py)
    and reuse these helpers.
    """

    @staticmethod
    def get_lists_data(
        path,
        limit: int = 50,
        offset: int = 0,
        query_path: str | None = None,
    ) -> dict | None:
        if path.startswith("/subjects/"):
            doc = subjects.get_subject(path, request_label="SUBJECT_LISTS")
        else:
            doc = site.get().get(path)

        if not doc:
            return None

        lists = doc.get_lists(limit=limit, offset=offset)
        size = len(lists)

        if offset or len(lists) == limit:
            # There could be more lists than len(lists)
            size = len(doc.get_lists(limit=1000))

        links = {"self": path}
        page_url = URL(query_path or f"{path}/lists")
        links.update(
            build_pagination_links(
                page_url,
                size,
                len(lists),
                offset,
                limit,
            )
        )

        return {
            "links": links,
            "size": size,
            "entries": [lst.preview() for lst in lists],
        }

    @staticmethod
    def process_new_list(user, data, site):
        seeds = lists_json.process_seeds(data.get("seeds", []))

        lst = user.new_list(
            name=data.get("name", ""),
            description=data.get("description", ""),
            tags=data.get("tags", []),
            seeds=seeds,
        )

        if spamcheck.is_spam(lst):
            raise SpamListError

        result = site.save(
            lst.dict(),
            comment="Created new list.",
            action="create-list",
            data={"list": {"key": lst.key}, "seeds": seeds},
        )
        evict_user_lists(user.key)
        return result

    @staticmethod
    def process_seeds(
        seeds: ThingReferenceDict | subjects.SubjectPseudoKey | ThingKey,
    ) -> list[Seed]:
        return [ListRecord.normalize_input_seed(seed) for seed in seeds]


class lists_yaml(delegate.page):
    path = SEED_LISTS_PATH
    encoding = "yml"
    content_type = "text/yaml"

    def GET(self, path):
        i = web.input(offset=0, limit=50)
        offset = max(h.safeint(i.offset, 0), 0)
        limit = min(h.safeint(i.limit, 50), 100)

        lists = lists_json.get_lists_data(
            path,
            limit=limit,
            offset=offset,
            query_path=web.ctx.path,
        )
        if lists is None:
            raise web.notfound()
        return delegate.RawText(formats.dump(lists, self.encoding))


def get_list(key: str, raw: bool = False) -> dict | None:
    lst = site.get().get(key)

    if not lst:
        return None

    # Check for delete type before accessing properties that return Nothing
    if lst.type.key == "/type/delete":
        return None

    if raw:
        return lst.dict()
    return {
        "links": {
            "self": lst.key,
            "seeds": lst.key + "/seeds",
            **(
                {
                    "subjects": lst.key + "/subjects",
                    "editions": lst.key + "/editions",
                }
                if not lst.key.startswith("/series/")
                else {}
            ),
        },
        "name": lst.name or None,
        "type": {"key": lst.key},
        "description": ((lst.description and str(lst.description)) or None),
        "seed_count": lst.seed_count,
        "meta": {
            "revision": lst.revision,
            "created": lst.created.isoformat(),
            "last_modified": lst.last_modified.isoformat(),
        },
    }


LIST_VIEW_PAGE_SIZE = 50


@dataclass
class ResolvedListItem:
    """A resolved list/series seed, ready for the template to render."""

    seed: ListSeed
    doc: dict | Thing | None
    availability: dict | None


def _resolve_list_view_items(seeds: list[ListSeed]) -> list[ResolvedListItem]:
    """Batch-resolve a page of list/series seeds into renderable items.

    Solr work docs carry an `editions` block, and get_availabilities keys
    its result by whichever doc it is handed - so for a work seed we prefer
    its first Solr edition (the edition's ocaid is authoritative) and fall
    back to the work doc or the seed's own document.
    """
    if not seeds:
        return []

    solr_works = get_solr_works({s.key for s in seeds if s.type == "work"}, editions=True, request_label="LIST_SEEDS")
    first_edition = {key: work_doc["editions"]["docs"][0] for key, work_doc in solr_works.items() if work_doc and work_doc.get("editions", {}).get("docs")}

    def doc_for(seed: ListSeed) -> dict | Thing | None:
        return solr_works.get(seed.key) or seed.document

    availabilities = get_availabilities([d for d in (first_edition.get(s.key) or doc_for(s) for s in seeds if s.type in ("edition", "work")) if d])

    items = []
    for seed in seeds:
        if seed.type not in ("edition", "work"):
            items.append(ResolvedListItem(seed=seed, doc=None, availability=None))
            continue
        doc = doc_for(seed)
        av_doc = first_edition.get(seed.key) or doc
        availability = availabilities.get(av_doc["key"]) if av_doc else None
        items.append(ResolvedListItem(seed=seed, doc=doc, availability=availability))
    return items


def sort_list_seeds(seeds: list[ListSeed], sort: str | None) -> list[ListSeed]:
    """Reorder list seeds for display; unknown sorts preserve list order."""
    if sort == "added":
        return seeds[::-1]
    if sort == "title":
        books = [seed for seed in seeds if seed.type in ("work", "edition")]
        others = [seed for seed in seeds if seed.type not in ("work", "edition")]
        # str(): legacy records can hold a non-string title.
        return sorted(books, key=lambda seed: utils.strip_accents(str(seed.title)).casefold()) + others
    if sort == "last_modified":
        return h.safesort(seeds, reverse=True, key=lambda seed: seed.last_update)
    return seeds


class list_view(delegate.page):
    """HTML view for a single list or series page.

    Shares list_view_yaml's `path` below so both encodings coexist on the
    same route (infogami keys page registrations by (path, encoding)); this
    is the plain-HTML sibling, registered with no `encoding` (defaults to
    None).
    """

    path = r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)"

    def GET(self, key):
        if web.ctx.encoding:
            raise web.HTTPError("406 Not Acceptable", {})

        i = web.input(v=None, m=None)
        m = i.get("m")
        if m and m != "view":
            # Registering this page shadows Infogami's mode dispatch
            # (find_mode is only consulted when no page matches the path).
            # Hand non-view modes back to the mode machinery so ?m=history,
            # ?m=edit, ?m=diff, etc. keep their pre-existing behavior.
            cls, args = find_mode()
            if cls is not None:
                return cls().GET(*args)
            raise web.seeother(web.changequery(m=None))

        if i.v is not None and safeint(i.v, None) is None:
            raise web.seeother(web.changequery(v=None))

        lst = site.get().get(key, i.v)
        if lst is None:
            raise web.notfound()
        if lst.type.key == "/type/delete":
            web.ctx.status = "404 Not Found"
            return render_template("type/delete/view", lst)
        if lst.type.key == "/type/redirect" and lst.location and not lst.location.startswith("http://") and not lst.location.startswith("://"):
            web.redirect(lst.location)

        page = safeint(query_param("page"), 1) - 1
        # A series always stays in volume order.
        sort = None if lst.type.key == "/type/series" else query_param("sort", None)
        page_size = LIST_VIEW_PAGE_SIZE

        seeds = sort_list_seeds(lst.get_seeds(resolve_redirects=True), sort)
        page_seeds = seeds[page * page_size : page * page_size + page_size]
        items = _resolve_list_view_items(page_seeds)

        return render_template("type/list/view", lst, items, page, page_size, sort)


class list_view_yaml(delegate.page):
    path = r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)"
    encoding = "yml"
    content_type = "text/yaml"

    def GET(self, key):
        i = web.input()
        raw = i.get("_raw") == "true"
        lst = get_list(key, raw=raw)
        if not lst or lst["type"]["key"] == "/type/delete":
            raise web.notfound()
        web.header("Content-Type", self.content_type)
        return delegate.RawText(formats.dump(lst, self.encoding))


def get_list_seeds(key):
    if lst := site.get().get(key):
        seeds = [seed.dict() for seed in lst.get_seeds()]
        return {
            "links": {"self": key + "/seeds", "list": key},
            "size": len(seeds),
            "entries": seeds,
        }


def list_seeds_process_update(lst, data, key):
    # support /subjects/foo and /books/OL1M along with subject:foo and {"key": "/books/OL1M"}.
    for seed in lists_json.process_seeds(data["add"]):
        lst.add_seed(seed)

    for seed in lists_json.process_seeds(data["remove"]):
        lst.remove_seed(seed)

    seeds = []
    for seed in data["add"] + data["remove"]:
        if isinstance(seed, dict):
            seeds.append(seed["key"])
        else:
            seeds.append(seed)

    changeset_data = {
        "list": {"key": key},
        "seeds": seeds,
        "add": data["add"],
        "remove": data["remove"],
    }

    # Distinguish between list and series seed updates for logging/audit purposes.
    action = "edit-series-seeds" if "/series/" in key else "edit-list-seeds"

    return lst._save(comment="Updated list.", action=action, data=changeset_data)


def _pagination_url(url: URL, **kwargs) -> str:
    u = url.include_query_params(**kwargs)
    return f"{u.path}?{u.query}" if u.query else u.path


class ListEditionsLinks(BaseModel):
    self: str
    next: str | None = None
    prev: str | None = None
    list: str | None = None


class ListEditionsModel(BaseModel):
    size: int
    start: int
    end: int
    entries: list[dict]
    links: ListEditionsLinks


class ListSubjectEntry(BaseModel):
    name: str
    count: int
    url: str


class ListSubjectsLinks(BaseModel):
    self: str
    list: str


class ListSubjectsModel(BaseModel):
    subjects: list[ListSubjectEntry]
    places: list[ListSubjectEntry]
    people: list[ListSubjectEntry]
    times: list[ListSubjectEntry]
    links: ListSubjectsLinks


def get_list_editions(
    key: str,
    url: URL,
    offset: int = 0,
    limit: int = 50,
) -> ListEditionsModel | None:
    if not (lst := site.get().get(key)):
        return None

    all_editions = list(lst.get_editions())
    editions = all_editions[offset : offset + limit]

    entries = [e.dict() for e in editions]
    size = len(all_editions)
    end = offset + limit

    links = ListEditionsLinks(
        self=_pagination_url(url),
        next=(_pagination_url(url, limit=limit, offset=end) if offset + len(editions) < size else None),
        prev=(_pagination_url(url, limit=limit, offset=max(0, offset - limit)) if offset else None),
        list=key or None,
    )

    return ListEditionsModel(
        size=size,
        start=offset,
        end=end,
        entries=entries,
        links=links,
    )


class list_editions_yaml(delegate.page):
    path = r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)/editions"
    encoding = "yml"
    content_type = 'text/yaml; charset="utf-8"'

    def GET(self, key):
        i = web.input(limit=50, offset=0)
        limit = h.safeint(i.limit, 50)
        offset = h.safeint(i.offset, 0)
        editions = get_list_editions(
            key,
            url=URL(web.ctx.fullpath),
            offset=offset,
            limit=limit,
        )
        if not editions:
            raise web.notfound()
        return delegate.RawText(formats.dump(editions.dict(), self.encoding), content_type=self.content_type)


def _process_subject(s: dict) -> ListSubjectEntry:
    key = s["key"]
    if key.startswith("subject:"):
        key = "/subjects/" + key.removeprefix("subject:")
    else:
        key = "/subjects/" + key
    return ListSubjectEntry(name=s["name"], count=s["count"], url=key)


def get_list_subjects(key: str, limit: int = 20) -> ListSubjectsModel | None:
    lst = cast(List | None, site.get().get(key))
    if not lst or getattr(getattr(lst, "type", None), "key", None) == "/type/delete":
        return None

    data = lst.get_subjects(limit=limit)
    return ListSubjectsModel(
        subjects=[_process_subject(s) for s in data.get("subjects", [])],
        places=[_process_subject(s) for s in data.get("places", [])],
        people=[_process_subject(s) for s in data.get("people", [])],
        times=[_process_subject(s) for s in data.get("times", [])],
        links=ListSubjectsLinks(self=key + "/subjects", list=key),
    )


class lists_embed(delegate.page):
    path = r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)/embed"

    def GET(self, key):
        doc = site.get().get(key)
        if doc is None or doc.type.key != "/type/list":
            raise web.notfound()
        return render_template("type/list/embed", doc)


class export(delegate.page):
    path = r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)/export"

    def GET(self, key):
        lst = cast(List | None, site.get().get(key))
        if not lst:
            raise web.notfound()

        format = web.input(format="html").format

        if format == "html":
            data = self.get_exports(lst)
            html = render_template(
                "lists/export_as_html",
                lst,
                data["editions"],
                data["works"],
                data["authors"],
            )
            return delegate.RawText(html)
        elif format == "bibtex":
            data = self.get_exports(lst)
            html = render_template(
                "lists/export_as_bibtex",
                lst,
                data["editions"],
                data["works"],
                data["authors"],
            )
            return delegate.RawText(html)
        elif format == "json":
            data = self.get_exports(lst, raw=True)
            web.header("Content-Type", "application/json")
            return delegate.RawText(json.dumps(data))
        elif format == "yaml":
            data = self.get_exports(lst, raw=True)
            web.header("Content-Type", "application/yaml")
            return delegate.RawText(formats.dump_yaml(data))
        else:
            raise web.notfound()

    def get_exports(self, lst: List, raw: bool = False) -> dict[str, list]:
        export_data = lst.get_export_list()
        if "editions" in export_data:
            export_data["editions"] = sorted(
                export_data["editions"],
                key=lambda doc: doc["last_modified"]["value"],
                reverse=True,
            )
        if "works" in export_data:
            export_data["works"] = sorted(
                export_data["works"],
                key=lambda doc: doc["last_modified"]["value"],
                reverse=True,
            )
        if "authors" in export_data:
            export_data["authors"] = sorted(
                export_data["authors"],
                key=lambda doc: doc["last_modified"]["value"],
                reverse=True,
            )

        if not raw:
            if "editions" in export_data:
                export_data["editions"] = [self.make_doc(e) for e in export_data["editions"]]
                lst.preload_authors(export_data["editions"])
            else:
                export_data["editions"] = []
            if "works" in export_data:
                export_data["works"] = [self.make_doc(e) for e in export_data["works"]]
                lst.preload_authors(export_data["works"])
            else:
                export_data["works"] = []
            if "authors" in export_data:
                export_data["authors"] = [self.make_doc(e) for e in export_data["authors"]]
                lst.preload_authors(export_data["authors"])
            else:
                export_data["authors"] = []
        return export_data

    def make_doc(self, rawdata):
        _site = site.get()
        data = _site._process_dict(common.parse_query(rawdata))
        doc = client.create_thing(_site, data["key"], data)
        return doc


class feeds(delegate.page):
    path = r"((?:/people/[^/]+)?/lists/OL\d+L)/feeds/(updates).(atom)"

    def GET(self, key, name, fmt):
        lst = cast(List | None, site.get().get(key))
        if lst is None:
            raise web.notfound()
        text = getattr(self, "GET_" + name + "_" + fmt)(lst)
        return delegate.RawText(text)

    def GET_updates_atom(self, lst):
        web.header("Content-Type", 'application/atom+xml; charset="utf-8"')
        return render_template("lists/feed_updates.xml", lst)


def setup():
    pass


async def get_lists_async(keys: list[str]):
    # Fetches and caches the lists through Solr, rather than through the DB.
    from openlibrary.core.lists.model import List
    from openlibrary.plugins.worksearch.code import run_solr_query_async
    from openlibrary.plugins.worksearch.schemes.lists import ListSearchScheme

    or_query = " OR ".join(f'"{k}"' for k in keys)
    response = await run_solr_query_async(
        param={"q": f"seed:({or_query})"},
        scheme=ListSearchScheme(),
        fields=["key"],
        offset=0,
        rows=20,
        extra_params=[("fq", "seed_count:[2 TO *]")],
        sort="last_modified desc",
        request_label="LIST_CAROUSEL",
    )
    lists = cast(list[List], site.get().get_many([doc["key"] for doc in response.docs]))

    return [get_list_data(lst, None, include_cover_url=False) for lst in lists]


class lists_preview(delegate.page):
    path = r"((?:/people/[^/]+)?/(?:lists|series)/OL\d+L)/preview.png"

    def GET(self, lst_key):
        image_bytes = render_list_preview_image(lst_key)
        web.header("Content-Type", "image/png")
        return delegate.RawText(image_bytes)

"""Merge editions.

The Librarian Merge Queue's edition-merge workflow (#14774). This is the
thinnest ``/books/merge`` prototype that reuses the generic merge engine
(``BasicMergeEngine`` / ``BasicRedirectEngine``) already used by author
merges, rather than standing up a parallel implementation.

A duplicate edition is redirected onto a single master edition; additive
fields (identifiers, source_records, ...) are folded into the master while
its structural fields (``works``, ``type``, ``key``) are preserved.
"""

import web

from infogami.utils import delegate
from infogami.utils.view import render_template
from openlibrary.accounts import get_current_user
from openlibrary.core.edits import CommunityEditsQueue
from openlibrary.plugins.upstream.edits import community_edits_queue, process_merge_request
from openlibrary.plugins.upstream.merge_authors import BasicMergeEngine, BasicRedirectEngine
from openlibrary.utils import uniq
from openlibrary.utils.request_context import site

# Structural fields that identify the master edition and must not be unioned
# with a duplicate's values during a merge.
PRESERVED_MASTER_FIELDS = ("key", "type", "works")


class EditionRedirectEngine(BasicRedirectEngine):
    """Redirect duplicate editions onto a master edition.

    Editions are not referenced by key from other infogami documents (works
    reference authors; editions reference works, not vice versa), and infogami
    resolves ``/type/redirect`` documents transparently on read, so the
    prototype does not rewrite references. Reading-log / list / loan rows that
    point at a redirected edition continue to resolve through the redirect.
    """

    def find_references(self, key):
        return []


class EditionMergeEngine(BasicMergeEngine):
    def merge_docs(self, master, dup):
        # Only merge editions into editions.
        if dup["type"]["key"] != "/type/edition":
            return master
        preserved = {k: master[k] for k in PRESERVED_MASTER_FIELDS if k in master}
        merged = BasicMergeEngine.merge_docs(self, master, dup)
        merged.update(preserved)
        return merged

    def save(self, docs, master, duplicates):
        return site.get().save_many(
            docs,
            comment="merge editions",
            action="merge-editions",
            data={"master": master, "duplicates": list(duplicates)},
        )


def get_edition_merge_engine() -> EditionMergeEngine:
    return EditionMergeEngine(EditionRedirectEngine())


def resolve_edition_merge(master_key: str, duplicate_keys: list[str]) -> tuple[str, list[str]]:
    """Validate a merge request and return (master_key, duplicate_keys).

    The returned duplicates are limited to live ``/type/edition`` records,
    deduped, and never include the master. Raises ``ValueError`` if the master
    is not a live edition or no valid duplicate editions remain, so a crafted
    or stale request can't redirect a non-edition or the master onto itself.
    """
    types = {doc.key: doc.type.key for doc in site.get().get_many([master_key, *duplicate_keys])}
    if types.get(master_key) != "/type/edition":
        raise ValueError(f"{master_key} is not an edition")
    dupes = uniq(k for k in duplicate_keys if k != master_key and types.get(k) == "/type/edition")
    if not dupes:
        raise ValueError("No valid duplicate editions to merge")
    return master_key, dupes


def record_edition_merge(username: str, mrid: int | None, olids: list[str], comment: str | None) -> None:
    """Close an existing edition-merge request, or record an already-merged one."""
    if mrid:
        CommunityEditsQueue.update_request_status_sync(mrid, CommunityEditsQueue.STATUS["MERGED"], username, comment=comment)
        return
    title = community_edits_queue.create_title(CommunityEditsQueue.TYPE["EDITION_MERGE"], olids)
    url = community_edits_queue.create_url(CommunityEditsQueue.TYPE["EDITION_MERGE"], olids, primary=olids[0])
    # unique_url serializes the exists/insert check under an advisory lock, so
    # concurrent merges of the same editions can't mint duplicate MERGED rows.
    CommunityEditsQueue.submit_request_sync(
        url,
        username,
        reviewer=username,
        status=CommunityEditsQueue.STATUS["MERGED"],
        title=title,
        comment=comment,
        mr_type=CommunityEditsQueue.TYPE["EDITION_MERGE"],
        unique_url=True,
    )


class merge_editions(delegate.page):
    path = "/books/merge"

    def is_enabled(self):
        user = site.get().get_user()
        return user and user.is_librarian_or_higher()

    def filter_editions(self, keys: list[str]) -> list[str]:
        """Keep only keys that still resolve to a live ``/type/edition``."""
        docs = site.get().get_many(["/books/" + k for k in keys])
        types = {doc.key: doc.type.key for doc in docs}
        return [k for k in keys if types.get("/books/" + k) == "/type/edition"]

    def GET(self):
        i = web.input(records="", mrid=None, primary=None)

        user = get_current_user()
        if user is None:
            raise web.unauthorized()
        if not user.is_librarian_or_higher():
            raise web.forbidden()

        keys = uniq(k for k in i.records.strip(",").split(",") if k)
        keys = self.filter_editions(keys)
        keys = sorted(keys, key=lambda key: int(key[2:-1]))

        can_merge = bool(user.is_super_librarian_or_higher())
        return render_template(
            "merge/editions",
            keys,
            mrid=i.mrid,
            primary=i.primary,
            can_merge=can_merge,
        )

    def POST(self):
        i = web.input(records="", master=None, merge_key=[], mrid=None, comment=None, primary=None)

        user = get_current_user()
        if user is None:
            raise web.unauthorized()
        can_merge = bool(user.is_super_librarian_or_higher())
        can_request_merge = not can_merge and bool(user.is_librarian())
        if not (can_merge or can_request_merge):
            raise web.forbidden()

        master = i.master or i.primary
        keys = uniq(k for k in i.records.strip(",").split(",") if k)
        keys = self.filter_editions(keys)
        # Only ever merge editions that are (a) live /type/edition records,
        # (b) part of the reviewed set the UI actually showed, and (c) not the
        # master itself. An explicit, non-empty selection is required: an empty
        # merge_key means "merge nothing", never "merge everything".
        selected = [k for k in uniq(i.merge_key) if k in keys and k != master]

        if master not in keys or not selected:
            return render_template(
                "merge/editions",
                keys,
                mrid=i.mrid,
                primary=master,
                can_merge=can_merge,
            )

        if can_request_merge:
            # Librarian: record a pending edition-merge request in the queue.
            username = user.get("key").split("/")[-1]
            data = {
                "mr_type": CommunityEditsQueue.TYPE["EDITION_MERGE"],
                "action": "create-pending",
                "olids": ",".join([master, *selected]),
                "primary": master,
            }
            if i.comment:
                data["comment"] = i.comment
            result = process_merge_request("create-request", data)
            mrid = result.get("id", None)
            redir_url = f"/merges?submitter={username}"
            if mrid:
                redir_url = f"{redir_url}#mrid-{mrid}"
            raise web.seeother(redir_url)

        # Super-librarians execute the merge through the FastAPI endpoint
        # POST /books/merge.json (openlibrary/fastapi/merge_editions.py), driven
        # by this form's inline fetch — the mutating merge does not run in web.py.
        # A no-JS POST simply re-renders the form.
        return render_template(
            "merge/editions",
            keys,
            mrid=i.mrid,
            primary=master,
            can_merge=can_merge,
        )


def setup():
    pass

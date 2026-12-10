"""The Imports developer portal at /developers/imports.

Imports is how developers contribute data to Open Library programmatically. A
developer describes a change as a **Patch** — the unit of contribution — and
submits it; Patches are grouped into **Batches** (for review, retry and
de-duplication), and **the Courier** applies approved Patches to **the Catalog**
(Open Library's Works, Editions and Authors). Every Patch follows a published
schema for its kind.

The page is organised around the three things a developer needs: the **types of
Patch** they can submit (and which are live), **how to submit** them (the API,
Batches and Projects), and **how to check** what happened. It reuses the design
portal's shell and styling (see design.py) so the two developer portals read as
one family.

Two things here are derived rather than hand-maintained, which keeps the page
honest as the system grows:

  * Each Patch type shows the fields parsed from its published JSON Schema in
    openlibrary/schemata/, so a type we claim to support can be audited against
    whether we actually ship a schema for it.
  * The tabs, the sidebars and the section bodies are all built from the
    registries below, so a new capability is one row, not a row plus three
    places to forget.
"""

import json
import logging
import pprint
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from infogami.utils import delegate
from infogami.utils.view import render_template

logger = logging.getLogger("openlibrary.imports_portal")

SCHEMATA_DIR = Path(__file__).parents[2] / "schemata"

# Where a submittable Patch is POSTed. Authentication is the developer's own
# archive.org account S3 keys (Authorization: LOW access:secret); there are no
# separate bot API keys. Append ?preview=true for a dry run.
IMPORT_ENDPOINT = "https://openlibrary.org/api/import"
# The v1.0 queue-routed write endpoint (live) — the general JSON write path for
# create and edit Patches. Move is reserved (501); delete isn't a Patch kind yet.
IMPORT_API_PATCHES_URL = "https://openlibrary.org/api/import/patches"
S3_KEYS_URL = "https://archive.org/account/s3.php"
LOGIN_URL = "https://openlibrary.org/account/login.json"
# The general Open Library developer API docs — shared usage guidelines and the
# User-Agent / rate-limit policy this portal points at rather than duplicating.
DEVELOPERS_API_URL = "/developers/api"
# The public submission path today: a logged-in user POSTs JSONL (file or pasted
# text) here. Non-admins land in needs_review; admins go straight to pending.
BATCH_NEW_URL = "/imports/batches/new"
# Work and Author merges live in the separate Librarian Merge Queue, surfaced as a
# top-level tab rather than a Patch flavor. MERGE_QUEUE_URL is the live queue;
# MERGES_DOC_URL is this portal's page documenting it.
MERGE_QUEUE_URL = "/merges"
MERGES_DOC_URL = "/developers/imports/merges"
WORKS_MERGE_URL = "/works/merge"
AUTHORS_MERGE_URL = "/authors/merge"
OLCLIENT_URL = "https://github.com/internetarchive/openlibrary-client"

#: The usergroup that gates the alpha patch kinds, as a developer sees it named.
ALPHA_USERGROUP_NAME = "ImportsAPIalpha"


@dataclass(frozen=True)
class NavItem:
    """One in-section anchor, listed under its section in the sidebar index."""

    anchor: str
    label: str


@dataclass(frozen=True)
class Section:
    """One top-level section of the single-page Imports doc.

    The whole portal is one document indexed by a left sidebar (not tabs); each
    Section is a sidebar entry and an ``id`` anchor in the page. ``subnav`` are the
    anchors shown beneath it. Patch types derives its subnav from the categories,
    so it's left empty here.
    """

    id: str
    title: str
    subnav: tuple[NavItem, ...] = ()


# The single-page doc's sections, in reading order. "Record Types" and "Patches"
# build their sub-nav from RECORD_TYPES and CATEGORIES, so they're left empty here.
SECTIONS = (
    Section("operations", "Operations"),
    Section("records", "Record Types"),
    Section("patches", "Patches"),
    Section(
        "submitting",
        "Submitting a Patch",
        (
            NavItem("auth", "Authentication"),
            NavItem("prepare", "Make your first call"),
            NavItem("batches", "Batches & Projects"),
            NavItem("projects", "Projects"),
            NavItem("review", "Access & review policy"),
            NavItem("monitoring", "Monitoring your imports"),
            NavItem("api", "The Imports API"),
            NavItem("direct-api", "Direct API"),
        ),
    ),
)


@dataclass(frozen=True)
class Operation:
    """One of the four verbs the Import API defines, for the Operations overview.

    ``anchor`` points at the matching Patches sub-section (the detailed cards).
    """

    verb: str
    anchor: str
    summary: str


# The four operations, as a quick overview. Each links down to its detailed Patch
# cards under Patches. Merge is deliberately not here (see the footnote in the
# Operations body): it runs through the separate Librarian Merge Queue.
OPERATIONS = (
    Operation("create", "create", "Add a new Book, Edition, Work or Author record."),
    Operation("edit", "edit", "Change fields on an existing record."),
    Operation("move", "move", "Re-parent a record (Editions between Works, Works between Authors)."),
    Operation("delete", "delete", "Remove a record."),
)


@dataclass(frozen=True)
class Status:
    """A capability's build state. The ``id`` is also its CSS modifier."""

    id: str
    label: str
    blurb: str


SUPPORTED = Status("supported", "Supported", "Working in production today.")
IN_PROGRESS = Status("in-progress", "In progress", "Being built now; the shape below may still move.")
PLANNED = Status("planned", "Planned", "Documented intent; not yet accepted.")

STATUSES = (SUPPORTED, IN_PROGRESS, PLANNED)


@dataclass(frozen=True)
class SchemaState:
    """The maturity of a Patch type's schema/contract, shown separately from the
    build status: a contract can be stable while the tooling around it is still
    being built, or proposed while nothing is built yet. The ``id`` is a CSS
    modifier."""

    id: str
    label: str
    blurb: str


RATIFIED = SchemaState("ratified", "Ratified", "Stable and in production — safe to build against.")
BETA = SchemaState("beta", "Beta", "Usable, but the shape may still change before it's ratified.")
ALPHA = SchemaState("alpha", "Alpha", "Under active development — try it and learn it, but expect changes.")
PROPOSED = SchemaState("proposed", "Proposed", "A proposed contract; not yet built. Documented so you can plan for it.")

SCHEMA_STATES = (RATIFIED, BETA, ALPHA, PROPOSED)


@dataclass(frozen=True)
class Capability:
    """One type of Patch: a reference entry and a checklist line in one.

    ``number`` is the label ("1.1"); ``record_type`` names the schema a Patch of
    this kind follows (shown inline, folded in from what used to be a separate
    Schemas tab), or is empty for operations that reference existing records by
    key rather than carrying a record body. ``example`` is a Patch payload
    rendered as pretty JSON and seeded into this type's embedded playground.
    ``reference`` links the issue or PR that owns the work, when there is one.
    """

    id: str
    number: str
    title: str
    status: Status
    summary: str
    schema_state: SchemaState = PROPOSED
    # A short label for the left-sidebar index, where the full title is too long
    # (e.g. "Book" for "Book Record"). Falls back to the title when empty.
    nav_label: str = ""
    cases: tuple[str, ...] = ()
    record_type: str = ""
    review_required: bool = False
    example: dict | None = None
    reference: str = ""
    reference_label: str = ""
    # Submittable types carry runnable examples; set the endpoint the examples
    # call. "" means no live endpoint yet (the example is shown static only).
    endpoint: str = ""

    @property
    def example_json(self) -> str:
        return json.dumps(self.example, indent=2, ensure_ascii=False) if self.example else ""


@dataclass(frozen=True)
class Category:
    """A numbered group of Patch types (Create, Edit, …)."""

    id: str
    number: str
    title: str
    blurb: str
    capabilities: tuple[Capability, ...]


_BOOK_RECORD_EXAMPLE = {
    "title": "The Wind in the Willows",
    "source_records": ["bookservice:9781234567897"],
    "authors": [{"name": "Kenneth Grahame"}],
    "publishers": ["Methuen"],
    "publish_date": "1908",
    "isbn_13": ["9781234567897"],
}

_EDITION_RECORD_EXAMPLE = {
    "works": [{"key": "/works/OL123W"}],
    "title": "The Wind in the Willows",
    "source_records": ["bookservice:9781234567897"],
    "publishers": ["Methuen"],
    "publish_date": "1913",
    "isbn_13": ["9781234567897"],
}

_WORK_RECORD_EXAMPLE = {
    "title": "The Wind in the Willows",
    "authors": [{"type": {"key": "/type/author_role"}, "author": {"key": "/authors/OL25712A"}}],
    "editions": [
        {
            "title": "The Wind in the Willows",
            "source_records": ["bookservice:9781234567897"],
            "publish_date": "1908",
        }
    ],
}

_AUTHOR_RECORD_EXAMPLE = {
    "name": "Kenneth Grahame",
    "birth_date": "1859",
    "death_date": "1932",
}

# create-raw envelopes: a direct, single-record create wrapped as {op, entity, record}.
_CREATE_RAW_WORK_EXAMPLE = {
    "op": "create-raw",
    "entity": "work",
    "record": {"title": "The Wind in the Willows", "subjects": ["Animals", "Friendship"]},
}
_CREATE_RAW_EDITION_EXAMPLE = {
    "op": "create-raw",
    "entity": "edition",
    "record": {"works": [{"key": "/works/OL123W"}], "title": "The Wind in the Willows", "isbn_13": ["9781234567897"]},
}
_CREATE_RAW_AUTHOR_EXAMPLE = {
    "op": "create-raw",
    "entity": "author",
    "record": {"name": "Kenneth Grahame", "birth_date": "1859", "death_date": "1932"},
}

# create-relational: one new Work with the new Authors and Editions that link to it.
_CREATE_RELATIONAL_EXAMPLE = {
    "op": "create-relational",
    "work": {"title": "The Wind in the Willows", "subjects": ["Animals", "Friendship"]},
    "authors": [{"name": "Kenneth Grahame", "birth_date": "1859"}],
    "editions": [
        {"title": "The Wind in the Willows", "publishers": ["Methuen"], "publish_date": "1908", "isbn_13": ["9781234567897"]},
    ],
}

CREATE = Category(
    "create",
    "1",
    "Create records",
    "Add new works, editions and authors to the Catalog. The Book Record is the hybrid entry point that most "
    "importers use; the create-raw types below target one record type directly (alpha — limited to "
    f"{ALPHA_USERGROUP_NAME} members during rollout).",
    (
        Capability(
            "book-record",
            "1.1",
            "Book Record",
            SUPPORTED,
            "A hybrid of work, edition and author data for a single book. The Courier matches or creates each part, so one Patch can seed a whole book.",
            schema_state=RATIFIED,
            nav_label="Book",
            cases=(
                "Create a new Work and Edition, matching or creating the author.",
                "Update or augment an existing Edition.",
                "Add an Edition to an existing Work (matched automatically from the data — to name a Work by key, use the Edition Record).",
            ),
            record_type="import",
            example=_BOOK_RECORD_EXAMPLE,
            endpoint=IMPORT_ENDPOINT,
        ),
        Capability(
            "edition-record",
            "1.2",
            "Edition (create-raw)",
            SUPPORTED,
            f"Create a standalone Edition directly, naming its parent Work by key. Alpha — {ALPHA_USERGROUP_NAME} members only, always held for review.",
            schema_state=ALPHA,
            nav_label="Edition",
            cases=("Add an Edition under the Work named in `works`, without the Book Record matching path.",),
            record_type="edition",
            review_required=True,
            example=_CREATE_RAW_EDITION_EXAMPLE,
            endpoint=IMPORT_API_PATCHES_URL,
        ),
        Capability(
            "work-record",
            "1.3",
            "Work (create-raw)",
            SUPPORTED,
            f"Create a standalone Work directly. Alpha — {ALPHA_USERGROUP_NAME} members only, always held for review.",
            schema_state=ALPHA,
            nav_label="Work",
            cases=("Create a new Work with work-level data, without the Book Record matching path.",),
            record_type="work",
            review_required=True,
            example=_CREATE_RAW_WORK_EXAMPLE,
            endpoint=IMPORT_API_PATCHES_URL,
        ),
        Capability(
            "author-record",
            "1.4",
            "Author (create-raw)",
            SUPPORTED,
            f"Create a standalone Author directly. Alpha — {ALPHA_USERGROUP_NAME} members only, always held for review.",
            schema_state=ALPHA,
            nav_label="Author",
            cases=("Create a new Author record directly.",),
            record_type="author",
            review_required=True,
            example=_CREATE_RAW_AUTHOR_EXAMPLE,
            endpoint=IMPORT_API_PATCHES_URL,
        ),
        Capability(
            "linked-records",
            "1.5",
            "Linked records (create-relational)",
            SUPPORTED,
            "Create one new Work together with the new Authors and Editions that link to it, in a single atomic Patch: "
            "the Authors are credited on the Work and every Edition references it. Use this when the parent Work does "
            "not exist yet, so its key is minted as the bundle is saved; to add a record under a Work or Author that "
            f"already exists, use a create-raw type above. Alpha — {ALPHA_USERGROUP_NAME} members only, always held for review.",
            schema_state=ALPHA,
            nav_label="Linked",
            cases=("Create a new Work, its new Author(s) and new Edition(s) at once, with the Editions linked to the Work and the Authors credited on it.",),
            review_required=True,
            example=_CREATE_RELATIONAL_EXAMPLE,
            endpoint=IMPORT_API_PATCHES_URL,
        ),
    ),
)


@dataclass(frozen=True)
class EditVerb:
    """One of the four edit verbs, with the precondition that is its conflict check."""

    name: str
    applies_to: str
    precondition: str
    on_violation: str
    example_label: str


# The precondition on each verb is its conflict check: the submission stores the
# intended value, and a concrete patch is generated against the live record at
# apply time. There is no three-way merge.
EDIT_VERBS = (
    EditVerb(
        "add",
        "A list field, or an empty scalar field",
        "List: none — appends to the live list. Scalar: the field is still empty.",
        "List: always applies. Scalar: fails if the field was filled since based_on.",
        "Add a subject; add a title only if one is still absent.",
    ),
    EditVerb(
        "remove",
        "A list field",
        "None — removes the value from the live list if present.",
        "Always applies (a value already gone is a no-op success).",
        "Remove a specific subject or author.",
    ),
    EditVerb(
        "set",
        "A scalar field",
        "The live value equals your based_on value, or already equals your target.",
        "Fails only if the live value differs from both your based_on value and your target.",
        "Overwrite a scalar such as the title or publish_date (for a list like isbn_13, use add/remove).",
    ),
    EditVerb(
        "unset",
        "A list or scalar field",
        "The live value equals your based_on value (or is already cleared).",
        "Fails only if the live value differs from your based_on value and isn't already cleared.",
        "Clear a subtitle, or empty the subjects list entirely.",
    ),
)

_EDIT_PATCH_EXAMPLE = {
    "work": "/works/OL123W",
    "based_on": 2,
    "set": {"title": "The Wind in the Willows"},
    "add": {"subjects": ["Animals", "Friendship"]},
    "remove": {"subjects": ["Duplicate subject"]},
    "unset": {"subtitle": None},
}

EDIT = Category(
    "edit",
    "2",
    "Edit a record",
    "A small, value-based description of a change to a Work, Edition or Author. We store what the submitter "
    "meant; the Courier generates the concrete JSON Patch fresh against the current record at apply time, so "
    "an edit survives intervening changes where it safely can and fails cleanly where it can't. One Patch may "
    "carry several verbs at once.",
    (
        Capability(
            "edit-patch",
            "2.a-d",
            "Add · Remove · Set · Unset",
            SUPPORTED,
            "The four edit verbs. The precondition on each verb is the conflict check: there is no three-way "
            "merge, so an edit either applies against the live record or fails without overwriting a change it "
            "did not expect.",
            schema_state=BETA,
            nav_label="Verbs",
            record_type="edit",
            example=_EDIT_PATCH_EXAMPLE,
            reference="https://github.com/internetarchive/openlibrary/issues/14750",
            reference_label="#14750",
            # Edits submit to the v1.0 queue endpoint, not the create-only legacy
            # /api/import.
            endpoint=IMPORT_API_PATCHES_URL,
        ),
    ),
)


MOVE = Category(
    "move",
    "3",
    "Move a record",
    "Re-parent a record without deleting it — move Editions to another Work, or Works to another Author. Always queued for review.",
    (
        Capability(
            "move-editions",
            "3.a",
            "Move editions to another work",
            PLANNED,
            "Move one or more Editions from their current Work to another Work.",
            nav_label="Editions → Work",
            review_required=True,
            example={"move": {"editions": ["/books/OL1M"], "to_work": "/works/OL456W"}},
        ),
        Capability(
            "move-works",
            "3.b",
            "Move works between authors",
            PLANNED,
            "Move one or more Works from one Author to another.",
            nav_label="Works → Author",
            review_required=True,
            example={"move": {"works": ["/works/OL123W"], "to_author": "/authors/OL456A"}},
        ),
    ),
)

_DELETE_EXAMPLE = {"op": "delete", "keys": ["/works/OL123W", "/books/OL1M"]}

DELETE = Category(
    "delete",
    "4",
    "Delete a record",
    f"Retire one or more records by key. Alpha — {ALPHA_USERGROUP_NAME} members only, and ALWAYS held for review: "
    "no account is ever exempt from review for a delete.",
    (
        Capability(
            "delete-records",
            "4.a",
            "Delete records",
            SUPPORTED,
            "Retire Works, Editions or Authors by key. Each targeted record is tombstoned (saved as `/type/delete`), "
            f"never hard-deleted. Alpha — {ALPHA_USERGROUP_NAME} members only; always held for review.",
            schema_state=BETA,
            nav_label="Delete",
            cases=("Retire one or more records named in `keys` (`/works/…W`, `/books/…M`, `/authors/…A`).",),
            review_required=True,
            example=_DELETE_EXAMPLE,
            endpoint=IMPORT_API_PATCHES_URL,
        ),
    ),
)

# Merge is deliberately NOT a Patch flavor: Work and Author merges go through the
# separate Librarian Merge Queue (its own UI + API). It's surfaced as a top-level
# tab, not a left-sidebar Patch type. We may fold it in as a 5th flavor later.
CATEGORIES = (CREATE, EDIT, MOVE, DELETE)


@dataclass(frozen=True)
class PolicyRow:
    """One row of the per-kind permission & review matrix, for developers.

    Mirrors ``openlibrary.core.imports.policy`` — the code that actually enforces
    it — so the published matrix can't drift from what the server does.
    """

    kind: str
    who: str  # who may submit this kind
    review: str  # when it is held for review
    live: bool  # whether the kind ships today


# The ratified matrix (see openlibrary/core/imports/policy.py). Create is open to
# everyone; edit/delete/create-raw are limited to ImportsAPIalpha during rollout.
PATCH_POLICY = (
    PolicyRow("create", "Any authenticated account", "Held for review, unless your account is import-exempt", True),
    PolicyRow("edit", f"{ALPHA_USERGROUP_NAME} members", "Always held for review", True),
    PolicyRow("delete", f"{ALPHA_USERGROUP_NAME} members", "Always held for review — no account is ever exempt", True),
    PolicyRow("create-raw", f"{ALPHA_USERGROUP_NAME} members", "Always held for review", True),
    PolicyRow("move", "Reserved", "Not yet available (returns 501)", False),
)


@dataclass(frozen=True)
class Concept:
    """A term in the Batches & Projects model, for the glossary-style section."""

    id: str
    term: str
    status: Status
    body: str


# The routing model, all live: a default account-level Project, batch_cycle
# routing to the current-cycle Batch, and the default-to-today's-batch behaviour.
# Your default Project is auto-created; named Projects are created via POST and
# reconfigured via PUT.
SUBMIT_CONCEPTS = (
    Concept(
        "batch",
        "Batch",
        SUPPORTED,
        "A logical grouping of Patches, used for review, retry, isolating problem records, and tracking "
        "progress. A Batch also enforces uniqueness: identical records are not requeued within the batch "
        "window. Through the v1.0 API, each Patch carries a `uuid` in its submit envelope (unique on `(batch_id, uuid)`) — a usually-unique key such as "
        "an ISBN, ASIN, OLID or Goodreads id — so a record that recurs across a large dataset is queued once. "
        "When several distinct Patches should apply to the same `uuid`, a content SHA of the Patch joins the "
        "identifier, so identical Patches are ignored while distinct ones are kept.",
    ),
    Concept(
        "project",
        "Project",
        SUPPORTED,
        'A flexible label that organizes an import stream or use case — a "BookSpace Covers Writeback" '
        "project, say. A Project sets a `batch_cycle_seconds` (integer seconds; default 86400 = 1 day); Patches "
        "submitted to the Project are routed to the right Batch for the current cycle window, so you need not "
        "name a Batch yourself. Create one with `POST /api/import/projects`, or reconfigure yours (name and "
        "cycle) with `PUT /api/import/projects/{id}`.",
    ),
    Concept(
        "default-routing",
        "Default routing",
        SUPPORTED,
        "A Patch submitted without a Batch goes to your default, account-level Project running a daily cycle: it "
        "joins today's Batch for that Project, or opens a new one for today if none exists yet. Override this by "
        "submitting to a Batch of your own.",
    ),
)


@dataclass(frozen=True)
class Outcome:
    """One state a submitted Patch can reach, as the submitter sees it.

    The settled statuses mirror ``IMPORT_ITEM_STATUSES`` in core/imports.py — the
    column an ``import_item`` actually carries — so this list can be audited
    against the code (see the test). ``proposed`` marks a status whose semantics
    staff have not yet ratified.
    """

    id: str
    label: str
    body: str
    proposed: bool = False


# Ordered as a Patch travels: accepted -> queued -> applied (or not). Every id
# that isn't `proposed` is a real value of import_item.status; `conflict` is not a
# column value — an edit conflict surfaces as a failure reason under needs_review.
OUTCOMES = (
    Outcome("staged", "staged", "Accepted and de-duplicated, but not yet queued into a Batch for the Courier to pick up."),
    Outcome(
        "needs_review",
        "needs_review",
        "Held for a human to approve before it applies. Edit Patches, and Creates from most accounts, start here.",
    ),
    Outcome("pending", "pending", "Approved and queued; the Courier will apply it on its next pass."),
    Outcome("processing", "processing", "The Courier is applying it right now."),
    Outcome("found", "matched", "Matched an existing record; nothing needed to change."),
    Outcome("created", "created", "The Courier created one or more new records; the response names their keys."),
    Outcome("modified", "modified", "The Courier updated an existing record."),
    Outcome(
        "failed",
        "failed",
        "Could not be applied — see the failure reason below. The input is kept, so you can fix it and resubmit.",
    ),
    Outcome(
        "conflict",
        "conflict",
        "An Edit Patch's precondition failed — the record changed under it — so nothing was written. The data is kept so "
        "you can resubmit against the new revision.",
        proposed=True,
    ),
)


@dataclass(frozen=True)
class ResponseExample:
    """One example HTTP response from the live /api/import endpoint."""

    id: str
    label: str
    http_status: str
    body: str


# The real shapes add_book.load / importapi.error return (catalog/add_book and
# plugins/importapi/code.py). The Book Record path is synchronous, so for it the
# result is in the HTTP response, not only on the batch page.
_SUCCESS_RESPONSE = {
    "success": True,
    "edition": {"key": "/books/OL54321M", "status": "created"},
    "work": {"key": "/works/OL12345W", "status": "created"},
    "authors": [{"key": "/authors/OL25712A", "status": "matched", "name": "Kenneth Grahame"}],
}
_ERROR_RESPONSE = {"success": False, "error_code": "missing-required-field", "error": "publishers"}

RESPONSE_EXAMPLES = (
    ResponseExample("success", "Success — 200", "200 OK", json.dumps(_SUCCESS_RESPONSE, indent=2, ensure_ascii=False)),
    ResponseExample("error", "Rejected — 400", "400 Bad Request", json.dumps(_ERROR_RESPONSE, indent=2, ensure_ascii=False)),
)


@dataclass(frozen=True)
class ErrorCode:
    """One `error_code` the synchronous /api/import response can carry on a 400."""

    code: str
    body: str


# The error_codes importapi.POST returns (plugins/importapi/code.py). Most come
# from self.error("<code>", ...); the three parse codes are raised as
# DataError("<code>") and surface as the error_code via
# `except (DataError, …) as e: self.error(str(e), …)`.
ERROR_CODES = (
    ErrorCode("missing-required-field", "A required field is absent; `error` names it."),
    ErrorCode("invalid-value", "A field failed schema validation — wrong type, or a disallowed value."),
    ErrorCode("bad-request", "The Catalog refused the write; `error` carries the detail."),
    ErrorCode("type-error", "The record's structure is malformed (e.g. a field has the wrong shape)."),
    ErrorCode("unrecognised-import-format", "The payload isn't XML, a JSON object or a MARC binary record."),
    ErrorCode("unrecognized-XML-format", "The XML payload's root isn't RDF, Atom (OPDS) or MARCXML."),
    ErrorCode("no-marc-record", "A MARC binary payload's declared record length didn't match the data sent."),
    ErrorCode("unknown-error", "The payload could not be parsed into a record at all."),
    ErrorCode("unhandled-exception", "An unexpected server error — safe to report to us."),
)


@dataclass(frozen=True)
class ApiEndpoint:
    """One endpoint in the Imports HTTP API.

    The queue-routed JSON API (``/api/import/patches|batches|projects``) is live:
    a developer POSTs one or many Patches as ``application/json``, they enter a
    Batch under review, and the GET endpoints report status as JSON. It follows
    web conventions — a Patch is a resource you create (``201`` + ``Location``)
    and poll, and ``?scope=all`` (not a role-switched body) widens a listing for
    privileged accounts. ``/api/import`` is the legacy admin path that writes a
    record straight to the Catalog, bypassing the review queue, kept for the
    accounts that have it.
    """

    method: str
    path: str
    summary: str
    status: Status = PLANNED
    legacy: bool = False


# The live v1.0 contract, grouped by resource — Patches (the unit), Batches (a
# grouping), Projects (a cycling stream of Batches) — then the legacy direct path
# last. Only the routes that actually ship are listed. Every row is Supported.
API_ENDPOINTS = (
    ApiEndpoint(
        "POST",
        "/api/import/patches",
        "Submit one or many Patches (create or edit) to your account's default Project — routed to its current-cycle Batch. The "
        "general write path: any authenticated account, held for review unless your role is review-exempt. `201` with the queued "
        "Patch(es); a move Patch returns `501` (reserved).",
        status=SUPPORTED,
    ),
    ApiEndpoint("GET", "/api/import/patches", "Query your Patches by `status` or `uuid` (`?scope=all` for everyone's, if privileged).", status=SUPPORTED),
    ApiEndpoint(
        "GET",
        "/api/import/patches/{patch_id}",
        "Fetch one Patch — its status, outcome and any failure reason — as JSON.",
        status=SUPPORTED,
    ),
    ApiEndpoint("POST", "/api/import/batches", "Create a Batch; returns its `batch_id`.", status=SUPPORTED),
    ApiEndpoint("GET", "/api/import/batches", "List your Batches (`?scope=all` if privileged).", status=SUPPORTED),
    ApiEndpoint(
        "GET",
        "/api/import/batches/{batch_id}",
        "Fetch one Batch — its status and a count of Patches by status. The machine-readable monitor.",
        status=SUPPORTED,
    ),
    ApiEndpoint(
        "POST",
        "/api/import/projects",
        "Create a named Project (an organizational container for your Batches); returns it with a `Location`. "
        "Public — any authenticated account. `201`, or `409` if you already have a Project with that name.",
        status=SUPPORTED,
    ),
    ApiEndpoint(
        "GET",
        "/api/import/projects/{project_id}",
        "Fetch a Project — its config (incl. `batch_cycle_seconds`).",
        status=SUPPORTED,
    ),
    ApiEndpoint(
        "PUT",
        "/api/import/projects/{project_id}",
        "Reconfigure a Project's `name` and/or `batch_cycle_seconds` (integer seconds; default 86400 = 1 day). Your own, or any if "
        "privileged; the body accepts exactly the `batch_cycle_seconds` GET returns.",
        status=SUPPORTED,
    ),
    ApiEndpoint(
        "POST",
        "/api/import",
        "Legacy admin path: applies a single record synchronously, straight to the Catalog — it skips the review queue. "
        "Restricted to accounts with import permission; superseded by the queue-routed endpoints above.",
        status=SUPPORTED,
        legacy=True,
    ),
)

# The request/response for POST /api/import/patches. The record content rides in
# `patch`; routing (`uuid`, target Batch/Project) is the envelope around it, so
# the record body keeps validating against its own schema. An edit Patch encodes
# its change as a value-based IR (set/add/remove/unset — see edit_submissions.py);
# auth is a logged-in session or S3 keys. Bulk submit sends one JSON object per
# line (jsonl). The receipt keys mirror what submit_patches returns.
_PATCH_SUBMISSION_EXAMPLE = {
    "uuid": "bookservice:9781234567897",
    "patch": _BOOK_RECORD_EXAMPLE,
}
_PATCH_RECEIPT_EXAMPLE = {
    "patch_id": "90514",
    "batch_id": 1837,
    "status": "needs_review",
    "uuid": "bookservice:9781234567897",
    "project": "bookservice-default",
}

# The version of the Batch Imports API contract this page documents. The system is
# "Imports"; this is v1.0 of its HTTP API.
API_VERSION = "1.0"

# Errors on the v1.0 API are standard problem+json (RFC 9457): an HTTP status plus
# a typed, human-readable body — one shape for every failure, rather than the
# legacy /api/import's bespoke {success, error_code, error}. `type` dereferences to
# the error's docs; per-Patch failures in a bulk submit carry the Patch's `uuid`.
_API_ERROR_EXAMPLE = {
    "type": "https://openlibrary.org/dev/imports/errors/missing-required-field",
    "title": "Missing required field",
    "status": 422,
    "detail": "publishers is required for a Book Record.",
    "uuid": "bookservice:9781234567897",
}


@dataclass(frozen=True)
class FailureReason:
    """One reason the Courier marks a Patch `failed`, as shown on the batch page."""

    code: str
    body: str


# The failure vocabulary a real batch shows (e.g. /imports/batches/1693). Several are
# specific to Patches whose source is an Internet Archive item.
FAILURE_REASONS = (
    FailureReason("missing-required-field", "A required field was absent."),
    FailureReason("invalid-value", "A field failed schema validation."),
    FailureReason("not-differentiable", "The record couldn't be matched to, or distinguished from, existing records to decide create-vs-update."),
    FailureReason("invalid-ia-identifier", "The source Internet Archive item id is malformed or unknown."),
    FailureReason("item-is-serial", "The source is a serial (a periodical), not a monograph."),
    FailureReason("item-not-book", "The source isn't a book, per its MARC leader."),
    FailureReason("bad-repub-state", "The source item's republication state blocks import."),
    FailureReason("noindex-true", "The source item is flagged not to be indexed."),
    FailureReason("no-imagecount", "The source item is missing required metadata (its page/image count)."),
    FailureReason("internal-error", "An unexpected error applying the Patch — safe to retry."),
)


@dataclass(frozen=True)
class FailureMode:
    """How one kind of Patch fails. `settled` is False for semantics staff have
    not ratified yet — rendered as a Proposed return so integrators know it may
    change, and know to raise it for discussion."""

    patch: str
    trigger: str
    result: str
    settled: bool = False


# How Edit and the structural Patches should fail. The Edit conflict model is
# settled (#14750); the rest are proposed returns for staff to ratify — exactly
# the cases worth pinning down before the backends land.
PROPOSED_FAILURES = (
    FailureMode(
        "Edit",
        "`set` / `unset` where the live value differs from both your `based_on` value and your target",
        "`conflict` — nothing is written; resubmit against the new `revision`.",
        settled=True,
    ),
    FailureMode(
        "Edit",
        "a stale `based_on`, but the field still holds the value you expected",
        "Success — the precondition is on the field value, not the revision number, so it still applies.",
        settled=True,
    ),
    FailureMode(
        "Edit",
        "a field that isn't in the editable allowlist",
        "`invalid-value` at submit time — only allowlisted fields are editable.",
        settled=True,
    ),
    FailureMode(
        "Edit",
        "`remove` a value that isn't present (or `add` one that already is)",
        "Success no-op — list operations are idempotent, so this changes nothing and isn't an error.",
        settled=False,
    ),
    FailureMode(
        "Edit",
        "the target record key doesn't exist",
        "`not-found` — there is nothing to edit.",
        settled=False,
    ),
    FailureMode("Delete", "the target record doesn't exist", "`not-found`.", settled=False),
    FailureMode(
        "Delete",
        "the record still has dependents (e.g. a Work with Editions)",
        "Rejected — move or resolve the dependents first.",
        settled=False,
    ),
    FailureMode(
        "Move",
        "an edition named isn't actually under the source Work",
        "Rejected — the move must name the current parent.",
        settled=False,
    ),
    FailureMode("Move", "the destination Work doesn't exist", "`not-found`.", settled=False),
)


@dataclass(frozen=True)
class SchemaField:
    name: str
    type: str
    coarse: str
    required: bool
    description: str


@dataclass(frozen=True)
class SchemaDoc:
    """One published schema, parsed for display."""

    id: str
    title: str
    filename: str
    fields: tuple[SchemaField, ...]
    additional_properties: bool
    raw: str
    example: dict | None = None


# Record type -> schema file. The edit verbs validate against the per-type
# record schemas rather than a schema of their own, so "edit" has no file.
SCHEMA_FILES = {
    "import": "import.schema.json",
    "edition": "edition.schema.json",
    "work": "work.schema.json",
    "author": "author.schema.json",
}

SCHEMA_TITLES = {
    "import": "Book Record (import)",
    "edition": "Edition",
    "work": "Work",
    "author": "Author",
}


@dataclass(frozen=True)
class RecordType:
    """One kind of record a Patch operates on, for the "Record Types" section.

    A Record Type is a *shape* in the Catalog, not a build milestone: Editions,
    Works and Authors all exist today. What is Supported or Planned is the
    **Patch** — an operation on a record type, e.g. "Create a Work" — so the build
    status lives on the Capabilities under Operations/Patches, never here.

    ``schema`` is the key into SCHEMA_FILES / load_schema; ``special`` marks the
    hybrid Book record, which isn't a stored type but a convenient shape for
    creating an Edition, its Work and its Authors together.
    """

    id: str
    title: str
    schema: str
    summary: str
    special: bool = False


# Book first: it's the hybrid entry point most importers use. Each is shown as its
# summary, with the schema field table folded into a collapsed details. No build
# status here — these are Catalog shapes; which *Patches* over them are live is
# shown under Operations and Patches.
RECORD_TYPES = (
    RecordType(
        "book",
        "Book",
        "import",
        "A special, abstract, synthetic hybrid Record type that accepts a combination of Work, Edition and Author "
        'information (how one might describe a single "book") and submits to the Catalog to ultimately create, or '
        "match an existing, Edition, Work and Author.",
        special=True,
    ),
    RecordType(
        "edition",
        "Edition",
        "edition",
        "One published edition of a book — a single physical or digital manifestation. An Edition's key lives under /books/ (e.g. /books/OL…M), not /editions/.",
    ),
    RecordType("work", "Work", "work", "A creative work, independent of edition. A Work contains a set of Editions."),
    RecordType(
        "author",
        "Author",
        "author",
        "A person or entity credited on a work. An Author is linked from the Works they created.",
    ),
)


def _field_type(spec: dict) -> str:
    """A short, human type label for one JSON Schema property."""
    if "$ref" in spec:
        return spec["$ref"].split("/")[-1].replace("_", " ")
    kind = spec.get("type")
    if kind == "array":
        items = spec.get("items", {})
        return f"array of {_field_type(items)}" if items else "array"
    if isinstance(kind, list):
        return " or ".join(kind)
    return kind or "object"


def _coarse_type(spec: dict) -> str:
    """A machine-checkable type for the in-browser playground: one of
    string/number/boolean/array/object, or "any" when a ``$ref`` means the real
    type lives in another file the browser validator doesn't resolve."""
    if "$ref" in spec:
        # string_array resolves to an array; everything else is left unchecked.
        return "array" if spec["$ref"].endswith("string_array") else "any"
    kind = spec.get("type")
    if isinstance(kind, list) or kind is None:
        return "any"
    return kind if kind in {"string", "number", "integer", "boolean", "array", "object"} else "any"


# Per-record-type example payloads, reused by the schema tables and playgrounds.
SCHEMA_EXAMPLES: dict[str, dict] = {
    "import": _BOOK_RECORD_EXAMPLE,
    "edition": _EDITION_RECORD_EXAMPLE,
    "work": _WORK_RECORD_EXAMPLE,
    "author": _AUTHOR_RECORD_EXAMPLE,
}


@cache
def load_schema(record_type: str) -> SchemaDoc | None:
    """Parse one published schema into display rows and its pretty-printed source.

    Cached: the files are shipped with the code, so they can't change without a
    restart. Returns ``None`` if the file is missing or unreadable, which the
    template renders as a gap rather than a 500 — and which is the audit signal
    that we claim a record type we have no schema for.
    """
    filename = SCHEMA_FILES[record_type]
    path = SCHEMATA_DIR / filename
    try:
        raw = path.read_text(encoding="utf-8")
        schema = json.loads(raw)
    except OSError:
        logger.warning("Could not read schema %s — the Imports portal will show a gap for %r.", path, record_type)
        return None
    except ValueError:  # includes json.JSONDecodeError
        logger.warning("Could not parse schema %s — the Imports portal will show a gap for %r.", path, record_type)
        return None
    required = set(schema.get("required", []))
    fields = tuple(
        SchemaField(
            name=name,
            type=_field_type(spec),
            coarse=_coarse_type(spec),
            required=name in required,
            description=spec.get("description", ""),
        )
        for name, spec in schema.get("properties", {}).items()
        # Internal bookkeeping fields a submitter never sends.
        if name not in {"revision", "latest_revision", "created", "last_modified", "type", "key"}
    )
    return SchemaDoc(
        id=record_type,
        title=SCHEMA_TITLES[record_type],
        filename=filename,
        fields=fields,
        additional_properties=schema.get("additionalProperties", True),
        raw=raw,
        example=SCHEMA_EXAMPLES.get(record_type),
    )


# Operation and envelope types validate their envelope shape rather than a record schema.
_OP_MODES = {
    "delete-records": "delete",
    "edition-record": "create-raw",
    "work-record": "create-raw",
    "author-record": "create-raw",
    "linked-records": "create-relational",
    "move-editions": "move",
    "move-works": "move",
}


def build_playground(cap: Capability) -> dict:
    """A compact, browser-checkable contract seeding this Patch type's validator.

    Every Patch type gets a real validator so the page is a working test-bed for
    the contract, not just a JSON linter. The ``mode`` tells the browser how to
    check it:

      * ``schema`` — required fields + field types (Book Record's published schema).
      * ``edit`` — the Edit IR envelope: a target key, ``based_on``, ≥1 verb.
      * ``create-raw`` / ``delete`` / ``move`` — the operation envelope's shape.

    ``preview`` marks a not-yet-ratified contract so the result says it may still
    change. Returns ``{}`` when there's nothing to seed (no example).
    """
    if not cap.example:
        return {}
    base: dict = {"title": cap.title, "example": cap.example, "mode": "json", "preview": cap.schema_state is not RATIFIED}
    if cap.record_type == "import" and (doc := load_schema("import")):
        base.update(
            mode="schema",
            required=[f.name for f in doc.fields if f.required],
            additionalProperties=doc.additional_properties,
            fields={f.name: f.coarse for f in doc.fields},
        )
    elif cap.id == "edit-patch":
        base.update(mode="edit", targets=["work", "edition", "author"], verbs=["set", "add", "remove", "unset"])
    elif cap.id in _OP_MODES:
        base.update(mode=_OP_MODES[cap.id])
    return base


# Obviously-fake placeholders for the account S3 keys in every example. A reader
# swaps in the keys from their own archive.org account (S3_KEYS_URL).
_FAKE_ACCESS = "YOUR_S3_KEY"
_FAKE_SECRET = "YOUR_S3_SECRET"

SCHEMA_SOURCE_BASE = "https://github.com/internetarchive/openlibrary/blob/master/openlibrary/schemata/"


@dataclass(frozen=True)
class CodeExample:
    """One language tab of a Patch type's runnable example."""

    id: str
    label: str
    code: str


def build_examples(cap: Capability) -> list[CodeExample]:
    """Runnable submission examples for a Patch type, one per language.

    Only types with a live endpoint get these; a Proposed type shows its static
    example instead. The Book Record path is non-destructive by default
    (``?preview=true`` — a dry run); drop it to actually write.
    """
    if not cap.endpoint or not cap.example:
        return []
    auth = f"{_FAKE_ACCESS}:{_FAKE_SECRET}"
    # A Supported Patch type (Book Record create, Edit) has a live endpoint, so its
    # examples are runnable and default to a `?preview=true` dry run; a Planned type
    # shows a labelled, not-yet-live preview instead.
    live = cap.status is SUPPORTED
    url = f"{cap.endpoint}?preview=true" if live else cap.endpoint
    # curl/JS consume JSON; Python/olclient consume a Python literal. Splicing the
    # JSON form into Python would render None/True/False as null/true/false and
    # raise NameError when run (e.g. the Edit example's `"unset": {"subtitle": None}`).
    payload = json.dumps(cap.example, indent=2, ensure_ascii=False)
    py_payload = pprint.pformat(cap.example, indent=2, sort_dicts=False, width=88)
    body_note = (
        "# ?preview=true is a dry run — drop it to write for real"
        if live
        else "# ALPHA PREVIEW — this endpoint is not live yet; the planned call, not a working request"
    )
    curl = f'{body_note}\ncurl -X POST "{url}" \\\n  -H "Authorization: LOW {auth}" \\\n  -H "Content-Type: application/json" \\\n  -d \'{payload}\''
    python = (
        "import json, requests\n\n"
        f"record = {py_payload}\n\n"
        f'resp = requests.post(\n    "{url}",\n'
        f'    headers={{"Authorization": "LOW {auth}"}},\n'
        "    data=json.dumps(record),\n)\n"
        "print(resp.json())"
    )
    olclient = (
        "# openlibrary-client wraps the same endpoint with your S3 keys\n"
        "from olclient.openlibrary import OpenLibrary\n\n"
        "ol = OpenLibrary()\n"
        f'ol.session.headers["Authorization"] = "LOW {auth}"\n'
        f'resp = ol.session.post(\n    "{url}",\n    json={py_payload},\n)\n'
        "print(resp.json())"
    )
    js = (
        f"const record = {payload};\n\n"
        f'const resp = await fetch("{url}", {{\n'
        '  method: "POST",\n'
        "  headers: {\n"
        f'    "Authorization": "LOW {auth}",\n'
        '    "Content-Type": "application/json",\n'
        "  },\n"
        "  body: JSON.stringify(record),\n"
        "});\n"
        "console.log(await resp.json());"
    )
    return [
        CodeExample("curl", "curl", curl),
        CodeExample("python", "Python", python),
        CodeExample("olclient", "openlibrary-client", olclient),
        CodeExample("js", "JavaScript", js),
    ]


@dataclass
class ImportsContext:
    """Everything the single-page Imports doc needs to render."""

    sections: tuple[Section, ...] = SECTIONS
    statuses: tuple[Status, ...] = STATUSES
    operations: tuple[Operation, ...] = OPERATIONS
    categories: tuple[Category, ...] = CATEGORIES
    record_types: tuple[RecordType, ...] = RECORD_TYPES
    edit_verbs: tuple[EditVerb, ...] = EDIT_VERBS
    submit_concepts: tuple[Concept, ...] = SUBMIT_CONCEPTS
    outcomes: tuple[Outcome, ...] = OUTCOMES
    patch_policy: tuple[PolicyRow, ...] = PATCH_POLICY
    alpha_usergroup: str = ALPHA_USERGROUP_NAME
    api_version: str = API_VERSION
    api_endpoints: tuple[ApiEndpoint, ...] = API_ENDPOINTS
    api_patch_request: str = field(default_factory=lambda: json.dumps(_PATCH_SUBMISSION_EXAMPLE, indent=2, ensure_ascii=False))
    api_patch_response: str = field(default_factory=lambda: json.dumps(_PATCH_RECEIPT_EXAMPLE, indent=2, ensure_ascii=False))
    api_error_example: str = field(default_factory=lambda: json.dumps(_API_ERROR_EXAMPLE, indent=2, ensure_ascii=False))
    response_examples: tuple[ResponseExample, ...] = RESPONSE_EXAMPLES
    error_codes: tuple[ErrorCode, ...] = ERROR_CODES
    failure_reasons: tuple[FailureReason, ...] = FAILURE_REASONS
    proposed_failures: tuple[FailureMode, ...] = PROPOSED_FAILURES
    schema_states: tuple[SchemaState, ...] = SCHEMA_STATES
    schemas: dict[str, SchemaDoc] = field(default_factory=dict)
    schema_source_base: str = SCHEMA_SOURCE_BASE
    s3_keys_url: str = S3_KEYS_URL
    login_url: str = LOGIN_URL
    developers_api_url: str = DEVELOPERS_API_URL
    import_endpoint: str = IMPORT_ENDPOINT
    batch_new_url: str = BATCH_NEW_URL
    merge_queue_url: str = MERGE_QUEUE_URL
    merges_doc_url: str = MERGES_DOC_URL
    playgrounds: dict[str, str] = field(default_factory=dict)
    examples: dict[str, list[CodeExample]] = field(default_factory=dict)

    @property
    def supported_count(self) -> int:
        return sum(1 for category in self.categories for cap in category.capabilities if cap.status is SUPPORTED)

    @property
    def total_count(self) -> int:
        # The denominator is the Imports-API Patch types. Merge isn't one (it's the
        # separate Merge Queue), so it isn't in CATEGORIES and doesn't count here.
        return sum(len(category.capabilities) for category in self.categories)


@cache
def build_context() -> ImportsContext:
    """Build the whole doc's context: all schemas, playgrounds and examples.

    Cached like ``load_schema``: the page is derived entirely from the static
    registries and the shipped schema files, so it can't change without a
    restart, and the templates only read the context.
    """
    context = ImportsContext()
    # Every readable record schema, keyed by record type, for inline display.
    context.schemas = {record_type: doc for record_type in SCHEMA_FILES if (doc := load_schema(record_type))}
    context.playgrounds = {
        cap.id: json.dumps(spec, ensure_ascii=False) for category in CATEGORIES for cap in category.capabilities if (spec := build_playground(cap))
    }
    context.examples = {cap.id: examples for category in CATEGORIES for cap in category.capabilities if (examples := build_examples(cap))}
    return context


# Merges aren't a Patch flavor; they run through the Librarian Merge Queue. This
# is its own documentation page, reached from the top "Merges" tab.
MERGE_SECTIONS = (
    Section("what", "What a merge is"),
    Section("using", "Using the Merge Queue"),
    Section("api", "The merge API"),
    Section("olclient", "Subjects & tags (openlibrary-client)"),
    Section("future", "Merge as a Patch (future)"),
)


@dataclass
class MergesContext:
    """Context for the standalone Merges documentation page."""

    merge_sections: tuple[Section, ...] = MERGE_SECTIONS
    merge_queue_url: str = MERGE_QUEUE_URL
    merges_doc_url: str = MERGES_DOC_URL
    works_merge_url: str = WORKS_MERGE_URL
    authors_merge_url: str = AUTHORS_MERGE_URL
    olclient_url: str = OLCLIENT_URL


class imports_portal(delegate.page):
    path = "/developers/imports"

    def GET(self):
        return render_template("imports", build_context())


class imports_merges(delegate.page):
    path = "/developers/imports/merges"

    def GET(self):
        return render_template("imports_merges", MergesContext())


def setup():
    pass

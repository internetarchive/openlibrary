#!/usr/bin/env python
"""End-to-end MVP acceptance harness for the Import API, against a LIVE local stack.

Proves a working MVP of the three-resource Import API -- Projects, Batches and
Patches -- and exercises the corrected apply path (the four apply-path fixes on
this branch). Runs INSIDE the app container: it drives the HTTP API on
``localhost:8080`` and, because no runtime trigger yet applies a Patch (see the
GAP-1 finding below), drives the apply step in-process so the created/modified/
found outcome of a typed create, the all-or-nothing delete, and the edit
precondition can be asserted against the real infobase and import_item store.

What it covers (MVP core; spam/abuse/1M-cap deferred):
  1. Create a Project          -> 201 + Location
  2. Create a Batch in it      -> receipt + Location
  3. Submit a create, an edit, a delete (the shape the server accepts)
  4. Each lands in import_item with the status the policy dictates
  5. Fetch each resource back by id
  6. The ImportsAPIalpha gate: create public, edit/delete/typed alpha-only,
     delete always held for review (never auto-applied)
  7. Error cases return the right problem+json codes
  + Apply outcomes in-process: typed-create status mapping, delete atomicity,
    edit precondition/conflict
  + GAP-2: a field-by-field map of the published v2 schemata vs the runtime shape
  + GAP-1: the unified apply dispatch has no Patches trigger today

Exit code is non-zero if any check fails.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import jsonschema
import requests
import web
from referencing import Registry, Resource
from referencing.exceptions import NoSuchResource, Unresolvable

from infogami.utils.delegate import create_site
from openlibrary.accounts.model import generate_login_code_for_user
from openlibrary.config import load_config
from openlibrary.core import db
from openlibrary.core.imports.queue import IMPORT_ITEM_STATUSES, Batch, ImportItem
from openlibrary.utils.request_context import site as site_ctx

CONFIG = "/openlibrary/conf/openlibrary.yml"
BASE = "http://localhost:8080"
SCHEMATA = Path("/openlibrary/openlibrary/schemata/v2/ops")

# Hand-made accounts the harness provisions (idempotent); passwords are unused --
# the harness mints session cookies in-process rather than logging in over HTTP.
ADMIN = "openlibrary"  # seeded dev admin: privileged + import-exempt
ALPHA = "mvpalpha"  # ImportsAPIalpha member, not privileged, not exempt
PLAIN = "mvpplain"  # a plain account: neither alpha nor exempt

RUN = uuid.uuid4().hex[:8]  # unique per run, so re-runs never collide


# --- a tiny assertion harness ------------------------------------------------
class Checks:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def section(self, title: str) -> None:
        print(f"\n=== {title} ===")

    def ok(self, msg: str) -> None:
        self.passed += 1
        print(f"  PASS: {msg}")

    def bad(self, msg: str) -> None:
        self.failed += 1
        print(f"  FAIL: {msg}")

    def eq(self, label: str, got: Any, want: Any) -> bool:
        if got == want:
            self.ok(f"{label} = {got!r}")
            return True
        self.bad(f"{label}: got {got!r}, want {want!r}")
        return False

    def truthy(self, label: str, got: Any) -> bool:
        if got:
            self.ok(f"{label}: {got!r}")
            return True
        self.bad(f"{label}: {got!r}")
        return False


C = Checks()


# --- app context + helpers ---------------------------------------------------
def boot_admin():
    """Load config, create a site bound to this context, authenticate it as admin."""
    load_config(CONFIG)
    web.ctx.ip = "127.0.0.1"
    s = create_site()
    site_ctx.set(s)
    s._conn.set_auth_token(generate_login_code_for_user(ADMIN))
    return s


def mint_cookie(username: str) -> dict:
    """A valid session cookie for a provisioned account (signed, no login needed)."""
    return {"session": generate_login_code_for_user(username)}


def provision(site) -> None:
    """Register the two test accounts and the alpha usergroup, idempotently."""
    for username, email in ((ALPHA, f"{ALPHA}@example.com"), (PLAIN, f"{PLAIN}@example.com")):
        if site.get(f"/people/{username}") is None:
            site.register(username=username, email=email, password="mvp-e2e-pass", displayname=username)
            site.activate_account(username=username)
    site.save(
        {
            "key": "/usergroup/ImportsAPIalpha",
            "type": {"key": "/type/usergroup"},
            "members": [{"key": f"/people/{ALPHA}"}],
        },
        comment="mvp acceptance harness",
    )


def post_patch(body: dict, who: str, preview: bool = False) -> requests.Response:
    url = f"{BASE}/api/import/patches" + ("?preview=true" if preview else "")
    return requests.post(url, data=json.dumps(body), headers={"Content-Type": "application/json"}, cookies=mint_cookie(who), timeout=30)


def post_json(path: str, body: dict, who: str) -> requests.Response:
    return requests.post(f"{BASE}{path}", data=json.dumps(body), headers={"Content-Type": "application/json"}, cookies=mint_cookie(who), timeout=30)


def get_json(path: str, who: str) -> requests.Response:
    return requests.get(f"{BASE}{path}", cookies=mint_cookie(who), timeout=30)


def item_row(patch_id: int) -> dict | None:
    rows = db.query("SELECT * FROM import_item WHERE id=$id", vars={"id": patch_id})
    return rows[0] if rows else None


def row_key(patch_id: int) -> str:
    """The ol_key of an applied row (the row is expected to exist by this point)."""
    row = item_row(patch_id)
    assert row is not None
    return row["ol_key"]


def apply_in_process(patch_id: int) -> str | None:
    """Drive the unified apply path for one queued Patch; return its new row status.

    This is the single_import -> policy.apply dispatch the four apply-path fixes
    live in. Nothing applies a Patch at runtime yet (GAP-1), so the harness runs
    it directly, with the real infobase and import_item store.
    """
    row = item_row(patch_id)
    if row is None:
        return None
    ImportItem(row).single_import()
    fresh = item_row(patch_id)
    return fresh["status"] if fresh else None


# --- record shapes (the runtime envelope: {"patch": <record>, "uuid": ...}) ---
def create_record(tag: str) -> dict:
    """A public Book Record create (legacy add_book shape)."""
    return {
        "title": f"MVP Acceptance {tag}",
        "source_records": [f"mvp-e2e:{RUN}:{tag}"],
        "authors": [{"name": f"Harness Author {RUN}"}],
        "publishers": ["MVP Press"],
        "publish_date": "2026",
    }


def typed_create_record(tag: str) -> dict:
    """A typed create: rooted at /type/work (the alpha-gated apply_create_typed path)."""
    return {
        "type": {"key": "/type/work"},
        "title": f"Typed MVP {tag} {RUN}",
        "authors": [{"type": {"key": "/type/author"}, "name": f"Typed Author {RUN}"}],
    }


# =============================================================================
def main() -> int:
    site = boot_admin()
    provision(site)

    # --- 1. Create a Project -------------------------------------------------
    C.section("1. Create a Project (POST /api/import/projects)")
    r = post_json("/api/import/projects", {"name": f"mvp-proj-{RUN}"}, ADMIN)
    C.eq("status", r.status_code, 201)
    C.eq("Location", r.headers.get("Location"), f"/api/import/projects/{r.json().get('project_id')}")
    project_id = r.json().get("project_id")
    C.truthy("project_id", project_id)

    # --- 2. Create a Batch in it --------------------------------------------
    C.section("2. Create a Batch in the Project (POST /api/import/batches)")
    r = post_json("/api/import/batches", {"name": f"mvp-batch-{RUN}", "project_id": project_id}, ADMIN)
    C.eq("status", r.status_code, 201)
    batch_id = r.json().get("batch_id")
    C.truthy("batch_id", batch_id)
    C.eq("Location", r.headers.get("Location"), f"/api/import/batches/{batch_id}")

    # --- 3 & 4. Submit a create, an edit, a delete; each lands correctly -----
    C.section("3+4. Submit create/edit/delete and verify each lands in import_item")
    # create: public, not exempt -> needs_review
    r = post_patch({"patch": create_record("c1"), "uuid": f"{RUN}-c1"}, ALPHA)
    C.eq("create status", r.status_code, 201)
    create_pid = r.json().get("patch_id")
    C.eq("create row status", (item_row(create_pid) or {}).get("status"), "needs_review")
    # edit: alpha-only -> needs_review (targets a key; existence checked at apply)
    edit_body = {"patch": {"op": "edit", "work": "/works/OL1W", "based_on": 0, "add": {"subjects": ["Harness"]}}, "uuid": f"{RUN}-e1"}
    r = post_patch(edit_body, ALPHA)
    C.eq("edit status", r.status_code, 201)
    C.eq("edit row status", (item_row(r.json().get("patch_id")) or {}).get("status"), "needs_review")
    # delete: alpha-only, always review -> needs_review
    r = post_patch({"patch": {"op": "delete", "keys": ["/works/OL1W"]}, "uuid": f"{RUN}-d1"}, ALPHA)
    C.eq("delete status", r.status_code, 201)
    C.eq("delete row status", (item_row(r.json().get("patch_id")) or {}).get("status"), "needs_review")

    # --- 5. Fetch each resource back by id -----------------------------------
    C.section("5. Fetch Patch / Batch / Project back by id")
    r = get_json(f"/api/import/patches/{create_pid}", ALPHA)
    C.eq("GET patch status", r.status_code, 200)
    C.eq("GET patch id", r.json().get("patch_id") or r.json().get("id"), create_pid)
    r = get_json(f"/api/import/batches/{batch_id}", ADMIN)
    C.eq("GET batch status", r.status_code, 200)
    r = get_json(f"/api/import/projects/{project_id}", ADMIN)
    C.eq("GET project status", r.status_code, 200)
    C.truthy("project detail carries batches", "batches" in r.json())

    # --- 6. Permissions: the ImportsAPIalpha gate ----------------------------
    C.section("6. Permission gate (create public; edit/delete/typed alpha-only)")
    delete_body = {"patch": {"op": "delete", "keys": ["/works/OL1W"]}}
    typed_body = {"patch": typed_create_record("perm")}
    # plain account: create ok, edit/delete/typed forbidden
    C.eq("plain create", post_patch({"patch": create_record("perm-plain")}, PLAIN).status_code, 201)
    C.eq("plain delete -> 403", post_patch(delete_body, PLAIN).status_code, 403)
    C.eq("plain typed-create -> 403", post_patch(typed_body, PLAIN).status_code, 403)
    # alpha account: all allowed, each held for review
    r = post_patch(delete_body, ALPHA)
    C.eq("alpha delete -> 201", r.status_code, 201)
    C.eq("alpha delete held for review", r.json().get("status"), "needs_review")
    r = post_patch(typed_body, ALPHA)
    C.eq("alpha typed-create -> 201", r.status_code, 201)
    # admin is privileged + exempt but NOT alpha: the gate is alpha-specific, not privilege
    C.eq("admin delete -> 403 (privilege does not bypass the gate)", post_patch(delete_body, ADMIN).status_code, 403)
    # exempt create skips review -> pending (never auto-applied for non-exempt)
    r = post_patch({"patch": create_record("perm-admin")}, ADMIN)
    C.eq("exempt create lands pending", r.json().get("status"), "pending")

    # --- 7. Error cases return the right problem+json codes ------------------
    C.section("7. Error cases (problem+json)")
    r = post_json("/api/import/batches", {"project_id": 999999999}, ADMIN)
    C.eq("unknown project -> 404", r.status_code, 404)
    C.truthy("problem+json type", str(r.json().get("type")).startswith("https://"))
    r = post_patch({"patch": {"op": "delete"}}, ALPHA)  # delete without keys
    C.eq("bad delete schema -> 422", r.status_code, 422)
    C.eq("code delete-invalid", r.json().get("type", "").rsplit("/", 1)[-1], "delete-invalid")
    r = post_patch({"patch": {"op": "edit", "work": "/works/OL1W"}}, ALPHA)  # no verb
    C.eq("bad edit schema -> 422", r.status_code, 422)
    r = post_patch({"patch": create_record("preview")}, ALPHA, preview=True)  # a complete record: dry run writes nothing
    C.eq("create preview -> 200 (writes nothing)", r.status_code, 200)

    # --- Apply outcomes in-process (the corrected apply path) ----------------
    apply_outcomes(site)

    # --- Defect-1 invariant: no raw node status leaks into the row -----------
    defect1_invariant(batch_id)

    # --- GAP-2: the v2-schemata divergence map -------------------------------
    divergence_map()

    # --- GAP-1: the apply-wiring finding -------------------------------------
    gap1_finding()

    print(f"\n=== RESULT: {C.passed} passed, {C.failed} failed ===")
    return 1 if C.failed else 0


def apply_outcomes(site) -> None:
    """Drive the unified apply path in-process and assert each outcome."""
    C.section("Apply: typed-create status mapping (created / matched->found)")
    # First typed create of a novel work -> created
    rec = typed_create_record("apply")
    r = post_patch({"patch": rec, "uuid": f"{RUN}-tc-a"}, ALPHA)
    status = apply_in_process(r.json()["patch_id"])
    C.eq("novel typed create -> created", status, "created")
    C.truthy("status is a canonical import_item status", status in IMPORT_ITEM_STATUSES)
    # Re-submit the same work -> the matcher matches it -> mapped onto 'found'
    r = post_patch({"patch": rec, "uuid": f"{RUN}-tc-b"}, ALPHA)
    status = apply_in_process(r.json()["patch_id"])
    C.truthy("repeat typed create maps onto a canonical status", status in IMPORT_ITEM_STATUSES)
    C.truthy("repeat typed create is found/created/modified (never raw matched/referenced)", status in ("found", "created", "modified"))

    C.section("Apply: delete is all-or-nothing")
    # Create two real works to delete
    keys = []
    for tag in ("del-a", "del-b"):
        r = post_patch({"patch": typed_create_record(tag), "uuid": f"{RUN}-{tag}"}, ALPHA)
        apply_in_process(r.json()["patch_id"])
        keys.append(row_key(r.json()["patch_id"]))
    k1, k2 = keys
    # delete [existing, missing] -> nothing tombstoned
    r = post_patch({"patch": {"op": "delete", "keys": [k1, "/works/OL9999999W"]}, "uuid": f"{RUN}-del-mixed"}, ALPHA)
    apply_in_process(r.json()["patch_id"])
    C.truthy(f"mixed delete left {k1} intact (all-or-nothing)", _is_live(site, k1))
    # delete [existing, existing] -> both tombstoned
    r = post_patch({"patch": {"op": "delete", "keys": [k1, k2]}, "uuid": f"{RUN}-del-both"}, ALPHA)
    apply_in_process(r.json()["patch_id"])
    C.truthy(f"both {k1} and {k2} tombstoned", _is_deleted(site, k1) and _is_deleted(site, k2))

    C.section("Apply: edit precondition (clean apply, then stale-based_on conflict)")
    r = post_patch({"patch": typed_create_record("edit-target"), "uuid": f"{RUN}-et"}, ALPHA)
    apply_in_process(r.json()["patch_id"])
    work_key = row_key(r.json()["patch_id"])
    rev = site.get(work_key).revision
    # clean edit at the current revision -> modified
    r = post_patch({"patch": {"op": "edit", "work": work_key, "based_on": rev, "set": {"subtitle": "Edited by the harness"}}, "uuid": f"{RUN}-ed-clean"}, ALPHA)
    status = apply_in_process(r.json()["patch_id"])
    C.eq("clean edit -> modified", status, "modified")
    C.eq("subtitle changed", site.get(work_key).get("subtitle"), "Edited by the harness")
    # stale edit (based_on an older revision) -> conflict, routed back to needs_review, record unchanged
    r = post_patch({"patch": {"op": "edit", "work": work_key, "based_on": 1, "set": {"subtitle": "Stale overwrite"}}, "uuid": f"{RUN}-ed-stale"}, ALPHA)
    status = apply_in_process(r.json()["patch_id"])
    C.eq("stale edit -> needs_review (conflict)", status, "needs_review")
    C.eq("stale edit did not clobber subtitle", site.get(work_key).get("subtitle"), "Edited by the harness")


def defect1_invariant(batch_id: int) -> None:
    """Every applied typed-create row carries a canonical status, and the admin
    review-queue summary reads the batch without raising."""
    C.section("Defect-1 invariant: no raw node status in import_item; review queue reads clean")
    statuses = [row["status"] for row in db.query("SELECT status FROM import_item WHERE batch_id=$b", vars={"b": batch_id})]
    leaked = [s for s in statuses if s not in IMPORT_ITEM_STATUSES]
    C.eq("no out-of-vocabulary statuses leaked", leaked, [])
    try:
        total, _ = Batch.list_summaries()
        C.truthy(f"list_summaries() returns cleanly ({total} batches)", True)
    except Exception as e:  # noqa: BLE001
        C.bad(f"list_summaries() raised: {e!r}")


def _is_live(site, key: str) -> bool:
    doc = site.get(key)
    return doc is not None and doc.type.key != "/type/delete"


def _is_deleted(site, key: str) -> bool:
    doc = site.get(key)
    return doc is not None and doc.type.key == "/type/delete"


# --- GAP-2: published v2 schemata vs the runtime shape -----------------------
#: The field-by-field divergence, as read from the code (the normalization spec).
#: Each row: (aspect, published #15225 shape, runtime shape the server accepts).
DIVERGENCE = [
    ("envelope: record carrier", "`record` (the body)", "`patch` (the body)"),
    ("envelope: idempotency key", "`id` (top-level uuid)", "`uuid`"),
    ("envelope: operation", "`op` at the envelope level", "`op` read off the record itself"),
    ("envelope: metadata", "`@context`, `conformsTo`, `version`, `source_records`", "none consulted (ignored if sent)"),
    ("edit: change representation", "`operations`: RFC-6902 (test/replace/add/remove)", "#14750 IR verbs: `based_on` + `set`/`add`/`remove`/`unset`"),
    ("typed create: discriminator", "`op: create` + a typed `record.type`", "root `type` /type/{work,edition,author} (no `op` needed)"),
    ("delete: target", "`record.key` (single) + `reason`", "`keys` (a non-empty list)"),
]


def _validate_against_schema(op: str, example: dict) -> str:
    """Validate a published example against its v2 schema; return a short verdict.

    Resolves $refs from the files present in the ops/ dir. A ref to a file the
    published set does not ship (create.work/edition/author.schema.json) is a
    schema-completeness gap, reported as a note -- not a harness failure.
    """
    present = {p.name: json.loads(p.read_text()) for p in SCHEMATA.glob("*.json")}

    def retrieve(uri: str):
        if (name := uri.rsplit("/", 1)[-1]) in present:
            return Resource.from_contents(present[name])
        raise NoSuchResource(ref=uri)

    registry = Registry(retrieve=retrieve)
    schema = present[f"{op}.schema.json"]
    try:
        jsonschema.Draft202012Validator(schema, registry=registry).validate(example)
        return "conforms to its schema"
    except (NoSuchResource, Unresolvable) as e:
        return f"schema references a file the published set does not ship ({e.ref})"
    except jsonschema.ValidationError as e:
        return f"does NOT conform: {e.message}"


def divergence_map() -> None:
    """HEADLINE finding: a published v2 body does not round-trip through the server.

    For each op: confirm the example carries the v2 envelope, attempt to validate it
    against its published schema, and show the running server rejects that exact body.
    Then print the field-by-field map that a normalization step must bridge.
    """
    C.section("GAP-2 (HEADLINE): published v2 schemata vs the runtime shape")
    for op in ("create", "edit", "delete"):
        example = json.loads((SCHEMATA / "examples" / f"{op}.work.json").read_text())
        C.truthy(f"{op}: example is a published v2 envelope (conformsTo)", str(example.get("conformsTo", "")).endswith(f"ops/{op}.schema.json"))
        print(f"    note: {op} example {_validate_against_schema(op, example)}")
        # The same v2-shaped body, sent to the running server, is not accepted as-is.
        r = post_patch(example, ALPHA)
        C.truthy(f"{op}: server does NOT accept the raw v2 shape (needs normalization) -> {r.status_code}", r.status_code != 201)

    print("\n  Divergence map (published #15225 -> runtime; this IS the normalization spec):")
    for aspect, published, runtime in DIVERGENCE:
        print(f"    - {aspect}")
        print(f"        published: {published}")
        print(f"        runtime:   {runtime}")


def gap1_finding() -> None:
    C.section("GAP-1 finding: the unified apply dispatch has no Patches trigger")
    print(
        "  single_import() -> policy.apply (apply_create / apply_create_typed / apply_edit /\n"
        "  apply_delete) is the path the four apply-path fixes live in. Today nothing applies\n"
        "  a Patch through it at runtime:\n"
        "    - no review-approve endpoint flips needs_review -> applied (the resource surface\n"
        "      has no approve/reject route);\n"
        "    - the Courier (manage-imports do_import -> POST /api/import) applies via the legacy\n"
        "      importapi path, which never calls single_import;\n"
        "    - single_import()'s only runtime caller is import_first_staged, reached only by lazy\n"
        "      book-page access for staged amazon/idb/google_books rows -- never a Patch.\n"
        "  So Patches land needs_review and stop. A review-approve endpoint that drives\n"
        "  single_import is the missing MVP piece; this harness applies in-process to prove the\n"
        "  corrected apply outcomes until it exists."
    )


if __name__ == "__main__":
    sys.exit(main())

# Patches (edit submissions) — internals

> **Audience:** Open Library contributors / maintainers.
> **Status:** draft (tracks PR #14756 / issue #14750, part of epic #13775).
> **See also:** [`patches-api.md`](patches-api.md) (developer guide), [`add-book-internals.md`](add-book-internals.md), [`imports-oversight.md`](imports-oversight.md).

A **Patch** extends the batch submission system to accept *edits to existing records*, not just new imports. This note covers how it works behind the scenes; the API doc covers how to submit one.

## The queued artifact is the IR, not jsonpatch

We store **what the submitter meant** — a small value-level intent (the "IR") — in the import queue, *not* a frozen RFC 6902 JSON Patch.

Why: positional JSON Patch captured at submit time goes stale. A `{"op":"remove","path":"/subjects/3"}` frozen when the Patch was authored may point at a *different* subject by the time the Courier applies it, because the record moved on. Storing the value-level intent (`remove subject "Romance"`) lets us re-derive the right operation against whatever the record looks like at apply time.

## jsonpatch is generated fresh at apply time

At apply time we fetch the **live** record and generate RFC 6902 operations *fresh* from the IR against it, then apply them with the stock [`jsonpatch`](https://pypi.org/project/jsonpatch/) library — RFC 6902 is the canonical apply engine, we just drive it at the right moment. List operations are computed against the **live** list (not the `based_on` snapshot), so a concurrent addition by another editor survives.

## The verb → precondition → conflict mapping *is* the merge logic

There is no separate 3-way merge. Each verb asserts a precondition about the current record; checking it at apply time is the conflict detection:

| verb | precondition at apply | on violation |
|---|---|---|
| `add` (list) / `remove` (list) | none — idempotent | always applies (no-op if already present / already gone) |
| `add` (scalar) | field is still empty | **fail** (filled since `based_on`) |
| `set` | field still equals its `based_on` value | **fail** (changed since `based_on`) |
| `unset` | field still equals its `based_on` value | **fail** (changed since `based_on`) |

So: **list membership changes are idempotent and always apply regardless of version; single-value changes (`set`, `unset`, `add`-into-a-scalar) are version-guarded and fail rather than clobber.** For `set`/`unset` the "`based_on` value" is read from the historical revision (`site.get(key, revision=based_on)`). Refinement: if the field already equals the submitter's target value, that is a success/no-op, not a fail. A violation fails the whole Patch atomically — nothing is saved.

## Delta validation at apply

Validation runs against the published schemata twice: at submit (the touched fields' shapes) and at apply. The apply-time check validates **only the fields the Patch touched**, and reports only violations the Patch *introduces* (compared against the live value). A grandfathered, pre-existing schema violation in a field the Patch didn't touch must not strand an otherwise-valid edit (concrete case: editions with over-long `ocaid`s predating the schema's 50-char cap). The editable-field allowlist is **derived** from the schemata, not a hand-maintained denylist, so it can't drift from the types.

## Submit vs. apply (two phases)

A submit to `POST /api/import/patches` (`openlibrary/fastapi/imports/patches.py`) **validates then queues** — it does not apply. `detect_patch_kind` routes the envelope: an edit (a `based_on`/`set`/`add`/`remove`/`unset` shape) is validated up front with `validate_edit_submission` and then written, in the **same all-or-nothing transaction** as a create (`import_patches.submit_patches`), as an `import_item` at `needs_review`. A bad edit in a bulk submit fails the whole submit with zero writes, exactly like a bad create. `?preview=true` calls `preview_edit_submission` (the non-saving planner) and reports the would-be outcome. The *apply* — the precondition/conflict checks against the live record — happens later, at drain.

## The drain / Courier path

The review queue is drained by `scripts/manage-imports.py` (the Courier) → `do_import` → an HTTP `POST /api/import`. **This is the critical path**: the queue applies items over HTTP, *not* via `ImportItem.single_import` directly, so the Patch apply must be wired into `importapi.POST`. (The staged on-demand path through `single_import` is also wired.) So an edit submitted at `/api/import/patches` is *queued* there and *applied* when the Courier re-POSTs its stored IR to `/api/import`.

```
/import/batch/new (JSONL)  ──►  import_item rows (status=needs_review/pending)
        review / approve                        │
                                                ▼
   scripts/manage-imports.py (Courier) ──► POST /api/import ──► apply ──► Catalog
                                                │
                           modified / needs_review(conflict) / failed
```

## Where the code lives

| concern | location |
|---|---|
| IR detection, targeting, validation, the pure apply seam (`apply_patch`), `apply_edit_submission` | `openlibrary/core/imports/edit_submissions.py` |
| schema-derived allowlist + value/record validators (`jsonschema` + `referencing`) | `openlibrary/core/imports/edit_submissions.py` |
| batch ingest (detect + queue Patches, synthetic `edit:{key}:{hash}` id) | `openlibrary/core/batch_imports.py` |
| queue glue: `ImportItem.apply_edit` / `single_import` dispatch, status mapping | `openlibrary/core/imports/queue.py` |
| the `/api/import/patches` endpoint: kind dispatch, up-front edit validation, edit preview | `openlibrary/fastapi/imports/patches.py` |
| the shared non-saving planner (`_plan_edit_submission`) + `preview_edit_submission` | `openlibrary/core/imports/edit_submissions.py` |
| the `/api/import` apply step at drain (`_apply_edit_submission`) | `openlibrary/plugins/importapi/code.py` |

`apply_edit_submission` returns an `EditResult(outcome, key, message)` where `outcome ∈ {APPLIED, CONFLICT, MISSING, INVALID}`; the queue maps these to `modified` / `needs_review` (kept for rebase) / `failed`. Site access goes through the request-local `site` ContextVar (`openlibrary.utils.request_context`), not `web.ctx.site`.

## Scope (v1) and deferred

In: `set`/`add`/`remove`/`unset`; `work`/`edition`/`author`; scalar + scalar-list fields; conflict = fail (no auto-rebase); `jsonpatch` as the apply engine; schema allowlist; validate at submit + apply. **Object-array fields** (`authors`/`languages`/`links` — items resolve to an object schema, detected by `_list_item_kind`) are **rejected** for `add`/`remove`: the current dedup is full-value equality (`v not in live_list`), which is identity for strings but would silently duplicate an object submitted in a different shape (Guillermo #4). `unset` on them is allowed (clears the field). Deferred: identity-based dedup for object arrays (e.g. `languages`→item `key`, `work.authors`→`author.key`, `links`→`url`); field-level 3-way merge / auto-rebase; `move`/`copy`; per-field trust tiers; whole-list `set`; provenance labels (#14751).

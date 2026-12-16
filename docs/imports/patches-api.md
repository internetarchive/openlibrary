# Submitting Patches (edit submissions) — developer guide

> **Audience:** third-party developers (BookWorm producers, bots, partner tools).
> **Status:** live — create and edit Patches ship in Imports v1 (#14750, epic #13775).
> **See also:** [`api.md`](api.md) (new-record imports), [`patches-internals.md`](patches-internals.md) (how it works behind the scenes).

A **Patch** is a small, value-level description of a change you want made to an existing `work`, `edition`, or `author` in the Catalog. You submit what you *mean* (set this title, add these subjects); Open Library queues it, reviews it, and applies it later — surviving edits other people make in the meantime where it safely can, and failing cleanly where it can't. You never send raw JSON Patch (RFC 6902) yourself; see the internals doc for why.

## Endpoint

A Patch is submitted to the dedicated **`POST /api/import/patches`** endpoint. The service classifies each submission by **shape** — a Patch that names a `work`/`edition`/`author` target and carries verbs is an *edit*; a Book Record is a *create* — so creates and edits share one entry point.

| | |
|---|---|
| **Single Patch** | `POST /api/import/patches` with the Patch IR as the JSON body (`application/json`). Returns `201` with a `Location` to poll. |
| **Many Patches** | `POST /api/import/patches` with one Patch IR per line (`application/x-ndjson`); one receipt per line. A bad Patch fails the **whole** submit (all-or-nothing) — zero writes. |
| **Auth** | Any authenticated import account (archive.org S3 keys or a logged-in session). Unauthenticated requests get `401`. |
| **Queue / apply** | Each Patch lands in a Batch as `needs_review` for a human to approve; the Courier applies it later. An edit is validated at submit; its precondition/conflict checks run at apply. |
| **Preview** | Add `?preview=true` for a dry run: it validates and reports the would-be outcome (`applied`/`conflict`/`missing`/`invalid` for an edit) and writes nothing. |
| **Errors** | `problem+json` (RFC 9457). An invalid edit is `422` with `type … /edit-invalid`. |

> The legacy privileged `POST /api/import` (writes straight to the Catalog) is unchanged; Patches are the general, review-by-default path.

## The Patch IR

```json
{
  "work": "/works/OL123W",
  "based_on": 2,
  "set":    { "title": "Corrected Title" },
  "add":    { "subjects": ["Fiction", "Adventure"] },
  "remove": { "subjects": ["Romance"] },
  "unset":  { "subtitle": null }
}
```

- The **target field** is exactly one of `work`, `edition`, or `author`; its value is the record key, and it also names the type. (`edition` keys look like `/books/OL…M`.)
- `based_on` is the record **revision** you authored the Patch against. Required when you use `set` or `unset` (see conflicts). Optional for list-only Patches.
- Each verb maps a **field → value**. Omit the verbs you don't need.

## The four verbs

| verb | what it does | applies to |
|---|---|---|
| **add** | contribute *without clobbering*: append values to a list, or fill a scalar **only if it is currently empty** | list + scalar |
| **set** | deliberately overwrite a scalar | scalar only |
| **remove** | take a specific **value** out of a list | list only |
| **unset** | empty a whole field (list → `[]`, scalar → cleared) | list + scalar |

To replace a whole list, `unset` it then `add` the new values. (`set` on a list is rejected in v1.)

**v1 edits scalars and scalar lists.** `add`/`remove` apply to scalar fields and lists of strings/numbers (`subjects`, `isbn_13`, `publishers`, …). **Object-array** fields — `authors`, `languages`, `links` — are **not yet editable** via `add`/`remove`: a plain append would silently duplicate an entry submitted in a slightly different shape on retry, so until identity-based dedup lands they are rejected with a clear error. (`unset` on them is allowed — it clears the whole field.)

## Versioning and outcomes — what you get back

`based_on` is the revision you saw. At apply time each verb checks a **precondition** against the *current* record; that check is the conflict detection:

- **list `add` / `remove`** are idempotent and **always apply** regardless of version (a no-op if the value is already present / already gone). They append to / remove from the live list, so a concurrent addition by someone else is preserved.
- **`set`, `unset`, and `add`-into-a-scalar** are **version-guarded**: if the field changed since `based_on` (or a scalar you tried to `add` got filled), the Patch **fails** — it is "lost to another change" and never overwrites the other editor. If the field already equals the value you wanted, that's a success/no-op.

**Two phases.** A submit to `/api/import/patches` is *validated* then *queued* — you get `201` with the Patch at `needs_review`. The precondition/conflict checks above run later, when the Courier **applies** the approved Patch. So the version outcome lands on the Patch's status, which you poll with `GET /api/import/patches/{patch_id}`:

| apply outcome | Patch status | meaning |
|---|---|---|
| applied (incl. satisfied no-op) | `modified` | the edit was made (or already true) |
| conflict (lost to another change) | `needs_review` | version-guarded field changed since `based_on`; kept so it can be rebased/resubmitted |
| target missing / invalid result | `failed` | the record is gone, or the patch would produce an invalid record |

At **submit** you only see validation errors (an invalid IR is `422 … /edit-invalid`, with zero writes for the whole submit). A `?preview=true` dry run returns `200` with the would-be outcome without queuing anything:

```json
{"op": "edit", "key": "/works/OL123W", "status": "preview", "outcome": "applied", "message": "applied 1 op(s)"}
```

> The legacy privileged `POST /api/import` applies immediately and returns the outcome inline (`version-conflict` / `edit-target-missing` / `edit-invalid` as `400` problem bodies); it labels the changed record under `"edition"` for all types. The `/api/import/patches` path is the review-by-default route and is preferred.

## Editable fields and validation

The fields you may touch are **derived from the published schemata** (`openlibrary/schemata/{work,edition,author}.schema.json`) — structural fields (`key`, `type`, `revision`, `created`, …) are never editable. A Patch is validated twice:

1. **At submission:** the field must be editable for that type, and the value must have the right shape (e.g. `subjects` a list of strings, `number_of_pages` a number, `isbn_13` a list). Otherwise it's rejected immediately (`edit-invalid`).
2. **At apply:** only the fields the Patch *touched* must still validate — a pre-existing schema problem in a field you didn't touch won't block your Patch.

Common validation errors: `set.<field>: set is scalar-only…`, `remove.<field>: remove applies to list fields only`, `<verb>.<field>: not an editable field for <type>`, `` `based_on` version is required for set/unset ``.

## Worked examples

Fix a wrong title:
```json
{"edition": "/books/OL1M", "based_on": 4, "set": {"title": "The Right Title"}}
```
Add two subjects and drop a wrong one:
```json
{"work": "/works/OL1W", "add": {"subjects": ["Adventure", "Travel"]}, "remove": {"subjects": ["Cooking"]}}
```
Add a missing ISBN:
```json
{"edition": "/books/OL1M", "add": {"isbn_13": ["9780000000001"]}}
```
Correct a wrong ISBN (remove old, add new):
```json
{"edition": "/books/OL1M", "remove": {"isbn_13": ["9780000000000"]}, "add": {"isbn_13": ["9780000000001"]}}
```
Add a description (fills only if empty):
```json
{"work": "/works/OL1W", "add": {"description": "A sweeping tale…"}}
```
Remove a wrong publisher:
```json
{"edition": "/books/OL1M", "remove": {"publishers": ["Typo Press"]}}
```
Clear a field entirely:
```json
{"work": "/works/OL1W", "based_on": 7, "unset": {"subjects": null}}
```

## Scope (v1)

Verbs `set`/`add`/`remove`/`unset`; types `work`/`edition`/`author`; scalar and scalar-list fields; a conflict **fails** (no auto-rebase — resubmit against the new revision). Deferred: identity-based dedup for object-array fields (`authors`/`languages`/`links`), 3-way merge/auto-rebase, `move`/`copy`, per-field trust tiers, whole-list `set`.

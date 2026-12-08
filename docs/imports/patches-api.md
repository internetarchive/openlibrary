# Submitting Patches (edit submissions) — developer guide

> **Audience:** third-party developers (BookWorm producers, bots, partner tools).
> **Status:** draft (tracks PR #14756 / issue #14750, part of epic #13775).
> **See also:** [`api.md`](api.md) (new-record imports), [`patches-internals.md`](patches-internals.md) (how it works behind the scenes).

A **Patch** is a small, value-level description of a change you want made to an existing `work`, `edition`, or `author` in the Catalog. You submit what you *mean* (set this title, add these subjects); Open Library queues it, reviews it, and applies it later — surviving edits other people make in the meantime where it safely can, and failing cleanly where it can't. You never send raw JSON Patch (RFC 6902) yourself; see the internals doc for why.

## Endpoint

A Patch is submitted the same way a new-record import is, and is distinguished by its **shape** (it names a `work`/`edition`/`author` target and carries verbs), not by a separate URL.

| | |
|---|---|
| **Single Patch** | `POST /api/import` with the Patch IR as the JSON body. |
| **Many Patches** | `POST /import/batch/new` with one Patch IR per line (JSONL); they enter the review queue and the Courier applies them on approval. |
| **Auth** | Same authorization as the import API (Open Library import/write credentials). Unauthenticated requests get `403`. |
| **Preview** | Add `?preview=true` to `/api/import` to validate a Patch without applying it. |

> ⚠️ **Endpoint in transition:** the self-serve API has settled on a dedicated **`POST /api/import/patches`** (built in the create-patches workstream, PR #14957) as the home for Patches. Until this branch rebases onto that endpoint, Patches ride the existing `/api/import` (detected by payload shape); the apply engine is identical either way. This doc describes the current wiring and will switch to `/api/import/patches` on rebase.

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

Responses from `POST /api/import`:

| outcome | HTTP | body |
|---|---|---|
| applied | `200` | `{"success": true, "edition": {"key": "/works/OL123W", "status": "modified"}}` |
| preview OK | `200` | `{"success": true, "edit": {"key": "…", "status": "preview"}}` |
| conflict (lost to another change) | `400` | `{"success": false, "error_code": "version-conflict", "error": "…"}` |
| target missing | `400` | `{"success": false, "error_code": "edit-target-missing", …}` |
| invalid Patch / result | `400` | `{"success": false, "error_code": "edit-invalid", …}` |
| apply error | `400` | `{"success": false, "error_code": "edit-apply-error", …}` |

> The applied response currently labels the changed record under `"edition"` for all types (an artifact of sharing the import response shape). Treat `…["edition"]["key"]` as "the record that changed."

Via the **batch** path, the same outcomes map onto the queue row's status after the Courier drains it: `modified` (applied), `needs_review` (conflict — kept so it can be rebased), or `failed` (missing / invalid).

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

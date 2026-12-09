# Edit Patches (#14750) — live-stack e2e evidence

Captured **2026-12-08** against an isolated local Docker stack built from branch
`14750/feat/bookworm-edit-submissions`, rebased onto `imports-v1` after the
`core/imports/` + `fastapi/imports/` package merge (#14992). The edit engine now
lives at `openlibrary/core/imports/edit_submissions.py` and rides P1's
`/api/import/patches` endpoint (`openlibrary/fastapi/imports/patches.py`).
Re-runnable via [`edit_patches_e2e.sh`](edit_patches_e2e.sh).

The committed [`edit_patches_e2e.sh`](edit_patches_e2e.sh) is self-asserting; a fresh
run reports **12 passed, 0 failed** across the five scenarios below.

This proves the version-precondition / conflict model against **real infobase
versioning** — which unit tests cannot — by exercising the full path per scenario:

```
POST /api/import/patches → import_item(needs_review) → approve(pending)
  → Courier (manage-imports find_pending + do_import) → POST /api/import
  → apply_edit_submission → GET live record / queue row
```

Stack: isolated `COMPOSE_PROJECT_NAME`, web on `:8750`, **no solr/covers**
(unneeded for the apply path, and avoids host-port collisions). `OL_MOUNT_DIR` =
the worktree, so the running code is the branch (verified: `preview_edit_submission`
and the endpoint's `_validate_edit` are present in the container).

## Final queue outcomes (one row per submitted Patch)

```
 id | ia_id |  status  |        error        |   ol_key
----+-------+----------+---------------------+-------------
  1 | s1    | modified |                     | /books/OL1M
  2 | s2    | failed   | version-conflict    |
  3 | s3    | failed   | edit-target-missing |
  4 | s4a   | modified |                     | /books/OL1M
  5 | s4b   | modified |                     | /books/OL1M
```

## Scenario 1 — clean `set` applies, revision bumps

- **before** `/books/OL1M`: `title="Kabitā."`, `revision=1`
- submit `{"edition":"/books/OL1M","based_on":1,"set":{"title":"E2E Patched Title"}}`
  → `201` `{"patch_id":"1","status":"needs_review"}`
- approve → Courier drain → `POST /api/import` → `success: modified /books/OL1M`
- **after**: `title="E2E Patched Title"`, `revision=2`; queue row `modified`, `ol_key=/books/OL1M`

## Scenario 2 — stale `based_on` is a conflict, record NOT clobbered

- `/books/OL1M` now at `revision=2`, `title="E2E Patched Title"`
- submit `{"edition":"/books/OL1M","based_on":1,"set":{"title":"Stale Overwrite"}}`
  → `201` needs_review
- drain → `POST /api/import` → **`400 version-conflict`**:
  `set.title: changed since based_on (live 'E2E Patched Title' != base 'Kabitā.')`
- **after**: `title` still `"E2E Patched Title"`, `revision` still `2` (unchanged);
  queue row `failed` / `version-conflict`, `ol_key=NULL`. The stale edit was
  **rejected, not silently applied** — the apply compared the live value against the
  `based_on=1` revision value.

## Scenario 3 — missing target

- submit `{"edition":"/books/OL999999M","based_on":1,"set":{"title":"x"}}` → `201` needs_review
- drain → **`400 edit-target-missing`**: `no document at /books/OL999999M`
- queue row `failed` / `edit-target-missing`

## Scenario 4 — list `add` is version-independent and idempotent

- submit `{"edition":"/books/OL1M","add":{"publishers":["E2E Press"]}}` (no `based_on`)
  → drain → `modified`; **after**: `publishers=["E2E Press"]`, `revision=3`
- **resubmit the same add** → drain → `publishers` still `["E2E Press"]` (no duplicate)
  and `revision` still `3` (no bump): the second apply is a satisfied **no-op**.

## Scenario 5 — object-array `add` guarded at submit (Guillermo #4)

- submit `{"edition":"/books/OL1M","add":{"languages":[{"key":"/languages/eng"}]}}`
  → **`422`** problem+json
  `edit-invalid`: *"add.languages: add/remove on object-array fields requires a
  defined identity key; not yet supported for languages"*
- **zero writes**: no `import_item` row created. Object-array edits cannot silently
  duplicate entries; they are an explicit, guarded fast-follow.

## Notes

- Approval (`needs_review → pending`) is done with a direct status update, standing
  in for the human review step; the Courier drain and the apply are the real code.
- The Courier was driven with a valid dev session cookie (the dev `openlibrary`
  account), as the shared image's hardcoded `manage-imports` dev login
  (`openlibrary@example.com`) is not seeded here — a dev-credential detail, not the
  edit logic under test.
- The script adds `import_batch.project_id` (#14961) if the shared dev dump
  (`scripts/dev-instance/dev_db.pg_dump`) predates it: `schema.py`'s plain
  `CREATE TABLE` can't add a column to the already-loaded table, so a fresh dev
  stack otherwise 500s on *any* `/api/import/patches` submit (P1, not edit-specific).
  Flagged as an imports-v1 dev-provisioning fix; harmless on a current DB.
- Scenario 4's resubmit reports queue status `modified` even though nothing changed:
  a no-op apply returns `APPLIED` (changed=False) and saves nothing, so the record is
  untouched — idempotency is proven by the record (no duplicate, no revision bump),
  not by the cosmetic status label.

# Imports: the Patches / Batch-Import system (engine-side guide)

Audience: an engineer or agent who has to **operate, extend, or take over** this system.
It documents what happens **after** a Patch is submitted — the queue, the Courier, the
Catalog, and the decisions still open. For the *submitter's* view (patch types, how to POST,
schemas, examples) see the developer portal at **`/developers/imports`**; this file is the
other half.

Every claim is tagged so a reader can trust it:

- **[CURRENT]** implemented on `imports-v1` and verified.
- **[PARTIAL]** implemented but with a known defect — see the Gap Register at the bottom.
- **[PLANNED]** designed, not built.
- **[OPEN]** a real fork we have not decided; needs a ruling.

> This system is pre-1.0 and under active redesign. Where [CURRENT] and [PLANNED] disagree,
> the Gap Register is the source of truth for what actually runs today.

---

## 0. Component map (the canonical decomposition)

The system is six parts. The order is roughly how **much each changes** in the v2 effort and how
**consequential** it is to get right — later = more churn / higher stakes.

1. **Docs** — how everything works, patron-facing. Essentially *BookWorm's* docs (the part patrons
   use). At `/developers/imports`. *Changes a lot* — they describe the new v2 contract.
2. **Specification** — the machine-readable **schemata**: linked data, following standards, mapping
   to our record **`types`** and **`ops`** (see the DECIDED standard in §4: JSON-LD + JSON Schema +
   RFC 6902). This is v2's contract. *New.*
3. **BookWorm (system & API)** — submitting and queuing patches. Underlying logic is broadly fine
   as designed on this branch (modulo the correctness defects in §20). It defines:
   - a new **`bookworm` database** — added to the dockerfile beside the existing db for local dev;
     **does not affect production** (de-risked by the second-DB seam PoC, PR #15216).
   - its **tables** — `batches` (with **priority** and **flags**), `projects`, `patches`. The Feed
     Registry tables move here eventually.
   - the **Mungers** — our opds2 / oai-pmh / other parsing capabilities, cleanly organized. Stays
     in the OL codebase for now; long-term organization is open.
   - the **APIs** — the FastAPI endpoints patrons submit through.
   - the **UI** — batch-management interfaces. **Batches are public-readable by default**; a batch
     (or the Project that governs its creation) may mark a batch **`private`** — the edge case.
4. **Dispatcher** — `manage-imports` + ImportBot: how / when / **which** patches are selected from
   BookWorm and submitted for processing. *Gets complex:* it may read from **two** databases (v1
   `import_item`, v2 `bookworm`) with different conventions. **Decision: a shared base class
   implemented for V1 and V2**, switching to **v2-exclusive once legacy v1 is drained**; **all new
   submits go to v2** — including the legacy `/api/import` door, which normalizes into a v2 typed
   `create` (behavior-preserving, so unversioned legacy callers keep working). v1 `import_item` is
   **drain-only** (read until empty, then retired). (See §14 for priority-driven selection, and §15
   for the normalization/versioning decision.)
5. **Internal Import API** — the internal submission surface the Dispatcher drives. *Most
   consequential.*
6. **Catalog** — the actual import/edit rules and procedures (match-or-create, provenance, routing;
   §10–§11). *Most consequential and hardest.* Must be **exquisite**: clear, simple naming, the
   right abstractions, and tested with **real local e2e simulation of complicated imports** that
   verifies the outputs — not just unit tests.

Change-and-risk ranking (Mek): Docs are BookWorm-facing · BookWorm adopts the v2 spec (clean
linked data, standards, types+ops) · the BookWorm system/APIs land in OL's FastAPI and their logic
is broadly fine from this branch · the **Dispatcher** is the complex middle (two DBs → shared base
class → v2) · the **internal Import API + Catalog** are the most consequential and the hardest to
get right.

---

## 1. The shape of the system

```
          submit                          drain
 client ───────────▶  Patch Queue  ◀─────────────  the Courier
  (HTTP)              (Postgres:                   (manage-imports /
                       import_item,                 ImportBot, serial)
                       import_batch,                      │
                       import_projects)                   │ route by kind
                             ▲                            ▼
                             │                      the Catalog
            /api/import/patches  (new, typed)   (Works / Editions / Authors
            /api/import          (legacy book)   via add_book + infobase saves)
```

Two front doors, one queue, one drain:

- **`/api/import/patches`** [CURRENT] — the new API. Accepts typed **Patches** (create / edit
  / delete), gates them, and stages them into the queue.
- **`/api/import`** [CURRENT] — the **legacy** path ImportBot and partners already use. Accepts
  a single book **record** and runs it through `add_book.load`. Still the highest-volume door.
- **The Queue** [CURRENT] — three Postgres tables (`import_item`, `import_batch`,
  `import_projects`). A Patch becomes one `import_item` row.
- **The Courier** [CURRENT] — `manage-imports` / ImportBot, a **serial** worker that pulls
  queued rows and applies them to the Catalog. "Courier" and "ImportBot" are the same actor
  seen from two sides (the process vs the account).
- **The Catalog** [CURRENT] — Open Library's Works/Editions/Authors in infobase. All writes go
  through `add_book`'s matchers/builders or direct keyed infobase saves.

---

## 2. Vocabulary (the public contract — handle with care)

| Word | Meaning |
|---|---|
| **Patch** | One submission — the unit of contribution. Becomes one `import_item` row. |
| **operation** | What the Patch does: `create` / `edit` / `delete` (`move` reserved, 501). |
| **record** | The typed object the operation acts on (a Work/Edition/Author shape, or a book record for legacy create). |
| **type** | The record's `/type/{work,edition,author}` — drives typed routing and schema. |
| **Batch** | A group of Patches, for review/retry/dedup. One row in `import_batch`. |
| **Project** | A submitter's namespace that owns Batches and carries defaults. `import_projects`. |
| **Catalog** | The live Works/Editions/Authors graph. |
| **Courier** | The worker that drains the queue into the Catalog (a.k.a. ImportBot / manage-imports). |

**[OPEN] Vocabulary one-way door (rule before external devs depend on it):** today the word
"patch" is overloaded — it names both the whole submission *and* the record field inside it,
and some code/docs say "envelope." The proposed ratification: a **Patch** carries an
**operation** + a **record** of a **type**; **drop "envelope"**; **rename the submission's
`patch` field to `record`.** Renaming a published field later breaks consumers, so this is
decided now, not after launch.

---

## 3. Data model

### `import_item` — one row per Patch
Key columns (engine-relevant):
- `id` — the patch id (what a receipt calls `patch_id`).
- `batch_id` — FK to `import_batch`.
- `ia_id` — **[PARTIAL/legacy]** doubly-used: historically the IA source identifier; now also
  stores the client idempotency `uuid` for Patches. This overloading is exactly the legacy hack
  the v1/v2 fork (§4) exists to kill.
- `data` — JSONB: the submitted record (or legacy book record).
- `status` — the lifecycle state (§6). Validated against `IMPORT_ITEM_STATUSES` by some
  consumers, **not** on write — see Gap §1.1.
- `error` — **import-failure** reason only (why the pipeline choked). Do **not** overload it
  with moderation/flag reasons (§8).
- `ol_key` — the Catalog key the apply produced/touched.

### `import_batch`
Groups items; carries `submit_time`, `project_id`, status rollups. Batches **rotate** per
Project on a time cycle (`batch_cycle_seconds`, default 86400s / 1 day) — see §12/§13.

### `import_projects`
A submitter's namespace. `get_or_create_default` mints `"{owner}-default"`. Holds per-Project
config and (planned) defaults like `batch_priority` (§14). Submission without an explicit
Project lands in the owner's default Project's current Batch.

---

## 4. The v1 / v2 split and self-describing dispatch (the strategic direction) [PLANNED]

**The Catalog must not care about v1 vs v2.** A Patch is **self-describing**: it declares (via
linked data) the versioned spec it conforms to; the engine resolves that declaration → validates
→ the declared operation + type drive routing. "v1 vs v2" is therefore a **storage** detail,
never the dispatch key, and adding a v3 or a provider-specific schema never touches the
dispatcher. This is also "version the contract, not the folder."

**[DECIDED] the standard — linked data the standard way, keeping what we have (no RDF switch, no
rolled-own vocabulary):**
- **Self-description / entity model: JSON-LD.** Keep OL's typed JSON records; add a `@context`
  that maps our types/fields to **schema.org** (plus an OL namespace for the rest), with
  `@type` = the record type and `@id` = the OL key. Infobase's `/type/work` + key references
  already map onto `@type`/`@id`, so this is **additive** — a consumer that ignores the context
  still sees ordinary JSON, and one that understands it gets real linked data. This is also how a
  Patch declares its spec (§4 self-describing dispatch).
- **Shape validation: JSON Schema** (already in use, a literal standard, well-tooled). Not ShEx —
  too RDF-native and, in practice, thinly adopted even at Wikidata.
- **Edit operation: RFC 6902 JSON Patch** (`op`/`path`/`value`: add/remove/replace/move/copy/
  test), replacing the bespoke `set/add/remove/unset` verbs. Standard, not rolled-own.
- **Provenance: keep `source_records`** as-is (required), surfaced as a provenance property in the
  `@context`. No statement-level-reference re-model (that was the RDF can of worms we are not
  opening).

Net: a clear, standards-based linked-data API built from the catalog we already have — not a
re-architecture. See issue #13775.

The intended storage evolution, and the lens for most "right way vs legacy" decisions:

- **v1 = today's `import_item`** — the **book/import schema only** (the legacy `add_book`
  record). Keep it as-is for the high-volume legacy path. Its `ia_id` hack stays where it is.
- **v2 = BookWorm tables** — the new **typed Patch** world (create/edit/delete, all types).
  Clean models, **no `ia_id`**: idempotency, provenance, and source identity each get their own
  real column instead of being smuggled through `ia_id`.

Why this simplifies things rather than complicating them:
- It **namespaces by era**: v1 never has to learn the patch types; v2 never inherits the book
  record's constraints. No single table trying to be both.
- It makes **"its own database" (one-way door §A)** natural: v2 tables move to a separate DB
  with **no cross-DB FK/join** — Catalog references are **key-strings only**. Do this at the
  seam, not later.
- It lets us drop `ia_id` and model **idempotency** and **provenance** correctly (§11, §12).

**Second database (same cluster for now) [PLANNED / PoC in progress].** v2 tables live in their
own logical Postgres **database**, reached through a config-driven second DSN/pool in
`core/async_db.py` (a PoC proves the seam). Same cluster for now; a separate *instance* later is
then a config lift, not a rewrite — **provided** we hold the boundary: **key-string references
only, no cross-DB FK or join.** What a same-cluster second DB does and does not buy, stated
honestly:
- **Isolates:** locks/transactions (you cannot lock across databases), connection pools, schema/
  migrations, and backup granularity. Throttle via a **connection cap** (`ALTER DATABASE …
  CONNECTION LIMIT` / a small dedicated pool).
- **Does NOT isolate:** WAL, shared_buffers, disk IO, CPU, autovacuum — those are cluster-wide, so
  an import write-burst can still pressure production OL. Postgres has **no per-database IO/CPU
  priority**. The real throttle is **application-level pacing of the (serial) Courier** to a
  write-rate budget (§14), plus the connection cap. A separate instance is the escalation when
  prod latency is genuinely threatened.
- **Backups:** a separate DB must be added to the dump step explicitly — an **ops/olsystem change
  (not this engine's)**; the PoC identifies the exact script + line and flags it, and does not
  touch prod backup config.

**[DECIDED] coexistence (Mek 2026-12-15):** **all front doors write v2** — the legacy `/api/import`
door normalizes its book record into a v2 typed `create` (behavior-preserving, so unversioned
legacy callers keep working unchanged; versioning/deprecation policy in §15). There is **no
v2-vs-v1 write fork**: v1 `import_item` is drain-only,
read by the Courier until the existing rows are gone, then retired. The Dispatcher keeps a shared
base class whose **V1 implementation is read/drain-only and whose V2 implementation is the sole
write target.** The decomposition's first move is still a **repository seam** in front of
`import_item` — `core/imports/patches.py` runs **raw SQL directly against the table** today — both
because the drain path must read through it and because that seam is where the second (bookworm)
DSN is wired in.

---

## 5. Submission path (brief — the portal has the rest)

`POST /api/import/patches` → authenticate (IA S3 keys or logged-in session) → parse one or more
Patches → per-Patch: `detect_patch_kind` → policy lookup → schema validation → access/review
gate → stage an `import_item` row (status `needs_review` or `pending`, §6/§8). A `?preview=true`
dry-run resolves the plan and writes nothing. The response is a receipt per Patch
({patch_id, status, …}).

`detect_patch_kind` [CURRENT, with a footgun]: explicit `op` wins; else a root
`/type/{work,edition,author}` ⇒ typed create; else presence of edit verb keys
(`set/add/remove/unset/based_on`) ⇒ edit; else a plain book record ⇒ public create.
**[OPEN/footgun]** `create` and typed-`create` are the *same wire op*, disambiguated only by
whether the root carries a `type`; a public submitter who includes a stray `type` is silently
rerouted to the alpha-gated typed path and gets a 403 with no hint. Classifying `edit` by mere
key-presence is likewise hard to predict. Consider explicit `op` required for v2.

---

## 6. What happens after submit: the status lifecycle [PARTIAL]

Canonical statuses (`IMPORT_ITEM_STATUSES`): `staged`, `needs_review`, `pending`, `processing`,
`found`, `created`, `modified`, `failed`.

```
 submit ─▶ needs_review ──(human approves)──▶ pending ─▶ processing ─▶ created|modified|found
            │  (or)                                         │
            └── pending (exempt create only, §8)            └─▶ failed (error set)
```

- `needs_review` — awaiting a human. The default for everything except an exempt account's
  plain create.
- `pending` — approved / auto-approved; queued for the Courier.
- `processing` — the Courier holds it (via `SELECT … FOR UPDATE`).
- `created` / `modified` / `found` — terminal success.
- `failed` — terminal failure; `error` says why (import failure, not moderation).

**[GAP §1.1 — must fix] status-vocabulary drift.** The typed-create engine resolves each node
to `created|modified|matched|referenced`, and `apply_create_typed` writes the **root node's**
status straight into `import_item.status`. `matched` and `referenced` are **not** in
`IMPORT_ITEM_STATUSES`; `set_status` doesn't validate, but `list_summaries` raises `ValueError`
on them — so filtering the admin queue by those rows **500s**, and an e2e test currently asserts
the broken value. Fix: map typed outcomes onto the terminal column vocab
(`created`/`modified`/`found`) and keep the richer `matched`/`referenced` distinction in the
**receipt**, not the status column. See §10 for why that distinction matters.

**[PLANNED] disposition is a second axis, not a status.** A `rejected` outcome and a `flagged`
mark are moderation **dispositions**, orthogonal to the lifecycle status (a `created` record can
still be flagged later). Model them as `disposition` + `disposition_reason` (enum:
spam/security/low_quality/duplicate/policy/other) + `disposition_note` — **never** on `error`.
Both the automated gate (§8) and the human flag write the same disposition.

---

## 7. Validation [CURRENT]

Each kind validates its record against a published JSON Schema before staging
(`openlibrary/schemata/`), `additionalProperties:false`, value-types via `$ref` to the base
entity schemas. Legacy create validates via the existing import validator. Reference nodes
(with a `key`) may carry only `{type, key}` (+ role) — extra content fields are rejected (use
`edit`). **[PLANNED] schemata shape:** collapse the hand-written `create.{work,edition,author}`
cross-product into two axes — **types** (what a Work is) and **operations** (what create/edit/
delete do) — one `ops/` folder, existing type schemas left in place (moving them breaks `$ref`s).

---

## 8. Access, review, exemption, and the one auto-apply path [CURRENT + PARTIAL]

This is the security-critical core. **The only path that reaches the live Catalog without a
human is an *import-exempt* account's `create`** (`submit_status`: `UNLESS_EXEMPT` + exempt ⇒
`pending` ⇒ Courier). Everything else — every non-exempt account, and every edit/delete/typed-
create — lands `needs_review`.

- **Access gate:** `edit`, `delete`, typed-`create` are fail-closed to the **`ImportsAPIalpha`**
  usergroup (currently a handful of accounts). `is_usergroup_member` returns `False` for a
  missing group (fail-closed). **[GAP]** the usergroup object is created **by hand in prod** —
  an undocumented manual-DDL dependency; document and/or codify it.
- **Review:** `delete` is **always** `needs_review`, no exemption for anyone. `create` is
  `needs_review` unless the account is import-exempt.
- **One declarative matrix:** `core/imports/policy.py` `POLICIES` maps kind → access / review /
  apply. It is meant to be the single source for who-may-submit, what-status, validate, preview,
  and apply. **[GAP, DRY]** the FastAPI router still keeps parallel `_VALIDATORS`/`_PREVIEWERS`
  dicts beside the matrix — fold them in.

**[GAP §1.6 — must fix] the apply-time gate is missing.** `single_import` now routes **every**
queued row through `detect_patch_kind` → policy → apply. The alpha access gate is enforced at
**submit** only, **not at apply**. A legacy/stored row whose JSON happens to trip
`detect_patch_kind` into edit/typed/delete is dispatched to a different apply path than before,
with no re-check. Before this drains prod it needs an explicit **"legacy rows are always
`create`"** guard (or a migration arg).

**[PLANNED] exemption promotion (the human side):** an admin "approve/pass this account" action
on a Batch that (a) approves the Batch's account, (b) clears all its `needs_review` items, and
(c) adds the account to the exempt list going forward. This *is* how patrons get marked exempt —
and because exempt = the one auto-apply path, it is an admin-only, **auditable** privilege grant.

---

## 9. Spam / security / validation / DDoS prevention [PLANNED]

No per-account import rate limit exists today. The design (one chokepoint at the `submit_status`
seam, matrix-driven):

- **Rate / quota** — per-account, per-window caps; separate counters for patches / batches /
  projects; a cap on *open (unreviewed)* items per account so one actor can't make the queue
  unbounded. Over cap ⇒ reject (429).
- **Provenance** — an exempt `create` with no credible `source_records` is **downgraded to
  `needs_review`**, not auto-applied. Feed-registry/ImportBot batches are trusted by construction.
- **Content heuristics** — cheap, deterministic pre-apply checks (field-length bounds, control
  chars, link-spam, near-duplicate flood). Junk ⇒ reject; borderline ⇒ force-review.
- **WAF** — ModSecurity/CRS rules matched specifically to `POST /api/import/*` (we already run a
  WAF for openlibrary.org; extend it to this surface).

**Governing principle:** *the gate degrades exempt→needs_review rather than hard-rejecting* — it
fails to the human review backstop, **never silently to the Catalog**. Low false-positive, reuses
the backstop already in the code. Hard-reject is reserved for volume (rate) and unambiguous junk.
The human counterpart is the **flag** disposition (§6); gate and flag share one disposition path.

---

## 10. Matching and "Doing The Right Thing" in the Catalog [PARTIAL]

The typed-create engine is **`add_book` generalized**, not a second create path: it reuses
`add_book`'s matchers (`author_import_record_to_author`, `find_matching_work`,
`build_pool`+`find_match`) in dependency order (authors → work → editions) and writes via its
builders (`new_work`, `import_record_to_edition`). Match-or-create is **inherited**:

- new node (no key) ⇒ minted + linked; existing (has key) ⇒ **referenced**.
- a matched Work gains the create's new subjects ⇒ **modified** (mirrors `add_book.load_data`).
- per-node outcome ∈ `created | modified | matched | referenced` (this is the Catalog's real
  answer, and why §6 keeps it in the receipt even though the status column can't hold it).
- the whole resolved tree is **one `save_many`** — atomic (matches add nothing; creates/mods
  apply together, all-or-nothing).

**[GAP §1.5] title-only Works always create.** `find_matching_work` is only attempted when
authors are present; a Work create with no authors **always mints a new Work** even if an
identical one exists — a duplication path in a system whose premise is dedup-on-import. Needs a
title-based match or an explicit "create anyway" policy choice (one-way door §D: unmatchable
must be a *visible* decision, never a silent default).

---

## 11. Provenance / `source_records` [PARTIAL]

`source_records` is mandatory on import and propagated as `add_book` does (created author gets
`source_records[0]`; edition carries/merges). It is what OL relies on for trust, attribution,
and dedup — and **cannot be backfilled**, so it is a one-way door (§C).

**[GAP §1.4] edition-less creates have no provenance anchor.** `_source_of` returns `None` when
the tree has no edition, so an **author-rooted or work-rooted create with no editions produces
records with no `source_records`**. Shipped as an `XXX` in v1.

**[DECIDED v2 — Mek 2026-12-15] provenance lives on the Patch header and is stamped onto every
created record.** `source_records` is **required at submission** (the Patch header, every op), and
the engine **stamps it onto each node it creates** — rather than deriving per-node provenance from
whichever edition happened to be present. This structurally closes §1.4: an author- or work-rooted
create has an anchor because the header always carries one. Why it must be lifted onto the
permanent record: the **staged Patch data is transient** — it is drained and discarded — so
`source_records` has to be copied onto the durable catalog record or the lineage is lost.

The three provenance axes are distinct — don't conflate them:
- **`source_records` on the record** — lineage + dedup. The **only true one-way door** of the
  three (can't be backfilled); this is the one the schema enforces.
- **changeset author** — *who* made the change (eventually the real end user, not ImportBot).
- **account / project / batch / `id` (UUID)** — the BookWorm audit trail.

---

## 12. Idempotency and dedup [PARTIAL]

A client sends a `uuid` as the idempotency key; it is stored in `ia_id` and deduped with
`ON CONFLICT (batch_id, ia_id) DO NOTHING`.

**[GAP §1.3] idempotency is only within one Batch.** Because Batches rotate per Project every
`batch_cycle_seconds` (default 1 day), the **same `uuid` retried after a cycle boundary lands in
a new Batch and is inserted again** — a duplicate Patch, despite the "idempotency key" label.
Fix: scope dedup **per-submitter** (not per-batch), or document the window prominently. v2 gives
idempotency its own column with the right uniqueness scope.

---

## 13. Batch sizing, roll-over, and typing by operation [OPEN]

Mek's open questions, captured for decision:

- **Too-large batches / performance** — [OPEN] should a Batch that grows past a threshold
  **auto roll over** to a suffixed sibling Batch (e.g. `name`, `name-2`)? Leaning yes: a hard
  size cap per Batch with automatic roll-over keeps review and drain tractable and bounds the
  blast radius of any single Batch. Needs a cap value and a naming rule.
- **Wholesale approval across mixed operations** — [OPEN] a reviewer "approve this Batch"
  action is dangerous if the Batch mixes `create`/`edit`/`delete`. Proposal: **Batches are typed
  by operation** (a Batch holds one operation kind), so "approve the Batch" has one clear
  meaning and a `delete` can never ride in on a `create` approval. This pairs with the
  disposition model (§6) and the review workflow (§8).
- These two interact: operation-typed Batches + size-capped roll-over = the review unit is small
  and homogeneous.

---

## 14. Priority and how the Courier drains [PLANNED]

A `batch_priority` on the Project (new Batches inherit it; a Batch may override). Scale 0–5,
0 = highest:

- **0 — preemptive/exclusive:** any pending priority-0 drains *alone* until empty (ops/emergency).
- **1–4 — weighted fair share:** weights `{1:8, 2:4, 3:2, 4:1}` (each step halves), FIFO within a
  level. All-present shares ≈ 53 / 27 / 13 / 7%; no 1–4 level starves.
- **5 — last resort:** never selected while any 0–4 work is pending.
- **Defaults:** user/Project = **3**; **Amazon/affiliate bulk = 5** (can never starve partner or
  user imports — this is the fix for "200k Amazon records overwhelmed the drain and blocked
  partners"); ops = 0; 1–2 reserved for partner SLAs / time-sensitive feeds.

**Drain algorithm (Courier / manage-imports / ImportBot):** per cycle, select a level
(p0 exclusive → weighted-random among non-empty 1–4 → p5), pick the oldest `pending` Batch at
that level (FIFO), then for each item **route by kind** through the same policy dispatch as
submit: `getattr(self, policy_for(detect_patch_kind(record)).apply)(record)`. The Courier is
**serial** — one row at a time, `FOR UPDATE` held — which is what makes the edit TOCTOU safe (§17).

---

## 15. ImportBot and `/api/import` (the legacy door) [CURRENT + DECIDED]

`/api/import` is the existing single-record book import (ImportBot, partners, the affiliate
server, feed registry all use it). It runs `add_book.load` directly. Going forward it **must not**
be a bypass: the same **anti-spam, provenance, validation, and access checks** (§8, §9) have to
apply to `/api/import`, not only to `/api/import/patches` — otherwise the gate is theater.

**[DECIDED] v1 vs v2 routing at this door (Mek 2026-12-15):** a record arriving at `/api/import`
is **normalized into a v2 typed `create` and goes through the one engine.** New writes flow to v2;
v1 `import_item` is **drain-only** — the Courier reads existing queued rows until they are gone,
but nothing new is written as v1. End-state: **one apply engine, many front doors.**

**[DECIDED] Versioning & deprecation policy (Mek 2026-12-15).** The one-way-door risk is *silent*
reinterpretation — a caller keeps hitting the same door and gets new semantics underneath it with
no notice. The policy forbids that:

1. **Unversioned pins to the version current when the integration was written** (legacy semantics
   preserved) — it is **not** floated to "latest." New behavior is **opt-in**: a caller gets it by
   pinning a newer version or by moving to the new `/api/import/patches` door.
2. **Breaking changes ship as an explicit deprecation + sunset** of a *named* endpoint/version with
   an announced end-of-life, and its callers are migrated deliberately — **never** by silently
   advancing "latest" under existing callers. Explicit, announced breaking is fine (good, even, at
   low usage); silent breaking is the trap.
3. The two legacy doors are treated **differently** because they are different:
   - **`/batch/new`** → **deprecate, announce, and sunset** in favor of the typed schema. Low usage
     makes this cheap and clean. This is the **first planned sunset** — the one intended breaking
     change.
   - the high-volume **`/api/import`** book door → **kept working via normalization** into a v2
     typed `create`. It is *normalized, not silently reinterpreted*, and not sunset (yet); it can
     get its own deprecation track later, on its *own announced timeline*, never as a side effect
     of a version default moving.

**[DECIDED] Synchronous contract preserved.** `/api/import` answers **synchronously** today
(`add_book.load` returns a created/matched result inline; partners depend on it). Normalizing it to
a v2 typed `create` **must preserve that synchronous response** — normalize-then-apply inline, not
enqueue-and-return. The queue/`import_item` path (§1) is for *batch* submissions; the single-record
legacy door stays request-synchronous. (Resolves the §1-diagram vs §15 wording contradiction: the
single `/api/import` record is applied synchronously, not drained from the queue.)

---

## 16. Stale patches [PARTIAL]

- **Edits** carry a `based_on` precondition [CURRENT]: the Courier re-reads the target at apply
  time and holds the patch for review (does not silently clobber) if the record moved under it.
  This is the main staleness guard.
- **Creates/matches** have no explicit staleness token; match-or-create re-runs against the live
  Catalog at apply time, so a record that became a match between submit and apply resolves to
  `matched`/`modified` correctly rather than duplicating — *except* for the §1.5 title-only gap.
- **[PLANNED]** a `rejected` disposition (§6) gives reviewers a terminal "this is stale / wrong"
  outcome distinct from `failed`.
- **[OPEN]** should Patches **expire** (auto-reject `needs_review` items older than N days) so the
  queue doesn't accumulate stale proposals indefinitely? Likely yes, with a generous N.

---

## 17. Concurrency [CURRENT, documented-not-tested]

- Per-account/Project serialization via `SELECT … FOR UPDATE` on the Project row across a bulk
  submit (a per-account throughput ceiling — intentional).
- The Courier is **serial**, which is the assumption that makes the edit read-plan-write window
  (a TOCTOU that `based_on` narrows but does not close) safe. **[GAP]** this serial assumption is
  asserted in prose and **has no test** — if the Courier is ever parallelized, edits need a
  revision-guarded write.

---

## 18. Observability [PLANNED — and a hard lesson]

Treat "is it actually running?" as a first-class requirement. The BWB monthly import silently
produced nothing for months because a cron had no `set -e` and its monitor stayed green on a
403. The same failure mode threatens this system: a drain that stops, or a gate that rejects
everything, must **page**, not fail green. Needs: a heartbeat/last-success metric per
front-door and per Project drain, an alert on drain-rate dropping to zero, and dashboards that
read from the status column (which §1.1 currently corrupts).

---

## 19. Testing: what exists and what to trust [PARTIAL]

The suite is large (~3k lines) and some is real Postgres integration. But:
- **[GAP]** the "end-to-end" test runs the **submit** half on Postgres and the **apply** half on
  **SQLite** as separate fixtures; the queue hand-off is simulated, not exercised. "Runs the whole
  pipeline" overstates it.
- **[GAP]** tests hand-maintain a parallel DDL (`status text`, no constraint) instead of loading
  the real schema — which is exactly how §1.1's vocabulary drift slipped through.
- **[GAP]** no negative/partial-failure tests for the cases that matter: `apply_delete` partial
  failure (§1.2), provenance-less create (§1.4), title-only Work dup (§1.5), legacy-row
  misclassification (§1.6), idempotency across a batch cycle (§1.3).
- Rule for this system: **a green suite is not proof; check the invariant.** (This file exists
  partly because that lesson was learned the hard way.)

### 19.1 BookWorm v2 acceptance harness — the definition of done [PLANNED]

Unit tests are not how we decide the v2 system works. When we believe it does, the acceptance
step (Mek 2026-12-15) is: **spin up a dedicated worktree and run a script that submits, end to
end, many complicated Patches of varied types against the real BookWorm API**, and asserts the
whole pipeline — not the simulated hand-off of §19. The harness must verify:

- **Landing:** submitted Patches land in the **new `bookworm` database** (not the legacy
  `import_item` tables).
- **Objects:** Projects, Batches, and Patches all create/read/update correctly end to end.
- **Permissions:** the access/review matrix is enforced (alpha gating, exempt-create, anonymous =
  always needs_review, delete = always review).
- **Validation:** schema validation from the v2 schemata is actually enforced (bad Patches
  rejected with the right error).
- **Abuse:** spam and security-exploit inputs are detected and gated.
- **Priority & flagging:** the priority (0–5) and flag/disposition rules are honoured.
- **Delete:** `delete` Patches are properly **staged for review**, never auto-applied.
- **Catalog:** the Catalog handles the resulting books correctly (match-or-create, provenance,
  no duplication).
- **Parity (legacy-door normalization):** the same legacy record, run through today's
  `add_book.load` **vs** normalized-to-v2-typed-`create`, produces an **identical catalog result**
  — a differential assertion, because the v2 path *can* diverge (§1.5's title-only-Work always-create
  is proof). This is the gate that makes "normalize `/api/import` into v2" safe to flip.
- **Edit conflicts:** stale/conflicting edits are caught (the `test`/precondition path) and held,
  not clobbered.
- **Errors:** error and partial-failure cases are handled sensibly and return the right status
  codes and bodies.
- **API coverage:** the new BookWorm endpoints are broadly covered and match the published
  **OpenAPI** spec.
- **Limits:** batch-size limits hold — a single Batch cannot exceed ~**1M items**.

This harness is the gate for the Catalog/internal-API components (§0 parts 5–6) and the last step
before we call v2 done. It is run from its own worktree, not the unit suite.

---

## 20. Gap Register (the handoff checklist)

Correctness defects — fix before anything merges:

| # | Gap | Where | Fix |
|---|---|---|---|
| 1.1 | `matched`/`referenced` written to `import_item.status`, not in vocab → admin 500 | `queue.py apply_create_typed`, `typed_creates.py` | map to `created/modified/found`; keep rich status in receipt; rewrite the asserting test |
| 1.2 | `apply_delete` claims atomic, is a per-record save loop (no txn) | `deletions.py` | one transaction, or drop the claim; warn on dangling refs |
| 1.3 | idempotency only within a Batch; Batches rotate daily | `patches.py`, `projects.py` | dedup per-submitter, or document the window |
| 1.6 | apply-time has no access re-check; legacy rows can misclassify on drain | `queue.py single_import` | "legacy rows always `create`" guard before draining prod |

Data-quality / design gaps:

| # | Gap | Fix |
|---|---|---|
| 1.4 | edition-less typed create has no `source_records` (shipped as `XXX`) | refuse provenance-less creates until settled |
| 1.5 | title-only Work always creates (no author ⇒ no match attempt) | title-based match or explicit "create anyway" policy |

One-way doors (need a ruling — expensive/impossible to reverse):

| Door | Decision |
|---|---|
| A. Data boundary | v2 tables in their own DB; **no** cross-DB FK/join; Catalog refs by key-string only; repository seam in front of `import_item` in the first PR |
| B. Vocabulary | ratify Patch/operation/record/type; drop "envelope"; rename `patch` field → `record` |
| C. Provenance | enforce — refuse provenance-less creates |
| D. Explicit matching | unmatchable ⇒ a visible policy choice, never a silent default |

Open questions (decide, lower stakes): batch size cap + auto roll-over (§13) · Batches typed by
operation (§13) · patch expiry (§16) · `/api/import` v1-vs-v2 normalization (§15) · usergroup
codified vs manual prod DDL (§8).

Process: the branch is an epic (71 ahead / 225 behind master, no PR). Disposition — decompose
into revertable PRs (core API+policy / typed-create / edit / delete / portal), rebased onto
master, defects blocked with negative tests, portal right-sized, review scaffolding scrubbed.

---

## Where things live

| Thing | File |
|---|---|
| Policy matrix (access/review/apply/validate) | `core/imports/policy.py` |
| Queue + Courier apply methods | `core/imports/queue.py` |
| Typed-create engine (match-or-create) | `core/imports/typed_creates.py` |
| Edit IR (verbs, `based_on`) | `core/imports/edit_submissions.py` |
| Delete | `core/imports/deletions.py` |
| Patch staging + raw SQL on `import_item` | `core/imports/patches.py` |
| Projects + default/cycle | `core/imports/projects.py` |
| Batches | `core/imports/batches.py` |
| HTTP routers | `openlibrary/fastapi/imports/*.py` |
| Schemas | `openlibrary/schemata/` |
| Submitter-facing docs | `/developers/imports` + `docs/imports/` |
| The umbrella epic + live tracker | issue #13775 |
```

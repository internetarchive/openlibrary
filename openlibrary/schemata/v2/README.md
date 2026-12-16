# Open Library v2 import Patches — the specification (`schemata/v2/`)

This folder is the **machine-readable v2 contract** (component 2 of the imports
decomposition — see `openlibrary/core/imports/README.md` §0). It is linked data built
from the records Open Library already has: JSON-LD for self-description, JSON Schema for
shape, RFC 6902 for edits. It is **additive** — a consumer that ignores the context sees
ordinary Open Library JSON.

The existing per-type schemas (`work.schema.json`, `edition.schema.json`,
`author.schema.json`, `shared_definitions.json`) and the v1 typed-create schemas
(`create.*.json`) stay exactly where they are and are reused by `$ref`. v1 is frozen;
this folder is the new system beside it.

The v2 artifacts live under `schemata/v2/`, with the operation schemas grouped in
`schemata/v2/ops/`. Their **public IRIs are version-namespaced** and match the repo path, so
no serving alias is needed: the context is
`https://openlibrary.org/schemata/v2/context.jsonld` and each operation schema is
`https://openlibrary.org/schemata/v2/ops/<op>.schema.json`. A version-namespaced identifier
is the right long-lived contract id given the versioning policy below.

## Files

| File | What |
|---|---|
| `context.jsonld` | The JSON-LD context: fields → schema.org + the OL namespace. |
| `ops/patch.schema.json` | The top-level Patch a submitter validates against; `op` selects the shape. |
| `ops/create.schema.json` · `ops/edit.schema.json` · `ops/delete.schema.json` | The per-operation schemas. |
| `ops/definitions.json` | Shared value shapes (the Patch fields, RFC 6902 op, target reference). |
| `ops/examples/` | One worked Patch per operation. |

`$ref`s resolve by **on-disk relative path**: the schemas in this folder reference each
other by bare filename (siblings), and the frozen flat v1 schemas one level up via `../../`.
So the shipped examples validate against the shipped schemas with any plain path-resolving
validator — **no external registry assumed** (`test_v2_patch_schemata.py` resolves every ref
straight off disk). The frozen v1 files stay exactly where they are; their own bare-filename
refs keep resolving among themselves as siblings, as the v1 loader
(`core/imports/typed_creates.py`) already relies on.

## The Patch: field contract

A Patch is its own set of top-level fields — `op`, `version`, `id`, `source_records`, and
(server-set) `disposition` / `reason` — plus a payload (the `record`, and for an edit the
`operations`). The Patch **is** the submission: there is no separate wrapper object it
carries, so these are simply the Patch's own fields.

| Field | Ops | Who sets it | Meaning |
|---|---|---|---|
| `op` | all | client | **Required.** `create` \| `edit` \| `delete`. Explicit in v2 — no shape-sniffing. |
| `id` | all | client / server | **Required.** A **UUID**: the Patch's identity and idempotency key. Cross-database-safe (no serial, no foreign key) — the key-string-only boundary to the Catalog. Client-supplied makes retries idempotent; otherwise server-minted. |
| `source_records` | all | client | **Required.** Provenance (→ `prov:wasDerivedFrom`). A Patch-level field on every op, so provenance is uniform and always present. On a create the engine **stamps it onto every created record** (see Provenance). |
| `record` | all | client | The subject. For **create** it is the full new typed object; for **edit**/**delete** it is a `{type, key}` reference to an existing record. One field answers "what" across all ops. |
| `operations` | edit | client | **Required for edit.** The RFC 6902 patch (see the edit model below). |
| `version` | all | client | **Required.** The spec version (`"2"`), declared explicitly on every native v2 Patch — the server never infers it from shape. (Legacy versionless requests are normalized at the compatibility door; see Versioning.) |
| `@context` | all | client | Optional, recommended. The JSON-LD context (IRI or inline). Ignorable by a plain-JSON reader. |
| `conformsTo` | all | client | Optional. The per-op schema IRI this Patch declares; must agree with the resolved version. |
| `disposition` | all | **server** | Moderation state, orthogonal to the lifecycle status: `none` \| `flagged` \| `rejected`. Not a client input — set only by the gate or a privileged review action. Appears on the Patch when read. |
| `reason` | all | server / client | `{code, note}`, `code` ∈ `spam`/`security`/`low_quality`/`duplicate`/`policy`/`other`. The reason paired with a `disposition`, or a client's justification for a `delete`. **Its own field — never overloaded onto `error`**, which carries import-failure reasons only. |

There is **no Patch-level `type` field**: the dispatch type is the `record`'s type (a shallow
`record.type` read), so the contract has no field that can disagree with the record.

## The edit model: RFC 6902 + the OL list profile

The wire format for `operations` is **RFC 6902 JSON Patch** (`op`/`path`/`value`). Scalars
are vanilla RFC 6902: a `test` carries the optimistic-concurrency precondition, then
`replace` / `remove` / `add`. On top of RFC 6902 the engine applies **one declared
profile** for Open Library's **set-like list fields** (`subjects`, `genres`, `authors`,
`languages`, `links`, `isbn_13`, …), because positional list editing is wrong for sets:

1. **Value-addressed, not index-addressed.** The client form names the **value**, never an
   array index: `{"op":"add","path":"/subjects/-","value":"Adventure"}`,
   `{"op":"remove","path":"/genres/-","value":"Horror"}`. The server resolves the value
   against the stored array at apply time.
2. **Idempotent and reorder-proof.** An `add` of a value already present is a no-op; a
   `remove` of an absent value is a no-op. Neither depends on position, so a concurrent
   reorder or addition by someone else cannot break the Patch — set ops **merge**.
3. **Sequential composition.** Operations apply in order, each to the result of the
   previous one (plain RFC 6902 apply semantics). An `add` and a `remove` on the same set
   field therefore compose correctly instead of one clobbering the other — the class of
   bug tracked as [#15100](https://github.com/internetarchive/openlibrary/issues/15100)
   cannot occur under this model.

**Set-element identity** (proposed — a published one-way door; pending final ratification).
"Already present" and "the same value" depend on a per-field identity rule, which is part of
the contract and cannot change later. The proposed rule:

- **String-set fields** (`subjects`, `subject_places` / `subject_people` / `subject_times`, …):
  identity is the string after **Unicode NFC + trim + collapse-internal-whitespace**, compared
  **case-sensitively**. OL subjects are display-cased, so normalizing whitespace/unicode kills
  trivial duplicates without flattening meaningful case.
- **Object-set fields** (`authors`, …): identity is the **`key`** when present (a reference to
  an existing `/authors/OL…A`). A **keyless** member — one being created inline — has no stable
  identity, so it is **appended**, and dedup is deferred to `add_book`'s matchers (name + dates)
  at apply time. Patch-level set identity is therefore by-key only; keyless means append.

This is an apply-engine rule, not schema logic. The examples use plainly-distinct values so
they do not depend on the choice.

**Safety rule for positional ops.** The documented, normal client form is value-based.
A **bare positional remove with no context is not accepted** — a client must never send
`{"op":"remove","path":"/subjects/2"}` on its own. If a positional op is ever used, it
**must** be preceded by a standard RFC 6902 `test` of the expected value at that path
(`{"op":"test","path":"/subjects/2","value":"Horror"}` then the remove), so the operation
can never silently hit the wrong element after a concurrent change. The examples only ever
use the value-based form.

The profile is **declared, not implicit**: a Patch's `conformsTo` names the edit schema, so
a reader knows set-field ops carry profile semantics. The document stays RFC-6902-shaped and
parses with standard tooling; only the set-field *apply* rule is Open Library's.

## Versioning

- **A native v2 Patch declares `version` explicitly** (currently `"2"`) — it is required and
  never inferred from shape. The resolved version selects the schema/context set used to
  validate and dispatch. `conformsTo`, when present, names the exact schema and must be
  consistent with the resolved version.
- **A legacy request that carries no version** (the v1 compatibility doors) is normalized to
  the **current stable default version** before it becomes a v2 Patch. That default is **only
  ever advanced across behavior-preserving changes** — legacy semantics are preserved and
  existing callers are **never silently reinterpreted**. New behavior is always opt-in: send a
  Patch pinned to a newer version.
- **A genuinely breaking change ships as a new version that is _not_ made the default**, paired
  with an **explicit deprecation and an announced sunset** of the old named endpoint/version.
  (This is why "resolve to current stable default" is safe where a floating "latest" would not
  be — latest could silently reinterpret an unmaintained high-volume caller on a breaking
  release.)
- Planned first sunset: `/batch/new` (low usage). The legacy `/api/import` door is kept via
  **behavior-preserving normalization** into a v2 typed `create` (a legacy request with no
  version, so it resolves to the current stable default). Mirrors `core/imports/README.md` §15.

## The JSON-LD mapping

schema.org where a field maps; PROV-O for provenance; the OL namespace (with **explicit**
term definitions, not a blanket catch-all — `@vocab` is reserved for the genuine long tail)
for the domain-specific fields. Open Library's `type: {key: "/type/…"}` reference-object is
modelled as the `rdf:type` **property** (the identical triple), not the JSON-LD `@type`
keyword — because `@type` requires a string value while OL's type is a reference object.
Full mapping and the field-by-field rationale: `context.jsonld` and the per-op schemas.

## Provenance

`source_records` is **required on every Patch** (a Patch-level field) and is the one true
one-way door of the contract: it cannot be backfilled. A staged Patch is transient, so on a
create the engine **copies the Patch's `source_records` onto every record it mints** — lineage
has to live on the durable record, not only on the Patch that is about to disappear. This also
means an edition-less create (a bare work or author) still carries a provenance anchor, because
the Patch always has one.

## Engine adoption (not in this PR)

This PR is the **spec only** — no tables, no endpoints, no engine changes. Adopting it
downstream means: validate submissions against these schemas; dispatch on `op` + the
shallow `record.type`; apply edits with the RFC 6902 profile above; carry `id`,
`disposition`, `reason`, and the Patch-level `source_records` as their own columns in the v2 store. The v1
path is untouched.

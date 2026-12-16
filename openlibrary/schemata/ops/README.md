# Open Library v2 import Patches — the specification (`ops/`)

This folder is the **machine-readable v2 contract** (component 2 of the imports
decomposition — see `openlibrary/core/imports/README.md` §0). It is linked data built
from the records Open Library already has: JSON-LD for self-description, JSON Schema for
shape, RFC 6902 for edits. It is **additive** — a consumer that ignores the context sees
ordinary Open Library JSON.

The existing per-type schemas (`work.schema.json`, `edition.schema.json`,
`author.schema.json`, `shared_definitions.json`) and the v1 typed-create schemas
(`create.*.json`) stay exactly where they are and are reused by `$ref`. v1 is frozen;
this folder is the new system beside it.

## Files

| File | What |
|---|---|
| `patch.schema.json` | The top-level Patch a submitter validates against; `op` selects the shape. |
| `create.schema.json` · `edit.schema.json` · `delete.schema.json` | The per-operation schemas. |
| `definitions.json` | Shared value shapes (the Patch's header fields, RFC 6902 op, target reference). |
| `context.jsonld` | The JSON-LD context: fields → schema.org + the OL namespace. |
| `examples/` | One worked Patch per operation. |

`$ref`s are by **bare filename** and resolve through the same filename-keyed registry the
v1 schemata already use (see `core/imports/typed_creates.py`), not by on-disk path.

## The Patch: field contract

Every Patch carries a set of shared **header** fields plus an **operation payload** (the
`record`, and for an edit the `operations`). The whole submission is the Patch; it has no
separate wrapper object — these are the Patch's own top-level fields.

| Field | Ops | Who sets it | Meaning |
|---|---|---|---|
| `op` | all | client | **Required.** `create` \| `edit` \| `delete`. Explicit in v2 — no shape-sniffing. |
| `id` | all | client / server | **Required.** A **UUID**: the Patch's identity and idempotency key. Cross-database-safe (no serial, no foreign key) — the key-string-only boundary to the Catalog. Client-supplied makes retries idempotent; otherwise server-minted. |
| `source_records` | all | client | **Required.** Provenance (→ `prov:wasDerivedFrom`). A Patch header field on every op, so provenance is uniform and always present. On a create the engine stamps it onto the records it mints. |
| `record` | all | client | The subject. For **create** it is the full new typed object; for **edit**/**delete** it is a `{type, key}` reference to an existing record. One field answers "what" across all ops. |
| `operations` | edit | client | **Required for edit.** The RFC 6902 patch (see the edit model below). |
| `version` | all | client | Optional. The spec version (`"2"`). Resolution of an absent `version` is not yet ratified (see Versioning). |
| `@context` | all | client | Optional, recommended. The JSON-LD context (IRI or inline). Ignorable by a plain-JSON reader. |
| `conformsTo` | all | client | Optional. The per-op schema IRI this Patch declares; must agree with the resolved version. |
| `disposition` | all | **server** | Moderation state, orthogonal to the lifecycle status: `none` \| `flagged` \| `rejected`. Not a client input — set only by the gate or a privileged review action. Appears on the Patch when read. |
| `reason` | all | server / client | `{code, note}`, `code` ∈ `spam`/`security`/`low_quality`/`duplicate`/`policy`/`other`. The reason paired with a `disposition`, or a client's justification for a `delete`. **Its own field — never overloaded onto `error`**, which carries import-failure reasons only. |

There is **no top-level `type` field**: the dispatch type is the `record`'s type (a shallow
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

> **Open — not yet ratified: set-element identity.** "Already present" and "the same value"
> depend on a per-field identity rule, and that rule is part of the published contract (it
> cannot change later): for example `subjects` matched as an exact string vs
> case/whitespace-normalized; `authors` identified by `key` vs by deep equality. This spec
> does not finalize those rules yet. The examples use plainly-distinct values so they do not
> depend on the choice.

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

- A Patch MAY pin `version` (currently `"2"`). Clients SHOULD pin it. The field is part of
  the contract now.
- The resolved version selects the schema/context set used to validate and dispatch.
- `conformsTo`, when present, names the exact schema and must be consistent with the resolved
  version.

> **Open — not yet ratified: how an *unversioned* request resolves.** Whether an absent
> `version` should pin to the current version, resolve to the latest published version, or be
> rejected is a published-contract decision and is deliberately left open here. A floating
> "latest" can silently reinterpret unmaintained high-volume callers when a future breaking
> version ships, so it must be ruled on, not assumed. Do not rely on any resolution rule for
> an unversioned request until this is settled.

## The JSON-LD mapping

schema.org where a field maps; PROV-O for provenance; the OL namespace (with **explicit**
term definitions, not a blanket catch-all — `@vocab` is reserved for the genuine long tail)
for the domain-specific fields. Open Library's `type: {key: "/type/…"}` reference-object is
modelled as the `rdf:type` **property** (the identical triple), not the JSON-LD `@type`
keyword — because `@type` requires a string value while OL's type is a reference object.
Full mapping and the field-by-field rationale: `context.jsonld` and the per-op schemas.

## Engine adoption (not in this PR)

This PR is the **spec only** — no tables, no endpoints, no engine changes. Adopting it
downstream means: validate submissions against these schemas; dispatch on `op` + the
shallow `record.type`; apply edits with the RFC 6902 profile above; carry `id`,
`disposition`, `reason`, and `source_records` as their own columns in the v2 store. The v1
path is untouched.

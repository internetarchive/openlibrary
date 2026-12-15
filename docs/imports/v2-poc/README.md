# v2 imports: linked-data API shape — proof of concept

A spike for the DECIDED v2 standard (epic #13775, README §4): **linked data the
standard way, keeping Open Library's existing typed JSON records.** No RDF store,
no catalog re-model. This folder is a concrete, verifiable sketch of the wire shape
— not production code and not an engine change. It exists to make the standard real
enough to review.

The four moving parts of the standard, and where each is demonstrated here:

| Part | Standard | Artifact |
|---|---|---|
| Self-description / entity model | **JSON-LD** (`@context` → schema.org + an OL namespace) | [`context.jsonld`](context.jsonld) |
| A self-describing create | ordinary OL JSON that is also valid linked data | [`example.create.work.jsonld`](example.create.work.jsonld) |
| Shape validation | **JSON Schema** (existing `schemata/` conventions) | [`create.work.schema.json`](create.work.schema.json) |
| Edit operation | **RFC 6902 JSON Patch** replacing the `set/add/remove/unset` verbs | [`edit-ir-vs-rfc6902.md`](edit-ir-vs-rfc6902.md) |
| Provenance | keep `source_records`, surfaced via the context | in the context + example |

## Verified, not asserted

- **The example is valid against the JSON Schema** (Draft-04, `additionalProperties:false`,
  `$ref` to the existing base schemas), and a stray field is rejected.
- **The example expands as JSON-LD** (checked with `pyld`): `title` → `schema:name`,
  `subjects` → `schema:about`, `isbn_10` → `schema:isbn`, `number_of_pages` →
  `schema:numberOfPages`, `birth_date` → `schema:birthDate`, `source_records` →
  `prov:wasDerivedFrom`, `conformsTo` → `dcterms:conformsTo`, and every record's
  `type: {key: "/type/…"}` emits an `rdf:type` triple to the OL type IRI.
- **The engine reads the example unchanged**: `typed_creates.root_type()` sees
  `type.key == "/type/work"` exactly as today — the `@context`/`conformsTo`/`op`
  keys are additive metadata a v1 reader ignores.

Reproduce:

```bash
# schema validation (host venv with jsonschema + referencing)
python3 - <<'PY'
import json; from pathlib import Path
import jsonschema; from referencing import Registry, Resource
from referencing.jsonschema import DRAFT4
SCH=Path("openlibrary/schemata"); POC=Path("docs/imports/v2-poc")
load=lambda p: json.loads(Path(p).read_text())
files={n:(SCH/n) for n in ("shared_definitions.json","work.schema.json","edition.schema.json",
  "author.schema.json","create.definitions.json")} | {"create.work.schema.json":POC/"create.work.schema.json"}
reg=Registry().with_resources([(n,Resource.from_contents(load(p),default_specification=DRAFT4)) for n,p in files.items()])
errs=[e.message for e in jsonschema.Draft4Validator(load(POC/"create.work.schema.json"),registry=reg).iter_errors(load(POC/"example.create.work.jsonld"))]
print("PASS" if not errs else errs)
PY
# JSON-LD expansion: pip install pyld, then jsonld.expand(example-with-inline-context)
```

---

## The one-page engine-change note (for the Import Pipeline Lead)

### What changes to adopt this

1. **Add the `@context`** (publish `context.jsonld` at a stable OL IRI; let a Patch
   reference it by URL or inline it). This is the self-describing-dispatch hook from
   README §4: a Patch's `conformsTo` names the versioned schema it claims, so the
   engine resolves the declaration → validates → routes on the declared op/type.
   Adding it is **purely additive** — no existing field changes, no reader breaks.
2. **Edit IR → RFC 6902 on the wire, with a declared OL JSON Patch profile.** The
   engine *already* lowers the v1 verbs to `jsonpatch` internally, so this is mostly
   exposing what exists. Scalars (`set`/`unset`/fill) are vanilla RFC 6902 — `test`
   (= `based_on`) + `replace`/`remove`/`add`. Set-like list fields use the **decided OL
   profile**: value-level, idempotent, set-semantic ops (`/-` end-token + `value`) that
   compose **sequentially**, preserving the concurrent-safe list editing positional RFC
   6902 would regress. The profile is self-describing via `conformsTo`. Its sequential
   composition structurally fixes [#15100](https://github.com/internetarchive/openlibrary/issues/15100).
   Full detail: [`edit-ir-vs-rfc6902.md`](edit-ir-vs-rfc6902.md).
3. **Keep JSON Schema.** v2 schemas are the existing per-type schemas plus three
   envelope properties (`@context`, `conformsTo`, `op`); they reuse the existing
   `$ref` base schemas and registry convention unchanged.
4. **Keep `source_records`.** Still required, still propagated exactly as `add_book`
   does; the only addition is a context term mapping it to `prov:wasDerivedFrom`.

### What does NOT change

- OL's typed JSON records — same field names, same `type: {key}` / `key` references,
  same nesting. A consumer that ignores `@context` sees ordinary v1 JSON.
- The catalog / infobase model, `add_book`'s matchers and builders, the match-or-create
  status vocabulary, the queue, the Courier, the policy matrix.
- No RDF store, no SPARQL, no statement-level references, no ShEx/SHACL.

### Fields that do not map cleanly to schema.org (ruling: keep OL-native)

schema.org where it maps; PROV-O for provenance; the OL namespace for the domain tail.
**Refinement adopted:** the important OL-specific fields get **explicit term definitions**
with stable `ol:` IRIs in the context (as they do today); `@vocab` is reserved for the
genuine long tail, not used as a blanket catch-all for fields we can name.

| Field | PoC choice | Note |
|---|---|---|
| `type` (the class) | modelled as the **`rdf:type` property**, not the JSON-LD `@type` *keyword* | JSON-LD requires `@type` values to be *strings*; OL's `type` is a *reference object* `{key:"/type/work"}`. `pyld` rejects aliasing the keyword to an object. Using `rdf:type` as a property yields the identical triple and keeps OL's shape untouched. Decided: additive, don't re-model. |
| OL class → schema.org class | left as OL type IRIs (`/type/work` etc.) | Work≈`schema:CreativeWork`/`schema:Book`, Author≈`schema:Person`/`schema:Organization` (per `entity_type`). The equivalence is real but is an `owl:equivalentClass`/type-coercion decision, deliberately out of this PoC's tight scope. |
| `source_records` | `prov:wasDerivedFrom` (literal strings) | OL-internal source identifiers (`"amazon:0441478123"`), not dereferenceable IRIs; kept as literals. |
| `role` / `as` (author credit) | explicit `ol:role` / `ol:as` | schema.org models contributor roles via the `Role` intermediate node — a reshape, not a field rename; kept OL-native with explicit terms. |
| Library identifiers: `lccn`, `oclc_numbers`, `lc_classifications`, `ocaid`, `identifiers`, `remote_ids` | explicit `ol:*` terms | schema.org's clean form is `schema:identifier` with `PropertyValue` objects — a structural reshape. Kept OL-native with explicit terms. |
| Bibliographic: `pagination`, `physical_format`, `series`, `by_statement`, `genres`, `first_publish_date`, `publish_places`, `notes` | explicit `ol:*` terms | No faithful schema.org term; the OL vocabulary is the right home, with stable IRIs. |

The governing principle held throughout: **additive only.** Every field still has a
meaning in linked data — schema.org where it maps, an explicit OL term otherwise —
and nothing requires a consumer to understand the context to keep using the API as
plain JSON.

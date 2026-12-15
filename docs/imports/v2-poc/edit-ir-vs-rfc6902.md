# The same edit, two ways: v1 verb IR vs RFC 6902 JSON Patch

Deliverable 4 of the v2 linked-data PoC. Goal: make the edit-operation migration
concrete, and separate where RFC 6902 is **strictly a standardization** (same
behaviour, standard spelling — scalars) from where it needs the **OL JSON Patch
profile** to preserve safe semantics (set-like list fields). The profile is the
decided edit model (§4).

> Key fact that frames everything below: the engine **already uses RFC 6902
> internally**. `openlibrary/core/imports/edit_submissions.py` plans the v1 verbs
> into `jsonpatch` ops against the live record and applies them with the stock
> `jsonpatch` library (`apply_patch` → `jsonpatch.JsonPatch(ops).apply(live)`).
> So RFC 6902 is not a new apply format — v2 just **moves it onto the wire**.

---

## 1. The canonical edit

Target: a Work `/works/OL123W` at revision 2, whose live record is

```json
{ "title": "Old Title", "subtitle": "An Introduction",
  "subjects": ["Fiction"], "genres": ["Horror", "Fantasy"] }
```

We want to: correct the title, add a subject, drop a genre, clear the subtitle.

### v1 verb IR (today's wire shape)

```json
{
  "work": "/works/OL123W",
  "based_on": 2,
  "set":    { "title": "Corrected Title" },
  "add":    { "subjects": ["Adventure"] },
  "remove": { "genres": ["Horror"] },
  "unset":  { "subtitle": null }
}
```

### RFC 6902 JSON Patch (the decided v2 wire shape, OL profile)

```json
{
  "@context": "https://openlibrary.org/schemata/v2/context.jsonld",
  "conformsTo": "https://openlibrary.org/schemata/v2/edit.schema.json",
  "op": "edit",
  "target": { "key": "/works/OL123W" },
  "patch": [
    { "op": "test",    "path": "/title",      "value": "Old Title" },
    { "op": "replace", "path": "/title",      "value": "Corrected Title" },
    { "op": "add",     "path": "/subjects/-", "value": "Adventure" },
    { "op": "remove",  "path": "/genres/-",   "value": "Horror" },
    { "op": "test",    "path": "/subtitle",   "value": "An Introduction" },
    { "op": "remove",  "path": "/subtitle" }
  ]
}
```

- **Scalars** (`title`, `subtitle`) use vanilla RFC 6902: a `test` carries the
  optimistic-concurrency precondition that `based_on` carries today (the standard's
  native "only if the record still looks like this"), then `replace` / `remove`.
- **Set-like list fields** (`subjects`, `genres`, …) use the OL profile's `/-` + `value`
  convention: the `/-` end-token with a `value` member means "operate on the set by
  value" — `add` is set-union (idempotent, appends only if absent), `remove` deletes the
  value wherever it is (no-op if absent). Both survive a concurrent edit to the same list
  (they merge rather than clobber). See §4 for the profile. The document is still
  RFC-6902-shaped and parses with standard tooling; only the set-field apply rule is OL's.

---

## 2. What the engine actually computes today (real output)

Running the current `edit_submissions` planning logic over the live record above
produces exactly these RFC 6902 ops (this is what already hits `jsonpatch`):

```json
[
  { "op": "replace", "path": "/genres",   "value": ["Fantasy"] },
  { "op": "replace", "path": "/subjects", "value": ["Fiction", "Adventure"] },
  { "op": "replace", "path": "/title",    "value": "Corrected Title" },
  { "op": "remove",  "path": "/subtitle" }
]
```

Note the shape: list edits are **whole-list `replace`** ops, their value computed
as a **set-union** (`add`) or **set-difference** (`remove`) against the *live*
list — not positional `add /subjects/-` / `remove /genres/0`. That difference is
the whole migration question.

---

## 3. The mapping, verb by verb

| v1 verb | field kind | RFC 6902 (clean, client-authorable) | strictly 1:1? |
|---|---|---|---|
| `set` (version-guarded overwrite) | scalar | `test` live value + `replace` | **Yes** — `test` == `based_on` |
| `unset` | scalar | `test` + `remove` | **Yes** |
| `unset` | list | `test` + `replace …/[]` | **Yes** |
| `add` into empty scalar (fill-if-empty) | scalar | `test` (= current/empty) + `add` | **Yes** |
| `add` to list (idempotent union, survives concurrent) | list | `add …/-` per value | **No** — see §4 |
| `remove` from list (membership, idempotent) | list | `remove …/<index>` or `test`+`replace` | **No** — see §4 |

Scalars map perfectly: `set`/`unset`/fill-scalar become `test` + `replace`/
`remove`/`add`. For these, v2 RFC 6902 is **pure standardization** — identical
behaviour, standard spelling, no new capability.

---

## 4. The decided edit model: RFC 6902 wire + an OL JSON Patch profile

**Decision.** RFC 6902 is the **wire format** (`op`/`path`/`value`) — that is what
"use a standard, not rolled-own verbs" means. On top of it OL declares one deliberate,
self-describing **profile** (named by `conformsTo`), for one reason: RFC 6902 list ops
are **positional and literal**, but OL's list fields are **set-like**, and the v1 verbs
give them value-level, idempotent, concurrent-safe semantics that positional RFC 6902
would *regress*:

- **`add` to a list** means *set-union against the live list, surviving a concurrent
  addition by someone else*. Positional `{"op":"add","path":"/subjects/-","value":"X"}`
  is **not** idempotent (a retry double-appends) and cannot express "merge with whatever
  else landed."
- **`remove` from a list** means *remove this value wherever it is, no-op if absent*.
  Positional `remove` needs an **index** (`/genres/0`) that is stale the moment the list
  reorders.

So pure positional RFC 6902 is not just a behaviour change — it is **wrong** for set
fields. The profile keeps the standard on the wire and the safe semantics in the engine.

### The OL JSON Patch profile (the one specialization over vanilla positional RFC 6902)

1. **Scalar fields → vanilla RFC 6902.** `test` carries the `based_on` precondition;
   `replace` / `remove` / `add` do the change. No specialization.
2. **Set-like list fields** (`subjects`, `authors`, `languages`, `links`, `genres`,
   `isbn_13`, …) → ops are **value-level and set-semantic**, spelled with the `/-`
   end-token and a `value` member (`{"op":"add","path":"/subjects/-","value":"X"}`,
   `{"op":"remove","path":"/genres/-","value":"Y"}`): an `add` whose `value` is already
   present is an idempotent no-op; a `remove` deletes the `value` wherever it is (by
   value, never by index) and is a no-op if absent. These ops never conflict (they
   merge), preserving the "survives concurrent list edits" property patrons rely on.
   The `/-`+`value` pairing is the one convention a reader must learn; it is symmetric
   for `add` and `remove`, and standard RFC 6902 parsers still accept the document.
3. **Ops compose SEQUENTIALLY.** Each op is applied to the **result of the previous
   op**, never all recomputed from the original live document. This is plain RFC 6902
   apply semantics — and it is the point at which an `add` and a `remove` on the same
   set field compose correctly instead of the second clobbering the first.

The profile is **declared, not implicit**: a Patch's `conformsTo` names it, so a reader
knows the set-field ops are OL-profile set-semantics and not positional. Standard RFC
6902 tooling still parses the document; only the set-field apply rule is OL's.

The engine already lowers today's verbs to `jsonpatch` internally, so adopting this is
mostly exposing-what-exists plus the sequential-composition fix — not new capability.

---

## 5. The side-find this subsumes: issue #15100

The current `edit_submissions._plan_ops` plans `remove` and `add` each against the
*original* live list, so when one submission's `add` and `remove` touch the **same**
set field, the `add`'s whole-list `replace` — built from the pre-remove list —
silently negates the `remove` (live `subjects:["Romance","Fiction"]`,
`remove ["Romance"]` + `add ["Adventure"]` → `["Romance","Fiction","Adventure"]`;
Romance survives). This is filed as
**[#15100](https://github.com/internetarchive/openlibrary/issues/15100)** (edit-IR
add+remove-same-field last-op-wins). The profile's **sequential composition** (§4.3)
fixes this class structurally — so the v2 standardization subsumes the bug fix rather
than leaving it as a separate patch.

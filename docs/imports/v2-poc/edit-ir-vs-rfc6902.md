# The same edit, two ways: v1 verb IR vs RFC 6902 JSON Patch

Deliverable 4 of the v2 linked-data PoC. Goal: make the edit-operation migration
concrete, and separate where RFC 6902 is **strictly a standardization** (same
behaviour, standard spelling) from where it is a **semantic choice** the engine
owner has to make.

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

### RFC 6902 JSON Patch (proposed v2 wire shape)

```json
{
  "@context": "https://openlibrary.org/schemata/v2/context.jsonld",
  "conformsTo": "https://openlibrary.org/schemata/v2/edit.schema.json",
  "op": "edit",
  "target": { "key": "/works/OL123W" },
  "patch": [
    { "op": "test",    "path": "/title",    "value": "Old Title" },
    { "op": "replace", "path": "/title",    "value": "Corrected Title" },
    { "op": "add",     "path": "/subjects/-", "value": "Adventure" },
    { "op": "test",    "path": "/subtitle", "value": "An Introduction" },
    { "op": "remove",  "path": "/subtitle" }
  ]
}
```

`test` ops carry the optimistic-concurrency precondition that `based_on` carries
today (RFC 6902's native way to say "only if the record still looks like this").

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

## 4. Where it is a semantic choice, not a rename (flag for the engine owner)

RFC 6902 list ops are **positional and literal**. The v1 list verbs are
**value-semantic and idempotent**:

- **`add` to a list** today means *set-union against the live list, and survive a
  concurrent addition by someone else* (the engine appends only missing values and
  never conflicts). Positional `{"op":"add","path":"/subjects/-","value":"Adventure"}`
  is **not** idempotent (a retry double-appends) and does **not** express "merge
  with whatever else landed."
- **`remove` from a list** today means *remove this value wherever it is, no-op if
  absent*. RFC 6902 `remove` needs an **index** (`/genres/0`) — which is stale the
  moment the list reorders — or must be spelled as `test` + whole-list `replace`.

So adopting hand-authored RFC 6902 on the wire **verbatim** is a behaviour change
for lists: it trades idempotent, concurrent-safe, value-level list editing for
positional literalism. Three ways forward, for the owner to pick:

1. **JSON Patch profile (recommended).** Keep RFC 6902 syntax; define an OL profile
   that constrains list ops to value-level, idempotent forms (`add …/-` is treated
   as set-union; `remove` is by value via `test`+`replace`, which is what the engine
   already emits). Standard tooling still parses it; OL's semantics are preserved and
   documented. Net: the **wire** is RFC 6902; the **engine keeps today's planning**.
2. **Literal RFC 6902.** Accept positional/literal semantics; push dedup and
   conflict-tolerance to clients. Simplest spec, biggest behaviour change, loses the
   "survives concurrent list edits" property patrons rely on.
3. **RFC 6902 for scalars only (phase 1).** Ship the 1:1 scalar mapping now; keep a
   small OL extension for list set-union until the profile in (1) is ratified.

None of these reopens the **decision** to standardise on RFC 6902 — they decide how
list semantics ride on top of it.

---

## 5. One latent v1 bug this exercise surfaced (side-find)

In `edit_submissions._plan_ops`, `remove` and `add` are each planned against the
*original* live list. When a single submission's `add` and `remove` touch the **same**
list field, both emit a whole-list `replace`; applied in order (`remove` then `add`),
the `add`'s replace — built from the pre-remove list — **silently negates the
remove**. Example: live `subjects:["Romance","Fiction"]`, `remove subjects:["Romance"]`
+ `add subjects:["Adventure"]` yields `["Romance","Fiction","Adventure"]` — Romance is
not removed. Not in scope for this PoC; filed here so it is not lost. (Adopting profile
(1) above, where the planner composes ops sequentially, fixes this class of bug.)

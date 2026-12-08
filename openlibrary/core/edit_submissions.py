"""BookWorm edit patches: a value-level IR applied to versioned records.

Part of the move from direct bulk write access toward a submission + review
process (issue #14750, part of #13775). A submitter describes a change to a
``work``, ``edition``, or ``author`` as a small *value-based intent* (an IR),
queued through the batch submission system and applied to the Catalog later.

The queued artifact is **what the submitter meant**, not a frozen jsonpatch:
raw positional jsonpatch captured at submit time cannot safely apply once the
record has moved on (``/subjects/3`` may be a different subject by apply time).
So the IR is stored, and RFC 6902 jsonpatch is generated **fresh from it at
apply time** against the *current* record and applied with the stock
``jsonpatch`` library (the canonical apply engine). This lets a patch survive
intervening edits where it safely can and fail cleanly where it can't.

IR shape (the target field -- one of ``work``/``edition``/``author`` -- names
both the record and its type)::

    {
      "work": "/works/OL123W",
      "based_on": 2,
      "set":    {"title": "Corrected Title"},
      "add":    {"subjects": ["a", "b"], "isbn_13": ["9780000000000"]},
      "remove": {"subjects": ["d"]},
      "unset":  {"subtitle": null}
    }

The four verbs and their apply-time preconditions (the precondition check *is*
the merge-conflict detection -- no separate 3-way merge):

- **add** -- contribute without clobbering. On a *list* it appends values not
  already present (idempotent, always applies -- preserves concurrent additions
  because it appends to the *live* list). On a *scalar* it fills the field only
  if it is currently empty; if someone filled it since ``based_on`` the patch
  fails.
- **set** -- deliberately overwrite a scalar; precondition: the field still
  equals its ``based_on`` value, else fail (someone changed it).
- **remove** -- take a specific value out of a list (idempotent, always applies).
- **unset** -- empty a whole field (list -> ``[]``, scalar -> cleared);
  precondition like ``set``.

Refinement: if the field already equals the submitter's target value, that is a
success/no-op, not a fail.

Validation happens twice against the published schemata
(``openlibrary/schemata/{work,edition,author}.schema.json``): at **submit** (the
field is in the type's schema-derived allowlist and the value has the right
shape) and at **apply** (the *resulting* record still validates).

Deliberately deferred (see the issue's Scope): field-level 3-way merge /
auto-rebase on conflict (v1 fails instead); ``move``/``copy``; per-field trust
tiers; whole-list ``set``.
"""

import json
import logging
import os
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import StrEnum
from functools import cache

import jsonpatch
import jsonschema
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT4

from openlibrary.utils.request_context import site

logger = logging.getLogger("openlibrary.imports")

# The target field names both the record to edit and its infogami type.
EDITABLE_TARGETS: dict[str, str] = {
    "work": "/type/work",
    "edition": "/type/edition",
    "author": "/type/author",
}
# Kept for the plumbing that guards on the live document's type at apply.
EDITABLE_TYPES: frozenset[str] = frozenset(EDITABLE_TARGETS.values())

# The key prefix each target's key must carry.
_TARGET_KEY_PREFIXES: dict[str, str] = {
    "work": "/works/",
    "edition": "/books/",
    "author": "/authors/",
}
_SCHEMA_FILES: dict[str, str] = {
    "work": "work.schema.json",
    "edition": "edition.schema.json",
    "author": "author.schema.json",
}

# The four verbs (section 2 of #14750).
VERBS: tuple[str, ...] = ("set", "add", "remove", "unset")

# Structural / infogami-managed fields a patch may never touch, excluded from
# the schema-derived allowlist even though the schema lists them.
_STRUCTURAL_FIELDS: frozenset[str] = frozenset({"key", "type", "revision", "latest_revision", "created", "last_modified", "id"})

_SCHEMATA_DIR = os.path.join(os.path.dirname(__file__), "..", "schemata")
_SCHEMA_FILENAMES = ("shared_definitions.json", "work.schema.json", "edition.schema.json", "author.schema.json")


class EditOutcome(StrEnum):
    """The result of trying to apply an edit submission to the live catalog."""

    APPLIED = "applied"  # patch applied and saved (or a clean no-op)
    CONFLICT = "conflict"  # a verb precondition failed; lost to another change
    MISSING = "missing"  # the target key does not exist
    INVALID = "invalid"  # the submission is malformed, or the result is invalid


@dataclass
class EditResult:
    outcome: EditOutcome
    key: str | None = None
    message: str | None = None


@dataclass
class _PlanResult:
    """The outcome of planning a patch against a live record (pure, no site)."""

    outcome: EditOutcome
    doc: dict  # the resulting record (== live on CONFLICT / no-op)
    message: str = ""
    changed: bool = dataclass_field(default=False)  # whether any op was produced


# ---------------------------------------------------------------------------
# Schema: the editable-field allowlist and value/record validators, derived
# from the published schemata so they can never drift from the types.


@cache
def _schema_contents(filename: str) -> dict:
    with open(os.path.join(_SCHEMATA_DIR, filename)) as f:
        return json.load(f)


@cache
def _registry() -> Registry:
    resources = [(name, Resource.from_contents(_schema_contents(name), default_specification=DRAFT4)) for name in _SCHEMA_FILENAMES]
    return Registry().with_resources(resources)


@cache
def editable_fields(target: str) -> frozenset[str]:
    """The fields a patch may touch for a target type, derived from its schema."""
    props = _schema_contents(_SCHEMA_FILES[target]).get("properties", {})
    return frozenset(props) - _STRUCTURAL_FIELDS


def _deref(ref: str) -> dict:
    """Resolve a ``file#/pointer`` schema ref to its node (one hop)."""
    filename, _, pointer = ref.partition("#")
    node = _schema_contents(filename)
    for part in filter(None, pointer.split("/")):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


@cache
def _field_kind(target: str, field: str) -> str | None:
    """``"list"`` or ``"scalar"`` for an editable field, or None if unknown."""
    prop = _schema_contents(_SCHEMA_FILES[target]).get("properties", {}).get(field)
    if prop is None:
        return None
    resolved = _deref(prop["$ref"]) if "$ref" in prop else prop
    return "list" if resolved.get("type") == "array" else "scalar"


@cache
def _list_item_kind(target: str, field: str) -> str | None:
    """``"object"`` or ``"scalar"`` for a list field's items, or None.

    Resolves the item schema (following an internal ``#/definitions`` ref, which
    anchors to the target's own schema file). ``"object"`` means each entry is a
    structured object (``authors``, ``languages``, ``links``) whose identity is a
    subset of its fields; ``"scalar"`` means strings/numbers (``subjects``,
    ``isbn_13`` -- a string-pattern ref). See :func:`validate_edit_submission`.
    """
    prop = _schema_contents(_SCHEMA_FILES[target]).get("properties", {}).get(field)
    if prop is None:
        return None
    resolved = _deref(prop["$ref"]) if "$ref" in prop else prop
    if resolved.get("type") != "array":
        return None
    items = resolved.get("items") or {}
    if "$ref" in items:
        ref = items["$ref"]
        if ref.startswith("#"):  # internal ref -> anchor to this type's schema file
            ref = _SCHEMA_FILES[target] + ref
        items = _deref(ref)
    return "object" if (items.get("type") == "object" or "properties" in items) else "scalar"


def _value_errors(target: str, field: str, value: object) -> list[str]:
    """Validate a verb value against the field's published schema shape."""
    validator = jsonschema.Draft4Validator({"$ref": f"{_SCHEMA_FILES[target]}#/properties/{field}"}, registry=_registry())
    return [f"{field}: {e.message}" for e in validator.iter_errors(value)]


def _introduced_field_errors(target: str, live: dict, resulting: dict, record: dict) -> list[str]:
    """Schema violations the patch *introduces* in the fields it touches.

    Validates only the value-introducing verbs (``add``/``set``) and only the
    fields they touch, reporting an error only when it is **new** relative to the
    live value. A pre-existing violation in an untouched field -- or a
    grandfathered violation already present in a touched list that the patch only
    appended to -- never blocks an otherwise-valid edit (see #14750 validation
    refinement: validate the delta, not the whole pre-existing record).
    """
    errors: list[str] = []
    verbs = _verb_fields(record)
    for field in {**verbs.get("add", {}), **verbs.get("set", {})}:
        if field not in resulting:
            continue
        live_errs = set(_value_errors(target, field, live[field])) if field in live else set()
        for err in _value_errors(target, field, resulting[field]):
            if err not in live_errs:
                errors.append(err)
    return errors


# ---------------------------------------------------------------------------
# Detection, targeting, validation.


def edit_target(record: object) -> tuple[str | None, str | None]:
    """The (target-field, infogami-type) an IR edits, or (None, None).

    Exactly one of ``work``/``edition``/``author`` must be present and hold a
    string key; anything else is not an edit submission.
    """
    if not isinstance(record, dict):
        return None, None
    present = [t for t in EDITABLE_TARGETS if isinstance(record.get(t), str) and record[t]]
    if len(present) != 1:
        return None, None
    target = present[0]
    return target, EDITABLE_TARGETS[target]


def edit_target_key(record: dict) -> str | None:
    """The key an IR targets (e.g. ``/works/OL1W``), or None."""
    target, _ = edit_target(record)
    return record[target] if target else None


def _verb_fields(record: dict) -> dict[str, dict]:
    """The present verb -> {field: value} maps (only non-empty dict verbs)."""
    return {verb: record[verb] for verb in VERBS if isinstance(record.get(verb), dict) and record[verb]}


def is_edit_submission(record: object) -> bool:
    """Whether ``record`` is a BookWorm edit submission (a value-based IR).

    An edit names exactly one ``work``/``edition``/``author`` target and carries
    at least one verb. A new-record import carries neither -- that is today's
    batch-import behaviour, left untouched.
    """
    target, _ = edit_target(record)
    return bool(target) and bool(_verb_fields(record))  # type: ignore[arg-type]


def _parse_based_on(v: object) -> int | None:
    """Coerce ``based_on`` to a non-negative int, or None if it is not one."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v >= 0 else None
    if isinstance(v, str) and v.isdigit():
        return int(v)
    return None


def validate_edit_submission(record: dict) -> list[str]:
    """Return human-readable validation errors (empty list = valid).

    Submit-time checks (section 4.1): a single valid target; ``based_on`` an int
    (required when ``set``/``unset`` is present); at least one verb; every verb
    field in the type's schema-derived allowlist; verb/field-kind compatibility
    (``set`` scalar-only, ``remove`` list-only); and each value's shape against
    the published field schema.
    """
    errors: list[str] = []

    target, _ = edit_target(record)
    if target is None:
        errors.append(f"edit submission must target exactly one of {', '.join(EDITABLE_TARGETS)} with a key")
        return errors

    key = record[target]
    if not key.startswith(_TARGET_KEY_PREFIXES[target]):
        errors.append(f"{target} key must start with {_TARGET_KEY_PREFIXES[target]}")

    verbs = _verb_fields(record)
    if not verbs:
        errors.append(f"edit submission must carry at least one verb ({', '.join(VERBS)})")
        return errors

    needs_base = "set" in verbs or "unset" in verbs
    based_on = record.get("based_on")
    if based_on is not None and _parse_based_on(based_on) is None:
        errors.append("`based_on` must be a non-negative integer version")
    elif based_on is None and needs_base:
        errors.append("`based_on` version is required for set/unset")

    allowlist = editable_fields(target)
    for verb, fields in verbs.items():
        for field, value in fields.items():
            if field not in allowlist:
                errors.append(f"{verb}.{field}: not an editable field for {target}")
                continue
            kind = _field_kind(target, field)
            if verb == "set" and kind != "scalar":
                errors.append(f"set.{field}: set is scalar-only (use unset then add for a list)")
                continue
            if verb == "remove" and kind != "list":
                errors.append(f"remove.{field}: remove applies to list fields only")
                continue
            if verb == "unset":
                continue  # value ignored; only the field matters (empties to [])
            if verb in ("add", "remove") and kind == "list" and _list_item_kind(target, field) == "object":
                # Guillermo #4: a generic list-add would dedup object entries only by
                # full-value equality, so a same-identity/different-shape entry would
                # silently duplicate on retry. v1 ships scalar + scalar-list; object
                # arrays need identity-based dedup (fast-follow), so fail loud here.
                errors.append(f"{verb}.{field}: add/remove on object-array fields requires a defined identity key; not yet supported for {field}")
                continue
            if verb == "add" and kind == "list" and not isinstance(value, list):
                errors.append(f"add.{field}: a list field takes a list of values to append")
                continue
            errors.extend(_value_errors(target, field, value))

    return errors


# ---------------------------------------------------------------------------
# The pure apply seam: plan RFC 6902 ops against the live record, checking each
# verb's precondition, and apply them with the stock jsonpatch library.


def _is_empty(value: object) -> bool:
    return value is None or value in ("", [])


def _plan_ops(target: str, live: dict, base: dict | None, verbs: dict[str, dict]) -> tuple[list[dict], str | None]:
    """Build jsonpatch ops for the verbs, or return (``[]``, conflict-message).

    A single-value precondition violation fails the whole submission atomically
    (returns a conflict message); list membership ops never conflict.
    """
    ops: list[dict] = []

    for field, target_val in verbs.get("remove", {}).items():
        live_list = live.get(field) or []
        new_list = [x for x in live_list if x not in target_val]
        if new_list != live_list:
            ops.append({"op": "replace" if field in live else "add", "path": f"/{field}", "value": new_list})

    for field, target_val in verbs.get("add", {}).items():
        if _field_kind(target, field) == "list":
            live_list = live.get(field) or []
            new_list = live_list + [v for v in target_val if v not in live_list]
            if new_list != live_list:
                ops.append({"op": "replace" if field in live else "add", "path": f"/{field}", "value": new_list})
        else:  # scalar: fill only if empty
            live_val = live.get(field)
            if live_val == target_val:
                continue  # already our value -> no-op success
            if not _is_empty(live_val):
                return [], f"add.{field}: field already filled since based_on (is {live_val!r})"
            ops.append({"op": "add", "path": f"/{field}", "value": target_val})

    for field, target_val in verbs.get("set", {}).items():
        live_val = live.get(field)
        if live_val == target_val:
            continue  # already our value -> no-op success
        base_val = (base or {}).get(field)
        if base is None or live_val != base_val:
            return [], f"set.{field}: changed since based_on (live {live_val!r} != base {base_val!r})"
        ops.append({"op": "replace" if field in live else "add", "path": f"/{field}", "value": target_val})

    for field in verbs.get("unset", {}):
        live_val = live.get(field)
        if _is_empty(live_val):
            continue  # already empty -> no-op success
        base_val = (base or {}).get(field)
        if base is None or live_val != base_val:
            return [], f"unset.{field}: changed since based_on (live {live_val!r} != base {base_val!r})"
        if _field_kind(target, field) == "list":
            ops.append({"op": "replace", "path": f"/{field}", "value": []})
        else:
            ops.append({"op": "remove", "path": f"/{field}"})

    return ops, None


def apply_patch(target: str, live: dict, record: dict, base: dict | None = None) -> _PlanResult:
    """Plan + apply an IR against a live record dict. Pure; no site access.

    This is the isolated merge seam: it generates fresh jsonpatch ops against
    ``live`` (never against ``based_on``, so concurrent list additions survive),
    checks each verb's precondition, and returns the resulting record. On a
    precondition violation it returns :attr:`EditOutcome.CONFLICT` and leaves
    ``live`` untouched.
    """
    ops, conflict = _plan_ops(target, live, base, _verb_fields(record))
    if conflict is not None:
        return _PlanResult(EditOutcome.CONFLICT, live, conflict)
    if not ops:
        return _PlanResult(EditOutcome.APPLIED, live, "no-op (already satisfied)", changed=False)
    resulting = jsonpatch.JsonPatch(ops).apply(live)
    return _PlanResult(EditOutcome.APPLIED, resulting, f"applied {len(ops)} op(s)", changed=True)


def _type_key(doc: dict) -> str | None:
    """The ``/type/...`` key from a serialised doc (never triggers a fetch)."""
    doc_type = doc.get("type")
    if isinstance(doc_type, str):
        return doc_type
    if isinstance(doc_type, dict):
        return doc_type.get("key")
    return None


def _plan_edit_submission(record: dict) -> tuple[EditResult, dict | None]:
    """Plan an edit against the live catalog **without saving**.

    Shared by :func:`apply_edit_submission` (which then saves) and
    :func:`preview_edit_submission` (which does not). Returns ``(result, doc)``
    where ``doc`` is the record to save iff the patch would change something
    cleanly (``result.outcome == APPLIED`` and a real change); for a no-op,
    conflict, missing target or invalid patch, ``doc`` is ``None``.

    Validates the IR, fetches the live record (and the ``based_on`` revision for
    set/unset preconditions), plans the patch against the *current* record, and
    delta-validates the fields the patch touched.
    """
    if errors := validate_edit_submission(record):
        return EditResult(EditOutcome.INVALID, key=edit_target_key(record), message="; ".join(errors)), None

    target, target_type = edit_target(record)
    assert target is not None  # validated above
    key = record[target]

    doc = site.get().get(key)
    if doc is None:
        return EditResult(EditOutcome.MISSING, key=key, message=f"no document at {key}"), None

    live = doc.dict()
    if (live_type := _type_key(live)) != target_type:
        return EditResult(EditOutcome.INVALID, key=key, message=f"{key} is not a {target} (type {live_type})"), None

    base = None
    if (based_on := _parse_based_on(record.get("based_on"))) is not None:
        base_doc = site.get().get(key, revision=based_on)
        base = base_doc.dict() if base_doc else None

    plan = apply_patch(target, live, record, base)
    if plan.outcome == EditOutcome.CONFLICT:
        return EditResult(EditOutcome.CONFLICT, key=key, message=plan.message), None

    if not plan.changed:
        return EditResult(EditOutcome.APPLIED, key=key, message=plan.message), None  # no-op: nothing to save

    # Reject only violations the patch introduces in the fields it touches.
    # Pre-existing schema drift in untouched fields (grandfathered records) must
    # not strand an otherwise-valid edit.
    if new_errors := _introduced_field_errors(target, live, plan.doc, record):
        return EditResult(EditOutcome.INVALID, key=key, message="patch introduces invalid value(s): " + "; ".join(new_errors)), None

    return EditResult(EditOutcome.APPLIED, key=key, message=plan.message), plan.doc


def preview_edit_submission(record: dict) -> EditResult:
    """Plan an edit and report the would-be outcome **without writing** (dry run).

    Returns the :class:`EditResult` the live apply would produce right now --
    ``APPLIED`` (would change, or a satisfied no-op), ``CONFLICT``, ``MISSING`` or
    ``INVALID`` -- so a caller can preview a Patch before it is queued/applied.
    """
    result, _doc = _plan_edit_submission(record)
    return result


def apply_edit_submission(record: dict, comment: str | None = None) -> EditResult:
    """Apply an edit submission to the live catalog, if it is safe to do so.

    Plans the patch (see :func:`_plan_edit_submission`) and, when it would change
    the record cleanly, saves it.

    - clean apply / no-op -> :attr:`EditOutcome.APPLIED`
    - a verb precondition failed -> :attr:`EditOutcome.CONFLICT` (nothing saved)
    - target missing -> :attr:`EditOutcome.MISSING`
    - malformed IR, wrong live type, or the result fails the schema ->
      :attr:`EditOutcome.INVALID`

    No queue access; this is the pure apply step. The queue glue lives in
    :meth:`openlibrary.core.imports.ImportItem.apply_edit`, and the Patches
    endpoint (`/api/import/patches`) queues an edit for the Courier to apply here.
    """
    result, doc = _plan_edit_submission(record)
    if doc is None:
        return result  # INVALID / MISSING / CONFLICT, or an APPLIED no-op

    based_on = _parse_based_on(record.get("based_on"))
    comment = comment or f"BookWorm edit submission (based_on v{based_on})"
    site.get().save(doc, comment=comment, action="edit-book")

    logger.info("edit submission applied to %s (based_on v%s): %s", result.key, based_on, result.message)
    return EditResult(EditOutcome.APPLIED, key=result.key, message=comment)

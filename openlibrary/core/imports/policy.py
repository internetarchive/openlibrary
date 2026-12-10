"""The one declarative home for Imports Patch permission and review policy.

Every Patch *kind* is described once, as data: who may submit it, whether it is
held for review, and which Courier apply path it dispatches to. The Patches
router and the Courier consult :data:`POLICIES` rather than scattering per-kind
``if`` checks, so the matrix is hard to get wrong and easy to read.

The matrix (ratified):

=================  ==================  ========================================
kind               who may submit      status on submit
=================  ==================  ========================================
create             any account        needs_review, except import-exempt accounts
edit               ImportsAPIalpha     needs_review (always)
delete             ImportsAPIalpha     needs_review (always — no exemption)
create-raw         ImportsAPIalpha     needs_review (always)
create-relational  ImportsAPIalpha     needs_review (always)
move               (reserved, 501)     --
=================  ==================  ========================================

``ImportsAPIalpha`` is an **access** gate (who may call the alpha kinds), not an
auto-approve grant: an alpha member's edit still lands ``needs_review``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol

#: The usergroup that gates the alpha patch kinds. Created in prod by hand (like
#: DDL); the membership check references this key.
ALPHA_USERGROUP: Final = "/usergroup/ImportsAPIalpha"

#: The status a reviewed Patch lands in (held for a human), and the status an
#: exempt create skips straight to (queued for the Courier).
NEEDS_REVIEW: Final = "needs_review"
PENDING: Final = "pending"

KIND_CREATE: Final = "create"
KIND_CREATE_RAW: Final = "create-raw"
KIND_CREATE_RELATIONAL: Final = "create-relational"
KIND_EDIT: Final = "edit"
KIND_DELETE: Final = "delete"
KIND_MOVE: Final = "move"

#: Keys that mark an *edit* Patch's value-based change (the #14750 IR).
_EDIT_KEYS: Final = frozenset({"based_on", "set", "add", "remove", "unset"})


class Access(StrEnum):
    """Who may submit a patch kind."""

    PUBLIC = "public"  # any authenticated account
    ALPHA = "alpha"  # ImportsAPIalpha members only


class Review(StrEnum):
    """When a submitted patch is held for human review."""

    ALWAYS = "always"  # needs_review for everyone, no exemption
    UNLESS_EXEMPT = "unless_exempt"  # needs_review unless import-privilege exempt


class SubmitterCaps(Protocol):
    """What the policy needs to know about the submitter to decide access and review."""

    is_alpha: bool  # member of ImportsAPIalpha
    is_import_exempt: bool  # exempt by the existing import-privilege system (can_write)


@dataclass(frozen=True)
class PatchPolicy:
    """The permission, review and apply rule for one patch kind."""

    kind: str
    access: Access
    review: Review
    apply: str  # the ImportItem apply-method the Courier dispatches to
    implemented: bool = True


#: The matrix as data. One row per kind; every router and the Courier read this.
POLICIES: Final[dict[str, PatchPolicy]] = {
    KIND_CREATE: PatchPolicy(KIND_CREATE, Access.PUBLIC, Review.UNLESS_EXEMPT, "apply_create"),
    KIND_EDIT: PatchPolicy(KIND_EDIT, Access.ALPHA, Review.ALWAYS, "apply_edit"),
    KIND_DELETE: PatchPolicy(KIND_DELETE, Access.ALPHA, Review.ALWAYS, "apply_delete"),
    KIND_CREATE_RAW: PatchPolicy(KIND_CREATE_RAW, Access.ALPHA, Review.ALWAYS, "apply_create_raw"),
    KIND_CREATE_RELATIONAL: PatchPolicy(KIND_CREATE_RELATIONAL, Access.ALPHA, Review.ALWAYS, "apply_create_relational"),
    KIND_MOVE: PatchPolicy(KIND_MOVE, Access.ALPHA, Review.ALWAYS, "apply_move", implemented=False),
}


def detect_patch_kind(record: dict) -> str:
    """Classify a Patch body as one of the :data:`POLICIES` kinds.

    An explicit ``op`` wins; otherwise the edit keys mark an edit and anything
    else is a create. ``move``, ``delete`` and ``create-raw`` have no inferable
    shape, so they need an explicit ``op``.
    """
    if (op := record.get("op")) in POLICIES:
        return op
    if _EDIT_KEYS & record.keys():
        return KIND_EDIT
    return KIND_CREATE


def policy_for(kind: str) -> PatchPolicy | None:
    """The :class:`PatchPolicy` for a kind, or ``None`` if the kind is unknown."""
    return POLICIES.get(kind)


def may_submit(kind: str, caps: SubmitterCaps) -> bool:
    """Whether ``caps`` may submit this kind (the access gate)."""
    policy = POLICIES.get(kind)
    if policy is None:
        return False
    return caps.is_alpha if policy.access is Access.ALPHA else True


def submit_status(kind: str, caps: SubmitterCaps) -> str:
    """The status this kind lands in for ``caps`` — ``needs_review`` or ``pending``.

    Only a create by an import-exempt account skips review; every other kind, and
    every non-exempt account, lands ``needs_review``.
    """
    policy = POLICIES[kind]
    if policy.review is Review.UNLESS_EXEMPT and caps.is_import_exempt:
        return PENDING
    return NEEDS_REVIEW

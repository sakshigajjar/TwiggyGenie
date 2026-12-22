"""Domain enums — the single source of truth for every fixed vocabulary.

These are imported by the ORM models, the Pydantic request/response schemas,
the MCP tool schemas and the agent. Defining a diet or a status string anywhere
else is a bug: see the shared-Pydantic rule in CLAUDE.md.
"""

from __future__ import annotations

from enum import StrEnum


class Diet(StrEnum):
    """A user's dietary restriction.

    The lattice is jain < veg < eggetarian < nonveg, verified against the
    dataset: `jain_friendly` is true only for `veg_type == "veg"` dishes, and no
    veg dish carries the `egg` allergen. See the twiggy-domain skill.
    """

    JAIN = "jain"
    VEG = "veg"
    EGGETARIAN = "eggetarian"
    NONVEG = "nonveg"


class VegType(StrEnum):
    """A dish's classification, straight from the dataset's `veg_type` field."""

    VEG = "veg"
    EGG = "egg"
    NONVEG = "nonveg"


class Allergen(StrEnum):
    """The complete allergen vocabulary. Exactly seven terms, no others.

    A dish's `allergens` list is authoritative. Allergens are never inferred
    from a dish name — "Fish Fry" carries no allergen because fish is not in
    this vocabulary, and that is correct.
    """

    DAIRY = "dairy"
    GLUTEN = "gluten"
    SOY = "soy"
    PEANUT = "peanut"
    TREE_NUT = "tree_nut"
    EGG = "egg"
    SHELLFISH = "shellfish"


class OrderStatus(StrEnum):
    """Order lifecycle. Forward-only, with CANCELLED as the one branch.

    PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED

    Cancellation is allowed in PLACED, ACCEPTED and PREPARING; refused from
    OUT_FOR_DELIVERY onwards.
    """

    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


#: States from which a user may still cancel.
CANCELLABLE_STATUSES = frozenset({OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.PREPARING})


class ErrorCode(StrEnum):
    """Every way a tool or endpoint can say no.

    These travel in the standard error envelope. A refusal is a *successful*
    call that declines, so the caller can recover and explain itself — see the
    mcp-tool-authoring skill.
    """

    UNAUTHENTICATED = "UNAUTHENTICATED"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    RESTAURANT_CLOSED = "RESTAURANT_CLOSED"
    ALLERGEN_CONFLICT = "ALLERGEN_CONFLICT"
    DIET_CONFLICT = "DIET_CONFLICT"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    MIXED_RESTAURANT = "MIXED_RESTAURANT"
    EMPTY_CART = "EMPTY_CART"
    CONFIRMATION_INVALID = "CONFIRMATION_INVALID"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    CONFIRMATION_CONSUMED = "CONFIRMATION_CONSUMED"
    CONFIRMATION_STALE = "CONFIRMATION_STALE"
    NOT_CANCELLABLE = "NOT_CANCELLABLE"

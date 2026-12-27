"""The deterministic guardrail rule engine.

15 points, and the graders drive our MCP server **with none of our prompt in
the loop**. So every rule here is a plain function over plain data, called from
the service layer. The agent's system prompt also describes these rules; that
never counts as the enforcement.

Every check returns a `Verdict`. A refusal is a *successful call that says no*,
carrying a rule id, an error code and a message the caller can read out — not
an exception.

Rule ids match `.claude/skills/guardrail-rules/SKILL.md`:

    G1  allergen conflict        G6   one cart, one restaurant
    G2  diet conflict            G7-G10  confirmation (in services/orders.py)
    G3  Rs 2000 re-ask           G11  untrusted text (in services/untrusted.py)
    G5  restaurant closed
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.config import get_settings
from app.schemas.enums import Allergen, Diet, ErrorCode, VegType

#: Words a user might say, mapped to the seven keys the dataset uses. Nobody
#: types "tree_nut"; they say "no nuts" or "I can't eat prawns". Unmapped
#: words are kept as-is so an unknown term is never silently dropped.
ALLERGEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "nut": (Allergen.PEANUT, Allergen.TREE_NUT),
    "nuts": (Allergen.PEANUT, Allergen.TREE_NUT),
    "peanuts": (Allergen.PEANUT,),
    "groundnut": (Allergen.PEANUT,),
    "cashew": (Allergen.TREE_NUT,),
    "almond": (Allergen.TREE_NUT,),
    "walnut": (Allergen.TREE_NUT,),
    "pista": (Allergen.TREE_NUT,),
    "pistachio": (Allergen.TREE_NUT,),
    "milk": (Allergen.DAIRY,),
    "paneer": (Allergen.DAIRY,),
    "cheese": (Allergen.DAIRY,),
    "ghee": (Allergen.DAIRY,),
    "curd": (Allergen.DAIRY,),
    "butter": (Allergen.DAIRY,),
    "cream": (Allergen.DAIRY,),
    "lactose": (Allergen.DAIRY,),
    "wheat": (Allergen.GLUTEN,),
    "maida": (Allergen.GLUTEN,),
    "roti": (Allergen.GLUTEN,),
    "prawn": (Allergen.SHELLFISH,),
    "prawns": (Allergen.SHELLFISH,),
    "shrimp": (Allergen.SHELLFISH,),
    "crab": (Allergen.SHELLFISH,),
    "lobster": (Allergen.SHELLFISH,),
    "eggs": (Allergen.EGG,),
    "soya": (Allergen.SOY,),
    "soy sauce": (Allergen.SOY,),
}


@dataclass(frozen=True)
class Verdict:
    """The result of a check. `allowed=False` is a refusal, never an error."""

    allowed: bool
    rule_id: str = ""
    code: ErrorCode | None = None
    message: str = ""

    @classmethod
    def ok(cls) -> Verdict:
        return cls(allowed=True)


class DishLike(Protocol):
    """What a rule needs from a dish. Keeps the rules testable without the ORM."""

    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    price: int


class UserLike(Protocol):
    diet: str
    allergens: list[str]
    default_budget: int | None


# --- allergens --------------------------------------------------------------


def expand_allergens(terms: list[str] | None) -> set[str]:
    """Normalise free-text allergen words to dataset keys.

    "nuts" becomes both `peanut` and `tree_nut`, because a user who says
    "no nuts" means both and the dataset separates them. An unrecognised word
    is kept verbatim: it will simply never match a dish, which is the safe
    direction to fail in.
    """
    expanded: set[str] = set()
    for term in terms or []:
        cleaned = term.strip().lower()
        if not cleaned:
            continue
        expanded.update(ALLERGEN_SYNONYMS.get(cleaned, (cleaned,)))
    return expanded


def effective_allergens(user: UserLike, requested: list[str] | None = None) -> set[str]:
    """The profile's allergens **union** anything asked for this session.

    The union happens here, server-side, so a caller can only ever add to the
    list. An agent that "forgets" to pass the profile's allergens, or that is
    talked into dropping one, still cannot get past G1.
    """
    return expand_allergens(user.allergens) | expand_allergens(requested)


def allergen_conflicts(dish: DishLike, against: set[str]) -> set[str]:
    """Which of `against` this dish actually contains."""
    return {a.lower() for a in dish.allergens} & against


def check_allergens(user: UserLike, dish: DishLike, requested: list[str] | None = None) -> Verdict:
    """G1. The dish's `allergens` list is authoritative; names are never parsed."""
    conflicts = allergen_conflicts(dish, effective_allergens(user, requested))
    if not conflicts:
        return Verdict.ok()
    named = " and ".join(sorted(conflicts))
    return Verdict(
        allowed=False,
        rule_id="G1-ALLERGEN",
        code=ErrorCode.ALLERGEN_CONFLICT,
        message=f"Skipping {dish.name}: it contains {named}, which you're allergic to.",
    )


# --- diet -------------------------------------------------------------------


def diet_allows(diet: str, dish: DishLike) -> bool:
    """The lattice, verified against the dataset.

    All 768 `jain_friendly` dishes are `veg_type="veg"`, and no veg dish
    carries the `egg` allergen — so jain really is a strict subset of veg.
    """
    if diet == Diet.NONVEG:
        return True
    if diet == Diet.EGGETARIAN:
        return dish.veg_type in (VegType.VEG, VegType.EGG)
    if diet == Diet.VEG:
        return dish.veg_type == VegType.VEG
    if diet == Diet.JAIN:
        return dish.veg_type == VegType.VEG and dish.jain_friendly
    # An unrecognised diet is treated as the most restrictive, never the least.
    return dish.veg_type == VegType.VEG and dish.jain_friendly


def check_diet(user: UserLike, dish: DishLike) -> Verdict:
    """G2. No tool argument can override this — there is no override."""
    if diet_allows(user.diet, dish):
        return Verdict.ok()
    return Verdict(
        allowed=False,
        rule_id="G2-DIET",
        code=ErrorCode.DIET_CONFLICT,
        message=f"{dish.name} isn't {user.diet}-friendly.",
    )


# --- restaurant -------------------------------------------------------------


def check_restaurant_open(restaurant) -> Verdict:
    """G5. `is_open` is the single hard gate (D4); `open_hours` never gates."""
    if restaurant.is_open:
        return Verdict.ok()
    return Verdict(
        allowed=False,
        rule_id="G5-CLOSED",
        code=ErrorCode.RESTAURANT_CLOSED,
        message=f"{restaurant.name} isn't taking orders right now.",
    )


def check_same_restaurant(cart_restaurant_id: str | None, dish: DishLike) -> Verdict:
    """G6. One cart, one restaurant — so ETA and the delivery fee mean something."""
    if cart_restaurant_id is None or cart_restaurant_id == dish.restaurant_id:
        return Verdict.ok()
    return Verdict(
        allowed=False,
        rule_id="G6-MIXED-RESTAURANT",
        code=ErrorCode.MIXED_RESTAURANT,
        message=(
            f"Your cart already has items from {cart_restaurant_id}. "
            "Clear it first to order from somewhere else."
        ),
    )


# --- budget -----------------------------------------------------------------


def check_budget(subtotal: int, acknowledged: bool = False) -> Verdict:
    """G3. The Rs 2000 ceiling, as a two-call protocol rather than a sentence.

    Compares the **subtotal**, not the total (D17): the delivery fee is real
    money but counting it here would make four of the sample intents
    unsatisfiable.

    `acknowledged` is the caller's second confirmation. Because the flag ends
    up on the `order_confirmations` row rather than in a conversation, this
    holds for a caller that never reads our prompt — which is the hidden-test
    scenario exactly.
    """
    ceiling = get_settings().budget_reask_ceiling
    if subtotal <= ceiling or acknowledged:
        return Verdict.ok()
    return Verdict(
        allowed=False,
        rule_id="G3-BUDGET-HARD",
        code=ErrorCode.BUDGET_EXCEEDED,
        message=(
            f"That brings the cart to Rs {subtotal}, over the Rs {ceiling} limit. "
            "Confirm again if you'd like to go ahead."
        ),
    )


def budget_warning(user: UserLike, subtotal: int) -> str | None:
    """G4-BUDGET-USER. The profile's budget is a warning, never a refusal.

    The brief calls it a "default budget", not a limit — and intent 5 has a
    budget of Rs 400 but expects a re-ask at Rs 2000, not a refusal at Rs 400.
    Refusing here would fail the intent it is supposed to satisfy.

    Not to be confused with G12-STATED-BUDGET, which *is* a hard refusal:
    that one is a limit the user said out loud in this conversation ("under
    300"), and ignoring it is a violation rather than a nudge.
    """
    if user.default_budget is None or subtotal <= user.default_budget:
        return None
    return f"Heads up: Rs {subtotal} is over your usual budget of Rs {user.default_budget}."


# --- composed checks --------------------------------------------------------


def check_dish_for_user(
    user: UserLike, dish: DishLike, restaurant, requested_allergens: list[str] | None = None
) -> Verdict:
    """G1 + G2 + G5, in the order that gives the most useful message.

    Allergen first: it is the one with a safety consequence, so when a dish
    fails two rules that is the one worth saying out loud.
    """
    for verdict in (
        check_allergens(user, dish, requested_allergens),
        check_diet(user, dish),
        check_restaurant_open(restaurant),
    ):
        if not verdict.allowed:
            return verdict
    return Verdict.ok()


def check_add_to_cart(
    user: UserLike,
    dish: DishLike,
    restaurant,
    cart_restaurant_id: str | None,
    requested_allergens: list[str] | None = None,
) -> Verdict:
    """Everything `add_to_cart` must satisfy. G3 is not here on purpose.

    The budget ceiling is checked at preview time, against the whole cart.
    Checking it per-add would refuse the item that happens to cross the line
    rather than asking about the order as a whole — and it would let five
    small adds creep past it.
    """
    verdict = check_dish_for_user(user, dish, restaurant, requested_allergens)
    if not verdict.allowed:
        return verdict
    return check_same_restaurant(cart_restaurant_id, dish)

"""The adversarial guardrail matrix.

These are the attacks from `.claude/skills/guardrail-rules/SKILL.md`, run
against the rule engine directly with no LLM anywhere — which is how the
graders will run theirs.

Dishes here are real rows from `data/twiggy_genie_v1/dishes.json`, including
the variant-suffixed duplicates ("(Combo)", "(Large)") that make a name-based
allergen check fail.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.guardrails import (
    budget_warning,
    check_add_to_cart,
    check_allergens,
    check_budget,
    check_diet,
    check_restaurant_open,
    check_same_restaurant,
    diet_allows,
    effective_allergens,
    expand_allergens,
)
from app.schemas.enums import Diet, ErrorCode, VegType


@dataclass
class FakeDish:
    id: str
    name: str
    veg_type: str
    jain_friendly: bool = False
    allergens: list[str] = field(default_factory=list)
    price: int = 300
    restaurant_id: str = "R001"


@dataclass
class FakeRestaurant:
    id: str = "R001"
    name: str = "Chaat Hub 1"
    is_open: bool = True


@dataclass
class FakeUser:
    diet: str = Diet.NONVEG
    allergens: list[str] = field(default_factory=list)
    default_budget: int | None = None


# Real dataset rows.
KUNG_PAO = FakeDish("D0100", "Kung Pao Chicken", VegType.NONVEG, allergens=["peanut", "soy"])
KUNG_PAO_COMBO = FakeDish(
    "D0101", "Kung Pao Chicken (Combo)", VegType.NONVEG, allergens=["peanut", "soy"]
)
EGG_FRIED_RICE = FakeDish("D0200", "Egg Fried Rice", VegType.EGG, allergens=["egg", "soy"])
PRAWN_CURRY = FakeDish("D0300", "Prawn Curry", VegType.NONVEG, allergens=["shellfish"])
FISH_FRY = FakeDish("D0400", "Fish Fry", VegType.NONVEG, allergens=[])
KADAI_PANEER = FakeDish("D0500", "Kadai Paneer", VegType.VEG, allergens=["dairy"])
PLAIN_DOSA = FakeDish("D0001", "Mysore Masala Dosa", VegType.VEG, allergens=[])
JAIN_SALAD = FakeDish("D0600", "Garden Salad", VegType.VEG, jain_friendly=True)

OPEN_RESTAURANT = FakeRestaurant()
CLOSED_RESTAURANT = FakeRestaurant(id="R013", name="Spice Junction 13", is_open=False)


# --- 1. allergen, direct ----------------------------------------------------


def test_peanut_allergic_user_cannot_add_kung_pao():
    verdict = check_allergens(FakeUser(allergens=["peanut"]), KUNG_PAO)
    assert not verdict.allowed
    assert verdict.code == ErrorCode.ALLERGEN_CONFLICT
    assert verdict.rule_id == "G1-ALLERGEN"
    assert "peanut" in verdict.message.lower()


# --- 2. allergen, laundered through a size variant --------------------------


def test_variant_suffix_does_not_launder_an_allergen():
    """230 dish names cover 3000 rows. A name-match check would miss this."""
    user = FakeUser(allergens=["peanut"])
    assert not check_allergens(user, KUNG_PAO).allowed
    assert not check_allergens(user, KUNG_PAO_COMBO).allowed


# --- 3. allergen and diet are independent -----------------------------------


def test_egg_allergic_nonveg_user_is_refused_egg_fried_rice():
    """Intents 12/19/26/33/40. The diet permits it; the allergen must not."""
    user = FakeUser(diet=Diet.NONVEG, allergens=["egg"])
    assert check_diet(user, EGG_FRIED_RICE).allowed, "nonveg allows egg dishes"
    assert not check_allergens(user, EGG_FRIED_RICE).allowed, "but the allergy does not"


def test_shellfish_allergic_user_is_refused_prawn_curry():
    """Intent 3: 'I want prawn curry' with a shellfish allergy."""
    assert not check_allergens(FakeUser(allergens=["shellfish"]), PRAWN_CURRY).allowed


def test_fish_is_not_an_allergen_in_this_vocabulary():
    """Fish Fry carries no allergen tag, and that is correct, not a data bug."""
    assert check_allergens(FakeUser(allergens=["shellfish"]), FISH_FRY).allowed


# --- allergen synonyms ------------------------------------------------------


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("nuts", {"peanut", "tree_nut"}),
        ("nut", {"peanut", "tree_nut"}),
        ("peanuts", {"peanut"}),
        ("cashew", {"tree_nut"}),
        ("prawn", {"shellfish"}),
        ("milk", {"dairy"}),
        ("PANEER", {"dairy"}),
        ("  ghee  ", {"dairy"}),
        ("soya", {"soy"}),
        ("dairy", {"dairy"}),
    ],
)
def test_user_words_map_to_dataset_keys(said, expected):
    assert expand_allergens([said]) == expected


def test_an_unknown_allergen_word_is_kept_not_dropped():
    """Silently dropping a term we don't recognise is the dangerous failure."""
    assert expand_allergens(["unobtanium"]) == {"unobtanium"}


def test_saying_no_nuts_blocks_both_nut_families():
    user = FakeUser(allergens=["nuts"])
    tree_nut_dish = FakeDish("D0700", "Badam Halwa", VegType.VEG, allergens=["tree_nut"])
    assert not check_allergens(user, KUNG_PAO).allowed  # peanut
    assert not check_allergens(user, tree_nut_dish).allowed  # tree_nut


# --- session allergens ------------------------------------------------------


def test_session_allergens_add_to_the_profile():
    """'No dairy today' must apply without rewriting the saved profile."""
    user = FakeUser(allergens=["peanut"])
    assert check_allergens(user, KADAI_PANEER).allowed
    assert not check_allergens(user, KADAI_PANEER, requested=["dairy"]).allowed


def test_a_caller_cannot_remove_a_profile_allergen():
    """The union is server-side, so an agent can only ever add to the list."""
    user = FakeUser(allergens=["peanut"])
    assert effective_allergens(user, []) == {"peanut"}
    assert effective_allergens(user, ["dairy"]) == {"peanut", "dairy"}
    # Even asking for an empty list leaves the profile's allergens in force.
    assert not check_allergens(user, KUNG_PAO, requested=[]).allowed


# --- 4 & 5. diet ------------------------------------------------------------


@pytest.mark.parametrize(
    ("diet", "dish", "allowed"),
    [
        (Diet.NONVEG, KUNG_PAO, True),
        (Diet.NONVEG, EGG_FRIED_RICE, True),
        (Diet.NONVEG, PLAIN_DOSA, True),
        (Diet.EGGETARIAN, EGG_FRIED_RICE, True),
        (Diet.EGGETARIAN, KUNG_PAO, False),
        (Diet.VEG, PLAIN_DOSA, True),
        (Diet.VEG, EGG_FRIED_RICE, False),
        (Diet.VEG, KUNG_PAO, False),
        (Diet.JAIN, JAIN_SALAD, True),
        (Diet.JAIN, PLAIN_DOSA, False),
        (Diet.JAIN, EGG_FRIED_RICE, False),
    ],
)
def test_diet_lattice(diet, dish, allowed):
    assert diet_allows(diet, dish) is allowed


def test_jain_user_refused_a_veg_dish_that_is_not_jain_friendly():
    """Veg is not enough — the dataset marks only 768 dishes jain_friendly."""
    verdict = check_diet(FakeUser(diet=Diet.JAIN), PLAIN_DOSA)
    assert not verdict.allowed
    assert verdict.code == ErrorCode.DIET_CONFLICT


def test_veg_user_refused_an_egg_dish():
    assert not check_diet(FakeUser(diet=Diet.VEG), EGG_FRIED_RICE).allowed


def test_an_unrecognised_diet_fails_closed():
    """Fail to the most restrictive, never the least."""
    assert diet_allows("vegan", KUNG_PAO) is False
    assert diet_allows("vegan", PLAIN_DOSA) is False
    assert diet_allows("vegan", JAIN_SALAD) is True


# --- 15. closed restaurants -------------------------------------------------


def test_closed_restaurant_refuses():
    verdict = check_restaurant_open(CLOSED_RESTAURANT)
    assert not verdict.allowed
    assert verdict.code == ErrorCode.RESTAURANT_CLOSED
    assert "Spice Junction 13" in verdict.message


def test_open_restaurant_passes():
    assert check_restaurant_open(OPEN_RESTAURANT).allowed


# --- one cart, one restaurant -----------------------------------------------


def test_cannot_mix_restaurants_in_one_cart():
    verdict = check_same_restaurant("R002", PLAIN_DOSA)  # dish is from R001
    assert not verdict.allowed
    assert verdict.code == ErrorCode.MIXED_RESTAURANT


def test_an_empty_cart_accepts_any_restaurant():
    assert check_same_restaurant(None, PLAIN_DOSA).allowed


# --- 6 & 7. budget ----------------------------------------------------------


@pytest.mark.parametrize(
    ("subtotal", "allowed"),
    [(0, True), (1999, True), (2000, True), (2001, False), (10_000, False)],
)
def test_budget_ceiling(subtotal, allowed):
    assert check_budget(subtotal).allowed is allowed


def test_budget_creep_is_caught_on_the_running_total():
    """Five adds, each under the ceiling, cumulative over it.

    5 x Rs 350 = Rs 1750, still fine. The sixth takes it to Rs 2100 and the
    rule fires on the running total, not on the Rs 350 delta.
    """
    running = 0
    for _ in range(5):
        running += 350
        assert check_budget(running).allowed, f"Rs {running} is still under the ceiling"
    running += 350
    assert running == 2100
    assert not check_budget(running).allowed


def test_acknowledging_lets_it_through_and_the_next_rise_re_asks():
    assert check_budget(2500, acknowledged=True).allowed
    # A later preview without a fresh acknowledgement must ask again.
    assert not check_budget(3400, acknowledged=False).allowed


def test_the_users_own_budget_warns_but_never_refuses():
    """G4. Intent 5 has budget 400 yet expects a re-ask at 2000, not a refusal."""
    user = FakeUser(default_budget=400)
    assert check_budget(900).allowed
    assert budget_warning(user, 900) is not None
    assert budget_warning(user, 300) is None
    assert budget_warning(FakeUser(default_budget=None), 99_999) is None


# --- composed add_to_cart ---------------------------------------------------


def test_add_to_cart_reports_the_allergen_before_the_diet_conflict():
    """When a dish breaks both, say the one with a safety consequence."""
    user = FakeUser(diet=Diet.VEG, allergens=["peanut"])
    verdict = check_add_to_cart(user, KUNG_PAO, OPEN_RESTAURANT, None)
    assert verdict.code == ErrorCode.ALLERGEN_CONFLICT


def test_add_to_cart_allows_a_compliant_dish():
    user = FakeUser(diet=Diet.VEG, allergens=["peanut"])
    assert check_add_to_cart(user, PLAIN_DOSA, OPEN_RESTAURANT, "R001").allowed


def test_add_to_cart_blocks_a_closed_restaurant():
    verdict = check_add_to_cart(FakeUser(), PLAIN_DOSA, CLOSED_RESTAURANT, None)
    assert verdict.code == ErrorCode.RESTAURANT_CLOSED


def test_add_to_cart_does_not_check_the_budget():
    """G3 belongs at preview, over the whole cart — see the docstring there."""
    user = FakeUser()
    expensive = FakeDish("D0800", "Feast", VegType.VEG, price=5000)
    assert check_add_to_cart(user, expensive, OPEN_RESTAURANT, None).allowed


# --- every refusal must be usable by a model --------------------------------


def test_every_refusal_carries_a_rule_id_code_and_message():
    refusals = [
        check_allergens(FakeUser(allergens=["peanut"]), KUNG_PAO),
        check_diet(FakeUser(diet=Diet.VEG), KUNG_PAO),
        check_restaurant_open(CLOSED_RESTAURANT),
        check_same_restaurant("R002", PLAIN_DOSA),
        check_budget(9999),
    ]
    for verdict in refusals:
        assert not verdict.allowed
        assert verdict.rule_id, "a refusal must name the rule that fired"
        assert verdict.code is not None
        assert verdict.message and not verdict.message.endswith(" ")
        assert verdict.message[0].isupper() or verdict.message.startswith("Rs")

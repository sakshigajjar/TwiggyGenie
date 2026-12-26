"""The UI projection of a tool result.

Thin by design, but two of these are load-bearing: the bounds (a menu is 25
dishes and a card wall of 25 is not a design) and the ordering (unsafe dishes
are kept, because "the prawn curry has shellfish" is more useful than a
silently shorter menu, but they do not go first).
"""

from __future__ import annotations

from app.agent.cards import MAX_DISH_CARDS, MAX_RESTAURANT_CARDS, cards_for_ui


def _restaurant(i: int) -> dict:
    return {
        "id": f"R{i:03d}",
        "name": f"Place {i}",
        "cuisine": "South Indian",
        "rating": 4.2,
        "is_open": True,
        "eta_minutes": 30,
        "distance_km": 3.1,
        "price_band": 2,
        "matching_dishes": [
            {"id": f"D{i:04d}", "name": "Dosa", "price": 120, "veg_type": "veg", "x": "dropped"}
        ],
    }


def _dish(i: int, safe: bool = True) -> dict:
    return {
        "id": f"D{i:04d}",
        "name": f"Dish {i}",
        "price": 100 + i,
        "veg_type": "veg",
        "spice_level": 2,
        "allergens": [] if safe else ["peanut"],
        "safe_for_you": safe,
        "unsafe_reason": None if safe else "contains peanut",
    }


def test_a_refused_call_has_nothing_to_draw():
    assert cards_for_ui("search_restaurants", {"ok": False, "error_code": "X"}) == []


def test_tools_with_their_own_panel_produce_no_cards():
    """The cart rail and the order stepper already show these. Drawing them
    twice would be noise, not richness."""
    for tool in ("view_cart", "add_to_cart", "preview_order", "place_order", "track_order"):
        assert cards_for_ui(tool, {"ok": True, "cart": {"items": []}}) == []


def test_restaurant_cards_are_bounded():
    payload = {"ok": True, "restaurants": [_restaurant(i) for i in range(1, 21)]}
    cards = cards_for_ui("search_restaurants", payload)
    assert len(cards) == MAX_RESTAURANT_CARDS
    assert cards[0]["kind"] == "restaurant"
    assert cards[0]["id"] == "R001"


def test_a_restaurant_card_carries_what_the_eye_needs():
    card = cards_for_ui("search_restaurants", {"ok": True, "restaurants": [_restaurant(1)]})[0]
    assert card["eta_minutes"] == 30
    assert card["distance_km"] == 3.1
    assert card["is_open"] is True
    assert card["dishes"][0]["veg_type"] == "veg"
    assert "x" not in card["dishes"][0]  # the projection is explicit, not a copy


def test_dish_cards_are_bounded_and_safe_ones_lead():
    payload = {
        "ok": True,
        "restaurant": {"name": "Chaat Hub 1"},
        "dishes": [_dish(1, safe=False), _dish(2), _dish(3, safe=False), _dish(4)],
    }
    cards = cards_for_ui("get_menu", payload)
    assert [c["safe_for_you"] for c in cards] == [True, True, False, False]
    assert cards[0]["restaurant_name"] == "Chaat Hub 1"


def test_unsafe_dishes_are_kept_not_hidden():
    """Same argument as the menu tool itself: an agent that can name the
    reason can offer an alternative."""
    payload = {"ok": True, "restaurant": {}, "dishes": [_dish(1, safe=False)]}
    card = cards_for_ui("get_menu", payload)[0]
    assert card["safe_for_you"] is False
    assert card["unsafe_reason"] == "contains peanut"
    assert card["allergens"] == ["peanut"]


def test_a_long_menu_is_cut_to_the_card_limit():
    payload = {"ok": True, "restaurant": {}, "dishes": [_dish(i) for i in range(25)]}
    assert len(cards_for_ui("get_menu", payload)) == MAX_DISH_CARDS

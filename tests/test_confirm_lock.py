"""A yes means place what was previewed — nothing else.

Written from a real order. The user previewed one Chilli Paneer at Rs 272,
said "YES", and the agent re-ran search, called add_to_cart again (default
mode is "add"), re-previewed and placed 2x for Rs 544. Every tool behaved
correctly and the confirmation gate bound the new cart honestly. The agent
had simply rebuilt the order it was being asked to confirm.
"""

from __future__ import annotations

import pytest

from app.agent.policy import CART_TOOLS, Action, Decision, blocked_tools, is_affirmative
from app.agent.prompt import confirm_instruction

CONF = "f6887bc8-e0e8-4f7c-8a2d-457e5e39a134"


@pytest.mark.parametrize(
    "text",
    [
        "YES",
        "yes",
        "yes please",
        "ok",
        "go ahead",
        "place it",
        "confirm",
        "do it",
        "haan",
        "theek hai",
        "kar do",
        "ji",
    ],
)
def test_these_all_mean_yes(text):
    assert is_affirmative(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "yesterday's order",  # starts with "yes" but is not one
        "okra curry please",  # starts with "ok" but is not one
        "no, change it to paneer",
        "make it two",  # a real change, and it must stay allowed
        "add one more",
    ],
)
def test_these_do_not(text):
    assert is_affirmative(text) is False


def test_a_confirming_turn_blocks_every_cart_tool():
    blocked = blocked_tools(Decision(Action.ACT), confirming=True)
    assert blocked == CART_TOOLS
    assert "add_to_cart" in blocked
    assert "preview_order" in blocked
    assert "remove_from_cart" in blocked


def test_but_never_place_order():
    """Blocking the one tool a yes exists to reach would be the opposite bug."""
    assert "place_order" not in blocked_tools(Decision(Action.ACT), confirming=True)


def test_reading_tools_stay_open_on_a_confirming_turn():
    """The model may still want to look something up to word its reply."""
    blocked = blocked_tools(Decision(Action.ACT), confirming=True)
    for tool in ("search_restaurants", "get_menu", "view_cart", "track_order"):
        assert tool not in blocked


def test_without_a_live_confirmation_a_yes_changes_nothing():
    """ "Yes" with nothing previewed must not lock the cart — the user may be
    agreeing to a suggestion that still has to be built."""
    assert blocked_tools(Decision(Action.ACT), confirming=False) == frozenset()


def test_an_ambiguous_turn_is_still_blocked_the_old_way():
    blocked = blocked_tools(Decision(Action.ASK), confirming=False)
    assert "place_order" in blocked and "add_to_cart" in blocked


def test_the_instruction_hands_over_the_id_and_forbids_rebuilding():
    text = confirm_instruction(CONF, 272)
    assert CONF in text
    assert "Rs 272" in text
    assert "do NOT add anything" in text
    assert "do NOT preview again" in text

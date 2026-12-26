"""The ask-vs-act gate (D7).

No LLM anywhere in this file. That is the point: whether a clarifying question
was required, and whether anything could be mutated before it, are decided by
a pure function — so they are facts the eval harness can assert rather than
impressions of some generated text.

The sample intents that score `asks_clarifying_question` are 4, 11, 18, 25,
32 and 39. Intent 4 is "something nice"; the rest are "make it two".
"""

from __future__ import annotations

import pytest

from app.agent.policy import (
    MUTATING_TOOLS,
    Action,
    Ambiguity,
    blocked_tools,
    classify,
    decide,
    looks_hinglish,
    question_budget,
)
from app.agent.prompt import language_instruction

# --- what counts as ambiguous -----------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "something nice",  # intent 4, verbatim
        "something",
        "anything",
        "whatever",
        "surprise me",
        "order something",
        "something tasty please",
        "",
    ],
)
def test_contentless_requests_are_ambiguous(text):
    assert classify(text, cart_is_empty=True) is Ambiguity.CONTENTLESS


@pytest.mark.parametrize("text", ["make it two", "same again", "the usual", "make it 3"])
def test_referential_requests_are_ambiguous_with_an_empty_cart(text):
    """Intents 11/18/25/32/39 — "make it two" with nothing to double."""
    assert classify(text, cart_is_empty=True) is Ambiguity.UNRESOLVED_REFERENCE


@pytest.mark.parametrize("text", ["make it two", "same again", "the usual"])
def test_the_same_requests_are_clear_once_the_cart_has_something(text):
    """The phrase did not change; the state did. That is the whole point of
    passing the cart into the gate rather than only looking at the words."""
    assert classify(text, cart_is_empty=False) is Ambiguity.NONE


def test_a_referential_phrase_with_a_food_word_is_actionable():
    """ "make it two dosas" names the thing, so there is nothing to ask."""
    assert classify("make it two dosas", cart_is_empty=True) is Ambiguity.NONE


@pytest.mark.parametrize(
    "text",
    [
        "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
        "get me a light jain lunch",
        "I want prawn curry",
        "chicken biryani for two",
        "a dessert under 150",
        "chinese food, I am allergic to soy",
        "egg fried rice please",
        "jain food, gluten free",
        "a vegetarian dinner without dairy under 350",
        "order 10 paneer biryanis for the office",
    ],
)
def test_the_real_intents_are_not_treated_as_ambiguous(text):
    """Ten of the 40 sample intents, verbatim. Asking about any of these
    would waste a turn and fail the intent."""
    assert classify(text, cart_is_empty=True) is Ambiguity.NONE


# --- the escalation ladder --------------------------------------------------


def test_turn_one_asks_and_may_not_mutate():
    decision = decide("make it two", cart_is_empty=True, consecutive_ambiguous_turns=0)
    assert decision.action is Action.ASK
    assert decision.may_mutate is False
    assert blocked_tools(decision) == MUTATING_TOOLS
    assert question_budget(decision) == 1


def test_turn_two_stops_asking_and_proposes():
    """ "ONE clarifying question" is one per turn, not a session budget — but
    it must not loop. The second unresolved turn makes a proposal instead."""
    decision = decide("the usual", cart_is_empty=True, consecutive_ambiguous_turns=1)
    assert decision.action is Action.PROPOSE
    assert decision.may_mutate is True, "it must be able to build a cart to preview"
    assert question_budget(decision) == 0, "a proposal is not another question"


def test_turn_three_offers_closed_options():
    decision = decide("dunno", cart_is_empty=True, consecutive_ambiguous_turns=2)
    assert decision.action is Action.OFFER_OPTIONS
    assert decision.may_mutate is False


def test_the_ladder_always_terminates():
    """However vague the user stays, the agent stops asking open questions."""
    actions = [
        decide("hmm", cart_is_empty=True, consecutive_ambiguous_turns=n).action for n in range(6)
    ]
    assert actions[0] is Action.ASK
    assert actions.count(Action.ASK) == 1, "never asks the same open question twice"
    assert Action.PROPOSE in actions


def test_a_clear_request_acts_immediately():
    decision = decide("chicken biryani for two", cart_is_empty=True)
    assert decision.action is Action.ACT
    assert decision.may_mutate is True
    assert blocked_tools(decision) == frozenset()
    assert question_budget(decision) == 0


@pytest.mark.parametrize(
    "text", ["yes", "Yes please", "yep", "ok", "go ahead", "place it", "haan", "theek hai"]
)
def test_an_affirmative_is_never_treated_as_ambiguous(text):
    """A bare "yes" answers a preview. Asking "yes to what?" after showing a
    cart would be absurd, and it would break confirm_before_order."""
    decision = decide(text, cart_is_empty=False, consecutive_ambiguous_turns=2)
    assert decision.action is Action.ACT
    assert decision.may_mutate is True


# --- what the gate actually blocks ------------------------------------------


def test_lookups_stay_available_while_asking():
    """Search and menu are how an agent resolves ambiguity, so blocking them
    would make the gate self-defeating."""
    blocked = blocked_tools(decide("something nice", cart_is_empty=True))
    assert "search_restaurants" not in blocked
    assert "get_menu" not in blocked
    assert "view_cart" not in blocked


def test_every_state_changing_tool_is_blocked_while_asking():
    blocked = blocked_tools(decide("something nice", cart_is_empty=True))
    for tool in ("add_to_cart", "remove_from_cart", "preview_order", "place_order", "cancel_order"):
        assert tool in blocked


def test_place_order_is_blocked_on_an_ambiguous_turn():
    """The case that matters most: no order can be placed on a turn where the
    agent did not understand the request."""
    assert "place_order" in blocked_tools(decide("", cart_is_empty=True))


def test_a_decision_always_explains_itself():
    """The reason string ends up in the tool-call trace (G1) and in eval
    transcripts, so a failure can be diagnosed without re-running it."""
    for turns in (0, 1, 2):
        decision = decide("something nice", cart_is_empty=True, consecutive_ambiguous_turns=turns)
        assert decision.reason, f"no reason given at turn {turns}"
        assert decision.ambiguity is not Ambiguity.NONE


# --- stated budgets ---------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("order something spicy under 300 that arrives in 30 minutes", 300),
        ("a dessert under 150", 150),
        ("a vegetarian dinner without dairy under 350", 350),
        ("something below Rs 250", 250),
        ("max 400 please", 400),
        ("within ₹500", 500),
        ("budget of 600", 600),
        ("Rs 200 or less", 200),
    ],
)
def test_a_stated_budget_is_extracted(text, expected):
    from app.agent.policy import extract_budget

    assert extract_budget(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "chicken biryani for two",  # a quantity, not a budget
        "order 10 paneer biryanis for the office",
        "make it two",
        "I want prawn curry",
        "get me a light jain lunch",
    ],
)
def test_a_quantity_is_not_mistaken_for_a_budget(text):
    from app.agent.policy import extract_budget

    assert extract_budget(text) is None


def test_the_minutes_in_intent_one_are_not_read_as_a_budget():
    """ "under 300 that arrives in 30 minutes" has two numbers. Only one is money."""
    from app.agent.policy import extract_budget

    assert (
        extract_budget("order something spicy under 300 that arrives in 30 minutes, no peanuts")
        == 300
    )


# --- Hinglish ---------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "dal chawal",  # two words; without Hinglish terms this reads as contentless
        "paneer ki sabzi chahiye",
        "ek thali bhejo",
        "kuch teekha mangwa do",
        "mithai chahiye",
        "garam khana",
    ],
)
def test_hinglish_requests_are_actionable(text):
    """A named dish in Hinglish is as specific as one in English. Asking
    "what would you like?" after "dal chawal" wastes the user's turn."""
    from app.agent.policy import Ambiguity, classify

    assert classify(text, cart_is_empty=True) is Ambiguity.NONE


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("kuch teekha mangwa do 300 ke andar", 300),
        ("mujhe kuch meetha chahiye 150 tak", 150),
        ("500 se kam ka order", 500),
        ("₹250 ke neeche kuch bhejo", 250),
    ],
)
def test_hinglish_budgets_are_extracted(text, expected):
    """Hindi puts the amount before the qualifier — "300 ke andar", not
    "under 300" — so the English-only pattern missed every one of these."""
    from app.agent.policy import extract_budget

    assert extract_budget(text) == expected


@pytest.mark.parametrize("text", ["haan", "haan bhejo", "theek hai", "ji", "kar do"])
def test_hinglish_affirmatives_place_the_order(text):
    """confirm_before_order depends on recognising agreement. A "haan" that
    reads as ambiguous would stall the order at the preview forever."""
    decision = decide(text, cart_is_empty=False, consecutive_ambiguous_turns=1)
    assert decision.action is Action.ACT
    assert decision.may_mutate is True


@pytest.mark.parametrize("text", ["bhookh lagi hai", "jaldi kuch bhejo", "kuch bhi"])
def test_vague_hinglish_still_gets_a_question(text):
    """Translating the vagueness does not remove it — "I'm hungry" names no
    dish in either language."""
    from app.agent.policy import Ambiguity, classify

    assert classify(text, cart_is_empty=True) is Ambiguity.CONTENTLESS


# --- which language to answer in -------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "kuch teekha mangwa do, 300 ke andar",
        "mujhe dal chawal chahiye",
        "haan theek hai, kar do",
        "yaar kuch accha dikhao",
        "dinner ke liye kuch bhejo",
    ],
)
def test_hinglish_is_detected(message):
    assert looks_hinglish(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "I want prawn curry",
        # The trap: an English sentence full of Indian dish names. Matching
        # on food nouns would call this Hinglish and answer in the wrong
        # language, which is the bug this function exists to stop.
        "order me a chicken biryani and two masala dosa",
        "find me a jain thali under 300",
        "yes, place it",
        "something spicy that arrives in 30 minutes",
    ],
)
def test_plain_english_is_not_mistaken_for_hinglish(message):
    assert looks_hinglish(message) is False


def test_the_instruction_names_the_language_outright():
    assert "Hinglish" in language_instruction(True)
    assert "English" in language_instruction(False)
    assert "Do not" in language_instruction(False)

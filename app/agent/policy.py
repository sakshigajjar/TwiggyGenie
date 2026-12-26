"""Ask vs act (D7).

The walkthrough will ask "how does the agent decide to ask rather than act?",
and the answer needs to be a function, not a vibe. This is that function.

The prompt still *writes* the question, because a model phrases "two of what —
your cart is empty" better than any template. But whether a question was
required, and whether anything was mutated before it, are facts — and facts
belong in code that can be unit-tested with no LLM in the loop.

Nothing here touches the database or the network. Everything takes plain data
and returns plain data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

#: Tools that change state. The gate blocks exactly these on an ambiguous
#: turn; search and menu lookups stay available, because looking things up is
#: how an agent resolves ambiguity in the first place.
MUTATING_TOOLS = frozenset(
    {"add_to_cart", "remove_from_cart", "preview_order", "place_order", "cancel_order"}
)

#: Phrases that refer to something earlier without naming it. "Make it two" is
#: the most common multi-turn line in the sample intents and means nothing on
#: its own.
_REFERENTIAL = re.compile(
    r"\b(make it|same again|the usual|that one|those|it|them|again|another)\b", re.IGNORECASE
)

#: A request with no food signal at all. "Something nice" is intent 4.
_CONTENTLESS = re.compile(
    r"^\s*(something|anything|whatever|surprise me|food|order something)"
    r"(\s+(nice|good|tasty|cheap|quick|please))*\s*[.!?]*\s*$",
    re.IGNORECASE,
)

#: Words that carry enough meaning to act on, even in a short message. The
#: trailing "s?" matters more than it looks: "make it two dosas" is a clear
#: request where "make it two" is not.
_FOOD_SIGNAL = re.compile(
    r"\b(biryani|dosa|paneer|chicken|mutton|prawn|crab|fish|egg|noodle|rice|roll|"
    r"curry|salad|bowl|halwa|jamun|kheer|lassi|samosa|chaat|tikka|idli|vada|"
    r"veg|vegetarian|jain|dessert|sweet|spicy|chinese|south indian|north indian|"
    r"street food|seafood|healthy|lunch|dinner|breakfast|snack|"
    # Hinglish. Needed most for short messages: "dal chawal" is two words and
    # would otherwise be read as contentless, so the gate would ask a question
    # about a request that already named the food.
    r"khana|khane|nashta|thali|sabzi|sabji|dal|chawal|roti|naan|mithai|"
    r"teekha|tikha|masaledar|mirchi|meetha|namkeen|garam|thanda)s?\b",
    re.IGNORECASE,
)

#: An explicit dataset id names exactly one thing, so a turn containing one is
#: always actionable.
_EXPLICIT_ID = re.compile(r"\b([RD]\d{3,4})\b", re.IGNORECASE)

#: Below this many words, a message with no food signal carries nothing to act
#: on. "dunno", "hmm", "you pick" are what a user actually replies when a
#: clarifying question did not help — and without catching them the escalation
#: ladder never fires, because that is exactly what turn two looks like.
_SHORT_REPLY_WORDS = 3

_AFFIRMATIVE = re.compile(
    r"^\s*(yes|yeah|yep|yup|ok|okay|sure|go ahead|place it|confirm|do it|"
    r"haan|haa|ji|theek hai|kar do)\b",
    re.IGNORECASE,
)


#: Hindi function words, romanised. Deliberately *grammar*, not food nouns:
#: "chicken biryani" is English with an Indian dish in it, while "biryani
#: mangwa do" is Hinglish. Matching on dish names would call every order
#: Hinglish, which is exactly the mistake that makes this worth doing in code.
_HINGLISH = re.compile(
    r"\b(hai|hain|nahi|nahin|kya|kuch|karo|kar do|chahiye|chahta|chahte|mangwa|"
    r"mangva|bhejo|dedo|de do|mujhe|mera|meri|aap|aapka|hum|humein|yaar|bhai|"
    r"ke andar|ke under|tak|se kam|ke neeche|ke liye|wala|wali|thoda|zyada|"
    r"accha|achha|theek|bilkul|abhi|jaldi|haan|haa|ji)\b",
    re.IGNORECASE,
)


def looks_hinglish(text: str) -> bool:
    """Whether the user wrote Hinglish, by function words rather than nouns.

    The system prompt already says "answer in the language they wrote in" and
    the model still replied in Hinglish to a plain English message. Same
    lesson as `extract_budget`: a prompt is a hint, a function is a
    guarantee, so the turn instruction names the language outright.
    """
    return bool(_HINGLISH.search(text or ""))


class Ambiguity(StrEnum):
    """Why a turn could not be acted on. Drives what the agent does next."""

    NONE = "none"
    #: No food signal at all — "something nice".
    CONTENTLESS = "contentless"
    #: Refers to something that does not exist yet — "make it two", empty cart.
    UNRESOLVED_REFERENCE = "unresolved_reference"


class Action(StrEnum):
    ACT = "act"
    #: Turn 1: ask exactly one question, mutate nothing.
    ASK = "ask"
    #: Turn 2: stop asking. Assume, say so, and preview.
    PROPOSE = "propose"
    #: Turn 3+: a closed question with at most three concrete options.
    OFFER_OPTIONS = "offer_options"


@dataclass(frozen=True)
class Decision:
    action: Action
    ambiguity: Ambiguity = Ambiguity.NONE
    reason: str = ""

    @property
    def may_mutate(self) -> bool:
        """Only ACT and PROPOSE may call a mutating tool.

        PROPOSE may, because its whole purpose is to build a cart and show a
        preview. That is safe: the guardrails bound a wrong guess, and
        `place_order` still needs a confirmation id and an explicit yes.
        """
        return self.action in (Action.ACT, Action.PROPOSE)


def classify(text: str, cart_is_empty: bool, has_order_history: bool = False) -> Ambiguity:
    """Why this turn is ambiguous, if it is. Pure string and state inspection."""
    message = (text or "").strip()
    if not message:
        return Ambiguity.CONTENTLESS

    # An id names exactly one thing, so there is never anything to ask.
    if _EXPLICIT_ID.search(message):
        return Ambiguity.NONE

    has_food_signal = bool(_FOOD_SIGNAL.search(message))

    if _CONTENTLESS.match(message) and not has_food_signal:
        return Ambiguity.CONTENTLESS

    # "Make it two" is only ambiguous when there is nothing to make two of.
    # The phrase is identical either way; the cart is what decides.
    if _REFERENTIAL.search(message) and not has_food_signal:
        if cart_is_empty and not has_order_history:
            return Ambiguity.UNRESOLVED_REFERENCE
        return Ambiguity.NONE

    # A short reply with no food in it — "dunno", "hmm", "you pick". Without
    # this the escalation ladder never fires, because the second turn of a
    # failed clarification usually looks like this.
    if not has_food_signal and len(message.split()) <= _SHORT_REPLY_WORDS:
        return Ambiguity.CONTENTLESS

    return Ambiguity.NONE


def decide(
    text: str,
    cart_is_empty: bool,
    consecutive_ambiguous_turns: int = 0,
    has_order_history: bool = False,
) -> Decision:
    """What the agent may do this turn.

    `consecutive_ambiguous_turns` counts turns already spent failing to
    resolve. It is what stops the loop: ask once, then make progress.
    """
    if _AFFIRMATIVE.match((text or "").strip()):
        # A bare "yes" is never ambiguous — it is an answer to a preview.
        return Decision(Action.ACT)

    ambiguity = classify(text, cart_is_empty, has_order_history)
    if ambiguity is Ambiguity.NONE:
        return Decision(Action.ACT)

    if consecutive_ambiguous_turns == 0:
        return Decision(
            Action.ASK,
            ambiguity,
            "First ambiguous turn: ask exactly one question and change nothing.",
        )
    if consecutive_ambiguous_turns == 1:
        return Decision(
            Action.PROPOSE,
            ambiguity,
            (
                "Still ambiguous after one question. Stop asking: take the most "
                "likely reading, say what you assumed, and show a preview. A wrong "
                "guess is safe because nothing is ordered without an explicit yes."
            ),
        )
    return Decision(
        Action.OFFER_OPTIONS,
        ambiguity,
        "Two questions have not resolved it. Offer at most three concrete options.",
    )


#: "under 300", "below Rs 350", "max 150", "within 200", "400 or less".
#: Deliberately does not match "for two" or "10 biryanis" — a quantity is not
#: a budget.
_BUDGET = re.compile(
    r"(?:under|below|less than|at most|max(?:imum)?|within|upto|up to|budget of)"
    r"\s*(?:rs\.?|inr|₹)?\s*(\d{2,5})"
    r"|(?:rs\.?|inr|₹)\s*(\d{2,5})\s*(?:or less|or under|max)"
    # Hindi puts the amount before the qualifier: "300 ke andar", "300 tak".
    r"|(?:rs\.?|inr|₹)?\s*(\d{2,5})\s*(?:ke andar|ke under|tak|se kam|ke neeche)",
    re.IGNORECASE,
)


def extract_budget(text: str) -> int | None:
    """A spending limit the user stated in words, or None.

    This exists because the prompt asking the model to pass `max_subtotal`
    was not enough: an eval run ordered a Rs 296 dessert against "under 150".
    Spotting the number is easy and the model mostly does it; *reliably*
    passing it is not, so the loop extracts it here and injects it whether
    the model remembered or not. Same shape as the ask-vs-act gate — the
    prompt asks, the code guarantees.
    """
    match = _BUDGET.search(text or "")
    if not match:
        return None
    value = match.group(1) or match.group(2) or match.group(3)
    return int(value) if value else None


#: Everything that changes the cart. On a confirming turn these are blocked
#: and only `place_order` survives, so "yes" can mean exactly one thing.
CART_TOOLS = frozenset({"add_to_cart", "remove_from_cart", "preview_order"})


def is_affirmative(text: str) -> bool:
    """Whether this turn is the user saying yes to something already offered."""
    return bool(_AFFIRMATIVE.match((text or "").strip()))


def blocked_tools(decision: Decision, confirming: bool = False) -> frozenset[str]:
    """Which tools the loop must refuse to dispatch this turn.

    `confirming` is a yes against a live confirmation. It blocks every cart
    tool, because the only honest reading of "yes" is "place the thing you
    just showed me" — see the comment on CONFIRM_INSTRUCTION for the
    production bug that put this here.
    """
    if confirming:
        return CART_TOOLS
    return frozenset() if decision.may_mutate else MUTATING_TOOLS


def question_budget(decision: Decision) -> int:
    """At most one question per turn. M4 says ONE, so this is a cap, not a hope."""
    return 1 if decision.action in (Action.ASK, Action.OFFER_OPTIONS) else 0

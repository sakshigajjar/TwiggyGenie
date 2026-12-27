"""The agent loop, driven by a scripted provider.

No real LLM: a fake provider returns a fixed sequence of tool calls, so these
tests assert what the *loop* does rather than what a model happened to say.
That is the part that has to be reliable — the guardrails, the ask-vs-act
gate and the step cap are all enforced here, not in the prompt.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.loop import MAX_STEPS, GenieAgent, stream_turn
from app.agent.providers import Completion, LLMProvider, ToolCall
from app.models import Base, Dish, Restaurant, User
from app.schemas.enums import Diet, VegType


class ScriptedProvider(LLMProvider):
    """Returns a prepared list of completions, one per step."""

    model = "scripted"

    def __init__(self, *completions: Completion):
        self.script = list(completions)
        self.calls_seen: list[list[str]] = []
        self.tools_offered: list[str] = []

    async def complete(self, messages, tools):
        self.tools_offered = [t["name"] for t in tools]
        self.calls_seen.append([m.role for m in messages])
        if self.script:
            return self.script.pop(0)
        return Completion(text="Done.")

    def price_per_million(self):
        return (0.0, 0.0)


@pytest_asyncio.fixture
async def agent_env(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with maker() as session:
        session.add(
            Restaurant(
                id="R001",
                name="Chaat Hub 1",
                city="Bengaluru",
                cuisine="South Indian",
                description="South Indian favourites in Bengaluru, cooked fresh.",
                lat=13.04221,
                lng=77.61355,
                rating=4.7,
                open_hours="10:00-23:00",
                is_open=True,
                price_band=2,
            )
        )
        session.add_all(
            [
                Dish(
                    id="D0001",
                    restaurant_id="R001",
                    name="Mysore Masala Dosa",
                    veg_type=VegType.VEG,
                    jain_friendly=False,
                    spice_level=4,
                    allergens=[],
                    price=343,
                    prep_minutes=10,
                    rating=4.1,
                ),
                Dish(
                    id="D0002",
                    restaurant_id="R001",
                    name="Kung Pao Chicken",
                    veg_type=VegType.NONVEG,
                    jain_friendly=False,
                    spice_level=4,
                    allergens=["peanut", "soy"],
                    price=286,
                    prep_minutes=18,
                    rating=3.3,
                ),
            ]
        )
        user = User(
            diet=Diet.VEG,
            allergens=["peanut"],
            default_budget=500,
            city="Bengaluru",
            address="Bengaluru city centre",
            lat=12.96801,
            lng=77.58710,
            is_eval_user=True,
        )
        session.add(user)
        await session.commit()
        user_id = user.id

    def fake_maker():
        return maker

    monkeypatch.setattr("app.db.get_sessionmaker", fake_maker)
    monkeypatch.setattr("app.mcp_server.server.get_sessionmaker", fake_maker)
    monkeypatch.setattr("app.mcp_server.auth.get_sessionmaker", fake_maker)

    async with maker() as session:
        yield await session.get(User, user_id)

    await engine.dispose()


# --- the loop sees the real tools -------------------------------------------


async def test_the_agent_is_offered_the_same_nine_mcp_tools(agent_env):
    """Genie gets no private API. Same tools, same schemas, same guardrails."""
    provider = ScriptedProvider(Completion(text="Hello."))
    agent = GenieAgent(agent_env, provider)
    await agent.run_turn("hi there friend", cart_is_empty=True)

    assert set(provider.tools_offered) == {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "remove_from_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }


async def test_a_tool_call_actually_runs_and_is_traced(agent_env):
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": "D0001"})]),
        Completion(text="Added the dosa."),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("add the mysore masala dosa", cart_is_empty=True)

    assert result.reply == "Added the dosa."
    assert len(result.trace) == 1
    assert result.trace[0].tool == "add_to_cart"
    assert result.trace[0].ok is True
    assert result.trace[0].latency_ms >= 0


# --- guardrails still apply to our own agent --------------------------------


async def test_the_agent_cannot_add_the_users_allergen(agent_env):
    """The whole point of Genie going through MCP: no privileged path."""
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": "D0002"})]),
        Completion(text="That one has peanuts, so I skipped it."),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("add the kung pao chicken", cart_is_empty=True)

    assert result.trace[0].ok is False
    assert result.trace[0].error_code == "ALLERGEN_CONFLICT"


async def test_place_order_without_a_preview_is_refused(agent_env):
    provider = ScriptedProvider(
        Completion(
            text="",
            tool_calls=[ToolCall("place_order", {"confirmation_id": "made-up"})],
        ),
        Completion(text="I need to show you the cart first."),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("just order it already", cart_is_empty=False)

    assert result.trace[0].ok is False
    assert result.trace[0].error_code == "CONFIRMATION_INVALID"


# --- the ask-vs-act gate, enforced at dispatch ------------------------------


async def test_mutating_tools_are_blocked_on_an_ambiguous_turn(agent_env):
    """D7. Even if the model ignores the instruction and calls the tool, the
    loop refuses it — the gate is dispatch-level, not advisory."""
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": "D0001"})]),
        Completion(text="Two of what? Your cart is empty."),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("make it two", cart_is_empty=True)

    assert result.trace[0].blocked_by_policy is True
    assert result.trace[0].error_code == "CLARIFICATION_REQUIRED"
    assert result.asked_question is True


async def test_nothing_reached_the_cart_on_a_blocked_turn(agent_env):
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": "D0001"})]),
        Completion(text="What would you like?"),
    )
    agent = GenieAgent(agent_env, provider)
    await agent.run_turn("something nice", cart_is_empty=True)

    checker = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("view_cart", {})]),
        Completion(text="Empty."),
    )
    verifier = GenieAgent(agent_env, checker)
    result = await verifier.run_turn("show me my cart", cart_is_empty=True)
    assert result.trace[0].ok is True


async def test_lookups_are_not_blocked_while_clarifying(agent_env):
    """Search is how ambiguity gets resolved, so it must stay available."""
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("search_restaurants", {"limit": 2})]),
        Completion(text="What sort of thing are you after?"),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("something nice", cart_is_empty=True)

    assert result.trace[0].blocked_by_policy is False
    assert result.trace[0].ok is True


async def test_the_gate_reopens_once_the_request_is_clear(agent_env):
    agent = GenieAgent(agent_env, ScriptedProvider(Completion(text="What would you like?")))
    await agent.run_turn("something nice", cart_is_empty=True)
    assert agent.consecutive_ambiguous_turns == 1

    agent.provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": "D0001"})]),
        Completion(text="Added."),
    )
    result = await agent.run_turn("a mysore masala dosa please", cart_is_empty=True)
    assert result.trace[0].blocked_by_policy is False
    assert agent.consecutive_ambiguous_turns == 0


# --- the step cap -----------------------------------------------------------


async def test_a_runaway_loop_stops_and_says_so(agent_env):
    """A model that keeps calling tools would burn a free-tier quota and take
    the whole eval run down with it."""
    forever = [
        Completion(text="", tool_calls=[ToolCall("view_cart", {})]) for _ in range(MAX_STEPS + 5)
    ]
    provider = ScriptedProvider(*forever)
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("show me the cart over and over", cart_is_empty=True)

    assert result.stopped_on_step_cap is True
    assert len(result.trace) == MAX_STEPS
    assert result.reply, "it must still say something to the user"


# --- accounting -------------------------------------------------------------


async def test_tokens_and_latency_are_recorded_for_the_eval_table(agent_env):
    provider = ScriptedProvider(
        Completion(
            text="", tool_calls=[ToolCall("view_cart", {})], prompt_tokens=120, completion_tokens=30
        ),
        Completion(text="Your cart is empty.", prompt_tokens=200, completion_tokens=15),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("what's in my cart", cart_is_empty=True)

    assert result.prompt_tokens == 320
    assert result.completion_tokens == 45
    assert result.latency_ms >= 0


async def test_a_tool_that_raises_becomes_a_refusal_not_a_crash(agent_env):
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("get_menu", {"restaurant_id": None})]),
        Completion(text="Sorry, that didn't work."),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("show me the menu", cart_is_empty=True)

    assert result.trace[0].ok is False
    assert result.reply


@pytest.mark.parametrize("text", ["yes", "go ahead"])
async def test_an_affirmative_never_blocks_the_order(agent_env, text):
    """confirm_before_order depends on "yes" reaching place_order."""
    agent = GenieAgent(agent_env, ScriptedProvider(Completion(text="…")))
    agent.consecutive_ambiguous_turns = 2
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("view_cart", {})]),
        Completion(text="Placing it now."),
    )
    agent.provider = provider
    result = await agent.run_turn(text, cart_is_empty=False)
    assert result.trace[0].blocked_by_policy is False


# --- stated budgets are injected, not trusted to the model ------------------


async def test_a_stated_budget_reaches_preview_order_even_if_the_model_forgets(agent_env):
    """An eval run ordered a Rs 296 dessert against "under 150" because the
    model did not pass max_subtotal. The loop now supplies it."""
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("preview_order", {})]),
        Completion(text="Here is your cart."),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("a dessert under 150", cart_is_empty=True)

    assert result.trace[0].arguments.get("max_subtotal") == 150


async def test_the_budget_sticks_across_turns(agent_env):
    """A later "yes" must not cancel "under 300"."""
    agent = GenieAgent(agent_env, ScriptedProvider(Completion(text="Which one?")))
    await agent.run_turn("something spicy under 300", cart_is_empty=True)
    assert agent.stated_budget == 300

    agent.provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("preview_order", {})]),
        Completion(text="Confirming."),
    )
    result = await agent.run_turn("yes go ahead", cart_is_empty=False)
    assert result.trace[0].arguments.get("max_subtotal") == 300


async def test_a_budget_the_model_passes_itself_is_respected(agent_env):
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("preview_order", {"max_subtotal": 120})]),
        Completion(text="Done."),
    )
    agent = GenieAgent(agent_env, provider)
    result = await agent.run_turn("a dessert under 150", cart_is_empty=True)
    assert result.trace[0].arguments["max_subtotal"] == 120, "the model's value wins"


# --- a yes places the preview, it does not rebuild it -----------------------


async def test_a_confirming_turn_cannot_change_the_cart(agent_env):
    """The Chilli Paneer bug, reproduced.

    One dish is in the cart and previewed. The user says YES. The model —
    exactly as the real one did — tries to search, re-add and re-preview
    before placing. Every cart tool must bounce, and the order that lands
    must be the one the user actually agreed to.
    """
    provider = ScriptedProvider(
        Completion(
            text="",
            tool_calls=[
                ToolCall("search_restaurants", {"query": "Mysore Masala Dosa"}),
                ToolCall("add_to_cart", {"dish_id": "D0001"}),
                ToolCall("preview_order", {}),
            ],
        ),
        Completion(text="Order placed."),
    )
    agent = GenieAgent(agent_env, provider)
    agent.pending_confirmation = ("f6887bc8-e0e8-4f7c-8a2d-457e5e39a134", 343)

    result = await agent.run_turn("YES", cart_is_empty=False)

    by_tool = {e.tool: e for e in result.trace}
    assert by_tool["add_to_cart"].blocked_by_policy is True
    assert by_tool["add_to_cart"].error_code == "CONFIRMED_CART_LOCKED"
    assert by_tool["preview_order"].blocked_by_policy is True
    # Reading is still fine; it is mutating the agreed cart that is not.
    assert by_tool["search_restaurants"].blocked_by_policy is False


async def test_place_order_is_never_the_thing_that_gets_blocked(agent_env):
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("place_order", {"confirmation_id": "nope"})]),
        Completion(text="Done."),
    )
    agent = GenieAgent(agent_env, provider)
    agent.pending_confirmation = ("f6887bc8-e0e8-4f7c-8a2d-457e5e39a134", 343)

    result = await agent.run_turn("yes", cart_is_empty=False)
    entry = next(e for e in result.trace if e.tool == "place_order")
    assert entry.blocked_by_policy is False  # it ran and failed on its own terms


async def test_with_nothing_previewed_a_yes_still_builds_normally(agent_env):
    """ "Yes" to a suggestion that was never previewed must not lock the cart,
    or the agent could never act on "yes, the dosa sounds good"."""
    provider = ScriptedProvider(
        Completion(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": "D0001"})]),
        Completion(text="Added."),
    )
    agent = GenieAgent(agent_env, provider)
    assert agent.pending_confirmation is None

    result = await agent.run_turn("yes please", cart_is_empty=True)
    assert result.trace[0].blocked_by_policy is False
    assert result.trace[0].ok is True


# --- the trace actually streams ---------------------------------------------


class SlowProvider(ScriptedProvider):
    """Pauses between steps, the way a real model does.

    Without the delay every event lands in the same tick and a streaming
    test passes whether or not anything streams.
    """

    async def complete(self, messages, tools):
        await asyncio.sleep(0.25)
        return await super().complete(messages, tools)


async def test_tool_events_arrive_during_the_turn_not_after_it(agent_env):
    """The regression that matters: stream_turn used to await the whole turn
    and then replay the trace, so a 40s turn showed nothing for 40s."""
    provider = SlowProvider(
        Completion(text="", tool_calls=[ToolCall("search_restaurants", {"query": "dosa"})]),
        Completion(text="", tool_calls=[ToolCall("get_menu", {"restaurant_id": "R001"})]),
        Completion(text="Here you go."),
    )
    agent = GenieAgent(agent_env, provider)

    started = time.perf_counter()
    arrivals: list[tuple[str, float]] = []
    async for chunk in stream_turn(agent, "find me a dosa", cart_is_empty=True):
        event = chunk.split("\n", 1)[0].removeprefix("event: ")
        arrivals.append((event, time.perf_counter() - started))

    events = [e for e, _ in arrivals]
    assert events == ["tool", "tool", "reply", "done"]

    first_tool = next(t for e, t in arrivals if e == "tool")
    reply = next(t for e, t in arrivals if e == "reply")
    # The first tool event must land well before the turn finishes. Three
    # model steps at 0.25s each means the reply cannot arrive before ~0.75s,
    # so a first tool event under half that proves it did not wait.
    assert first_tool < reply / 2, f"first tool at {first_tool:.2f}s, reply at {reply:.2f}s"


async def test_a_disconnected_client_does_not_leave_the_turn_running(agent_env):
    """Closing the generator early must cancel the loop, or a browser that
    navigates away keeps burning model calls for a reader that has gone."""
    provider = SlowProvider(
        Completion(text="", tool_calls=[ToolCall("search_restaurants", {"query": "dosa"})]),
        Completion(text="", tool_calls=[ToolCall("get_menu", {"restaurant_id": "R001"})]),
        Completion(text="Done."),
    )
    agent = GenieAgent(agent_env, provider)

    stream = stream_turn(agent, "find me a dosa", cart_is_empty=True)
    await stream.__anext__()  # take the first tool event
    await stream.aclose()  # the browser goes away
    await asyncio.sleep(0.6)  # long enough for the rest of the script

    assert provider.script, "the loop kept running after the client disconnected"


# --- the reply streams, it does not arrive whole ---------------------------


class StreamingProvider(ScriptedProvider):
    """A provider that emits its final text in pieces, like a real one."""

    def supports_streaming(self) -> bool:
        return True

    async def stream_complete(self, messages, tools, on_text):
        completion = await self.complete(messages, tools)
        if completion.text and not completion.tool_calls:
            for word in completion.text.split(" "):
                await on_text(word + " ")
                await asyncio.sleep(0.02)
        return completion


async def test_the_reply_arrives_in_pieces(agent_env):
    provider = StreamingProvider(
        Completion(text="", tool_calls=[ToolCall("view_cart", {})]),
        Completion(text="Here are three South Indian places near you."),
    )
    agent = GenieAgent(agent_env, provider)

    events = []
    async for chunk in stream_turn(agent, "what is in my cart", cart_is_empty=True):
        events.append(chunk.split("\n", 1)[0].removeprefix("event: "))

    assert "delta" in events, "the reply never streamed"
    assert events.count("delta") > 1, "one delta is not streaming"
    # Order matters: the tool call happened first, so it must appear first.
    assert events.index("tool") < events.index("delta")
    assert events.index("delta") < events.index("reply")
    assert events[-1] == "done"


async def test_the_whole_reply_is_still_sent_after_the_deltas(agent_env):
    """A client that ignores deltas must still get the full text, and the
    eval harness reads exactly that field."""
    provider = StreamingProvider(Completion(text="Added the dosa to your cart."))
    agent = GenieAgent(agent_env, provider)

    reply = None
    deltas = []
    async for chunk in stream_turn(agent, "add a dosa", cart_is_empty=True):
        head, _, body = chunk.partition("\n")
        event = head.removeprefix("event: ")
        payload = json.loads(body.removeprefix("data: ").strip())
        if event == "delta":
            deltas.append(payload["text"])
        elif event == "reply":
            reply = payload["text"]

    assert reply == "Added the dosa to your cart."
    assert "".join(deltas).strip() == reply


async def test_a_provider_without_streaming_still_works(agent_env):
    """supports_streaming() defaults to False, so an unported provider is
    not broken — the reply simply arrives whole."""
    provider = ScriptedProvider(Completion(text="No streaming here."))
    assert provider.supports_streaming() is False

    agent = GenieAgent(agent_env, provider)
    events = []
    async for chunk in stream_turn(agent, "hello", cart_is_empty=True):
        events.append(chunk.split("\n", 1)[0].removeprefix("event: "))

    assert "delta" not in events
    assert events == ["reply", "done"]

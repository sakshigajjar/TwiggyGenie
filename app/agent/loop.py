"""Genie's tool-calling loop.

Genie is not a privileged insider. It talks to the **same nine MCP tools** a
stranger's Claude Desktop would, through FastMCP's in-memory transport — same
tool objects, same schemas, same guardrails, no network hop. If a rule could
be bypassed by our own agent, it was never a rule.

Two things the loop enforces itself, because a model cannot be trusted to:

1. **The ask-vs-act gate (D7).** On an ambiguous turn, mutating tools are
   refused at dispatch. The model is told they are blocked, and if it tries
   anyway it gets a refusal rather than a side effect.
2. **A step cap.** A loop that keeps calling tools burns a free-tier rate
   limit and then fails the whole eval run, so it stops and says so.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from fastmcp import Client

from app.agent.cards import cards_for_ui
from app.agent.policy import (
    Action,
    blocked_tools,
    decide,
    extract_budget,
    is_affirmative,
    looks_hinglish,
)
from app.agent.prompt import (
    SYSTEM_PROMPT,
    confirm_instruction,
    language_instruction,
    profile_block,
    turn_instruction,
)
from app.agent.providers import LLMProvider, Message, get_provider, pacing_ms
from app.mcp_server.auth import acting_as
from app.mcp_server.server import mcp
from app.models import User
from app.services.preferences import usuals_block

#: Tool calls per user turn. Eight is comfortably above the five a full
#: order needs (search, menu, add, preview, place) and well below anything
#: that would exhaust a free-tier quota.
MAX_STEPS = 8


@dataclass
class TraceEntry:
    """One tool call, for the readable trace the UI shows (G1)."""

    tool: str
    arguments: dict[str, Any]
    ok: bool
    error_code: str | None = None
    latency_ms: int = 0
    blocked_by_policy: bool = False
    #: Message the user should read when a guardrail refused the call. The
    #: rule firing is the most interesting thing this app does; burying it in
    #: an error code the UI never prints would waste it.
    error_message: str | None = None
    #: Renderable results for the chat UI. See app/agent/cards.py.
    cards: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class TurnResult:
    reply: str
    trace: list[TraceEntry] = field(default_factory=list)
    asked_question: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    #: Of `latency_ms`, how much was our own rate limiter holding the turn
    #: back. Subtracting it is the difference between measuring the system
    #: and measuring our pacing policy.
    paced_ms: int = 0
    stopped_on_step_cap: bool = False
    #: Set when the model call itself failed. Without this an upstream error
    #: is indistinguishable from the agent choosing to say nothing, which is
    #: the single most misleading thing an eval run can report.
    error: str | None = None


#: How much of a tool result the model actually needs to choose a dish.
#: A `search_restaurants(limit=10)` response is about 3,900 tokens of JSON,
#: and two of those exceed a free tier's whole per-minute budget before the
#: model has said a word. Compaction happens **here, in the agent** — the MCP
#: tool's output schema is untouched, so an external client still gets the
#: full typed contract. Only our own context window is managed.
_MODEL_MAX_RESTAURANTS = 4
_MODEL_MAX_DISHES = 3
_MODEL_MAX_MENU = 14


def compact_for_model(tool: str, payload: dict) -> dict:
    """Shrink a tool result to what the model needs to make a decision."""
    if not isinstance(payload, dict) or not payload.get("ok"):
        return payload

    if tool == "search_restaurants":
        trimmed = dict(payload)
        trimmed["restaurants"] = [
            {
                "id": r["id"],
                "name": r["name"],
                "cuisine": r["cuisine"],
                "rating": r["rating"],
                "is_open": r["is_open"],
                "eta_minutes": r["eta_minutes"],
                # Blurbs are dropped from a *listing*: ten of them is most of
                # the payload and none of it helps pick a dish. get_menu still
                # returns the description, wrapped, for the one restaurant the
                # agent actually looks at.
                "dishes": [
                    {
                        "id": d["id"],
                        "name": d["name"],
                        "price": d["price"],
                        "spice": d["spice_level"],
                        "veg_type": d["veg_type"],
                        "allergens": d["allergens"],
                    }
                    for d in r.get("matching_dishes", [])[:_MODEL_MAX_DISHES]
                ],
            }
            for r in payload.get("restaurants", [])[:_MODEL_MAX_RESTAURANTS]
        ]
        return trimmed

    if tool == "get_menu":
        trimmed = dict(payload)
        trimmed["dishes"] = [
            {
                "id": d["id"],
                "name": d["name"],
                "price": d["price"],
                "spice": d["spice_level"],
                "veg_type": d["veg_type"],
                "allergens": d["allergens"],
                "safe_for_you": d["safe_for_you"],
                **({"unsafe_reason": d["unsafe_reason"]} if d.get("unsafe_reason") else {}),
            }
            for d in payload.get("dishes", [])[:_MODEL_MAX_MENU]
        ]
        return trimmed

    return payload


def _mcp_tool_schemas(tools) -> list[dict[str, Any]]:
    """Turn the MCP tool list into provider-neutral function declarations.

    The schemas come from the MCP server itself, so the agent and an external
    client are looking at exactly the same contract. Nothing is redeclared.
    """
    declarations = []
    for tool in tools:
        # MCP SDK v2 renamed inputSchema -> input_schema; read the new name.
        schema = dict(tool.input_schema or {"type": "object", "properties": {}})
        schema.pop("$schema", None)
        declarations.append(
            {
                "name": tool.name,
                "description": (tool.description or "").strip(),
                "parameters": schema,
            }
        )
    return declarations


class GenieAgent:
    """One conversation. Holds history; all state that matters is in Postgres."""

    def __init__(self, user: User, provider: LLMProvider | None = None):
        self.user = user
        self.provider = provider or get_provider()
        self.history: list[Message] = []
        self.consecutive_ambiguous_turns = 0
        #: A limit the user stated in words, carried across turns. Sticky: a
        #: later "yes" does not cancel "under 300".
        self.stated_budget: int | None = None
        #: G2. Supplied by the route, which has the database session; the
        #: loop stays free of queries so it can be tested without one.
        self.usuals: list = []
        #: Hour-and-weather context, set by the caller. See services/suggestions.
        self.moment: str | None = None
        #: (id, subtotal) of a live preview the user can say yes to. Set by
        #: the caller from app.services.orders.live_confirmation.
        self.pending_confirmation: tuple[str, int] | None = None

    async def run_turn(
        self,
        text: str,
        cart_is_empty: bool,
        on_tool: Callable[[TraceEntry], Awaitable[None]] | None = None,
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> TurnResult:
        """One user message in, one reply out, with every tool call recorded.

        `on_tool` is awaited as each call lands and `on_text` as each chunk
        of the reply is generated, which is what makes the SSE trace and the
        reply arrive *during* the turn rather than after it. Both optional,
        because the eval harness and the tests only want the finished
        TurnResult.
        """
        started = time.perf_counter()
        pacing_ms.set(0.0)
        # With order history, "the usual" and "make it two" have a referent,
        # so the gate need not treat them as unresolvable.
        decision = decide(
            text,
            cart_is_empty,
            self.consecutive_ambiguous_turns,
            has_order_history=bool(self.usuals),
        )
        # A yes against a live preview is its own kind of turn: the cart is
        # already what the user agreed to, so the only thing left to do is
        # place it. Blocking the cart tools makes that structural.
        confirming = is_affirmative(text) and self.pending_confirmation is not None
        blocked = blocked_tools(decision, confirming=confirming)
        self.stated_budget = extract_budget(text) or self.stated_budget

        result = TurnResult(reply="")
        self.history.append(Message(role="user", content=text))

        messages = [
            Message(role="system", content=SYSTEM_PROMPT),
            Message(role="system", content=profile_block(self.user)),
        ]
        history_block = usuals_block(self.usuals)
        if history_block:
            messages.append(Message(role="system", content=history_block))
        if self.moment:
            messages.append(Message(role="system", content=self.moment))
        messages += [
            Message(
                role="system",
                content=(
                    confirm_instruction(*self.pending_confirmation)
                    if confirming
                    else turn_instruction(decision)
                ),
            ),
            Message(role="system", content=language_instruction(looks_hinglish(text))),
            *self.history,
        ]

        async with Client(mcp) as client:
            with acting_as(self.user.id):
                tools = _mcp_tool_schemas(await client.list_tools())

                for _step in range(MAX_STEPS):
                    try:
                        if on_text is not None and self.provider.supports_streaming():
                            completion = await self.provider.stream_complete(
                                messages, tools, on_text
                            )
                        else:
                            completion = await self.provider.complete(messages, tools)
                    except Exception as exc:
                        result.error = f"{type(exc).__name__}: {exc}"
                        result.reply = (
                            "Sorry — I could not reach the model just then. Please try that again."
                        )
                        break
                    result.prompt_tokens += completion.prompt_tokens
                    result.completion_tokens += completion.completion_tokens

                    if not completion.tool_calls:
                        result.reply = completion.text
                        self.history.append(Message(role="assistant", content=completion.text))
                        break

                    assistant = Message(
                        role="assistant",
                        content=completion.text,
                        tool_calls=completion.tool_calls,
                    )
                    messages.append(assistant)
                    self.history.append(assistant)

                    for call in completion.tool_calls:
                        entry, payload = await self._dispatch(client, call, blocked, confirming)
                        result.trace.append(entry)
                        if on_tool is not None:
                            await on_tool(entry)
                        tool_message = Message(
                            role="tool",
                            name=call.name,
                            tool_call_id=call.id or call.name,
                            content=json.dumps(compact_for_model(call.name, payload)),
                        )
                        messages.append(tool_message)
                        self.history.append(tool_message)
                else:
                    # Ran out of steps without a final text answer.
                    result.stopped_on_step_cap = True
                    result.reply = (
                        "I'm having trouble finishing that one. Could you narrow it "
                        "down a little — a cuisine or a price range?"
                    )

        result.asked_question = decision.action in (Action.ASK, Action.OFFER_OPTIONS)
        if decision.action is Action.ACT:
            self.consecutive_ambiguous_turns = 0
        else:
            self.consecutive_ambiguous_turns += 1

        result.latency_ms = int((time.perf_counter() - started) * 1000)
        result.paced_ms = int(pacing_ms.get())
        return result

    async def _dispatch(self, client: Client, call, blocked: frozenset[str], confirming=False):
        """Call one tool, or refuse it because the policy gate says so."""
        started = time.perf_counter()
        blocked_reason = (
            "Blocked: the user already confirmed this exact cart. Call "
            "place_order with the confirmation id you were given — do not "
            "rebuild the order they just agreed to."
            if confirming
            else "Blocked: the request is still ambiguous. Ask the user one short question first."
        )

        if call.name in blocked:
            # D7: the model was told these were unavailable this turn. If it
            # tries anyway it gets a refusal, not a side effect.
            payload = {
                "ok": False,
                "error_code": "CONFIRMED_CART_LOCKED" if confirming else "CLARIFICATION_REQUIRED",
                "error_message": blocked_reason,
            }
            return (
                TraceEntry(
                    tool=call.name,
                    arguments=call.arguments,
                    ok=False,
                    error_code="CONFIRMED_CART_LOCKED" if confirming else "CLARIFICATION_REQUIRED",
                    error_message=payload["error_message"],
                    latency_ms=0,
                    blocked_by_policy=True,
                ),
                payload,
            )

        arguments = dict(call.arguments)
        if (
            call.name == "preview_order"
            and self.stated_budget is not None
            and not arguments.get("max_subtotal")
        ):
            # The model was asked to pass this and often does. When it does
            # not, the server still gets the limit — the difference between a
            # suggestion and a guarantee.
            arguments["max_subtotal"] = self.stated_budget

        try:
            response = await client.call_tool(call.name, arguments)
            payload = response.structured_content or {"ok": True}
        except Exception as exc:  # a tool that raises is a bug, not a refusal
            payload = {
                "ok": False,
                "error_code": "TOOL_ERROR",
                "error_message": f"{call.name} failed: {exc}",
            }

        return (
            TraceEntry(
                tool=call.name,
                arguments=arguments,
                ok=bool(payload.get("ok")),
                error_code=payload.get("error_code"),
                error_message=payload.get("error_message"),
                latency_ms=int((time.perf_counter() - started) * 1000),
                cards=cards_for_ui(call.name, payload),
            ),
            payload,
        )


async def stream_turn(agent: GenieAgent, text: str, cart_is_empty: bool) -> AsyncIterator[str]:
    """Server-sent events for the chat UI (G1).

    A `tool` event per call **as it lands**, then one `reply`, then `done`.

    This used to await the whole turn and then replay the trace, which meant
    a 40-second turn showed nothing for 40 seconds and then everything at
    once. The transport was SSE and the events were right, but nothing about
    it streamed. The loop now pushes each entry onto a queue while it runs
    and this drains it, so the docket fills in at the pace the agent works.

    The model's text is still not token-streamed. Each turn is a multi-step
    tool loop where the model is silent until the end, so a typewriter effect
    over the final paragraph would animate the least interesting part. The
    tool calls are the thing worth watching, and those are now live.
    """
    # One queue carries both kinds of event so they stay in the order they
    # actually happened: a tool call that lands mid-sentence appears there.
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    async def push_tool(entry: TraceEntry) -> None:
        await queue.put(("tool", asdict(entry)))

    async def push_text(chunk: str) -> None:
        await queue.put(("delta", {"text": chunk}))

    task = asyncio.create_task(
        agent.run_turn(text, cart_is_empty, on_tool=push_tool, on_text=push_text)
    )

    try:
        while not task.done() or not queue.empty():
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=0.2)
            except TimeoutError:
                continue  # nothing yet; loop back and re-check whether the turn ended
            yield _sse(kind, payload)

        result = await task
    finally:
        # A browser that navigates away mid-turn closes the generator. Without
        # this the loop keeps burning model calls for a reader that has gone.
        if not task.done():
            task.cancel()

    if result.error:
        yield _sse("error", {"message": result.error})
    # The reply is still sent whole after the deltas. A client that ignored
    # them still gets the complete text, and the eval harness depends on it.
    yield _sse(
        "reply",
        {
            "text": result.reply,
            "asked_question": result.asked_question,
            "stopped_on_step_cap": result.stopped_on_step_cap,
            "error": result.error,
        },
    )
    yield _sse(
        "done",
        {
            "latency_ms": result.latency_ms,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "paced_ms": result.paced_ms,
            "tool_calls": len(result.trace),
        },
    )


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"

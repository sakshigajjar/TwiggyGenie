"""Genie's chat endpoint.

Streams over SSE so the UI can show each tool call as it lands (G1). The
conversation itself is passed in by the client rather than held in memory:
two requests from one browser can reach different serverless instances, so
anything kept in a process dictionary would vanish between turns.

Authentication is the same bearer token the MCP server takes, so a single
token works for both surfaces — which is also what makes "Genie uses the same
tools" true rather than aspirational.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent.loop import GenieAgent, stream_turn
from app.agent.providers import Message
from app.api.deps import SessionDep
from app.services.auth import user_for_token
from app.services.cart import load_cart
from app.services.orders import live_confirmation
from app.services.preferences import usual_orders
from app.services.suggestions import for_user

router = APIRouter(prefix="/api/genie", tags=["genie"])


class SuggestionsResponse(BaseModel):
    headline: str = Field(description="One line for the top of the page")
    chips: list[str] = Field(description="Prompts to offer, weather-led when there is weather")


@router.get("/suggestions", response_model=SuggestionsResponse, summary="What to offer right now")
async def suggestions(
    session: SessionDep, authorization: str | None = Header(default=None)
) -> SuggestionsResponse:
    """Hour-of-day and live weather, turned into things worth tapping.

    Authenticated because the city comes from the user's profile, not from a
    query parameter — the same reason no tool takes a delivery address.
    """
    user = await user_for_token(session, _bearer(authorization))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required. Get one from POST /api/eval/token.",
        )
    line, offers, _ = await for_user(user)
    return SuggestionsResponse(headline=line, chips=offers)


class ChatTurn(BaseModel):
    role: str = Field(description="user or assistant")
    content: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, description="What the user just said")
    history: list[ChatTurn] = Field(
        default_factory=list,
        description="Earlier turns. The server holds no session state.",
    )
    ambiguous_turns: int = Field(
        default=0,
        ge=0,
        description=(
            "How many consecutive turns have failed to resolve. Drives the "
            "ask-vs-act escalation; the client echoes back what the last "
            "response reported."
        ),
    )


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    return value.strip() if scheme.lower() == "bearer" else None


@router.post("/chat", summary="Chat with Genie; streams tool calls then a reply")
async def chat(
    body: ChatRequest,
    session: SessionDep,
    authorization: str | None = Header(default=None),
) -> StreamingResponse:
    """One turn of conversation, streamed as Server-Sent Events.

    Events, in order: `tool` (one per call), `reply`, `done`.
    """
    user = await user_for_token(session, _bearer(authorization))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required. Get one from POST /api/eval/token.",
        )

    _, items = await load_cart(session, user)

    agent = GenieAgent(user)
    agent.usuals = await usual_orders(session, user)
    # The weather call is bounded and falls back to None, so the worst case
    # here is two seconds and a context block with only the hour in it.
    _, _, agent.moment = await for_user(user)
    # What a "yes" this turn would refer to. The loop blocks the cart tools
    # when both are present, so a confirmation can only ever be placed, never
    # rebuilt underneath the user.
    pending = await live_confirmation(session, user)
    if pending is not None:
        agent.pending_confirmation = (str(pending.id), pending.subtotal)
    agent.history = [Message(role=t.role, content=t.content) for t in body.history]
    agent.consecutive_ambiguous_turns = body.ambiguous_turns

    return StreamingResponse(
        stream_turn(agent, body.message, cart_is_empty=not items),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Without this a proxy can buffer the whole response and the
            # trace arrives all at once, which defeats the point.
            "X-Accel-Buffering": "no",
        },
    )

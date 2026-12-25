"""Bearer-token auth for the MCP transport.

FastMCP's `TokenVerifier` is the whole integration: it takes the raw bearer
value off the request, and whatever it returns becomes the authenticated
identity for that call. No OAuth discovery endpoints, no metadata — our tokens
are opaque strings minted by `POST /api/eval/token`, and the contract says
they work as the MCP bearer directly.

Identity comes from the token and **never** from a tool argument. That is the
single most important line in this file: the moment `user_id` becomes a
parameter, a prompt injection can set it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_sessionmaker
from app.models import User
from app.services.auth import user_for_token


class TwiggyTokenVerifier(TokenVerifier):
    """Resolve a bearer token to a Twiggy user, or reject the call.

    Opens its own short-lived session: this runs before any tool, outside the
    request's own transaction, and must not hold a connection open for the
    life of the call.
    """

    async def verify_token(self, token: str) -> AccessToken | None:
        async with get_sessionmaker()() as session:
            user = await user_for_token(session, token)
            if user is None:
                return None
            return AccessToken(
                token=token,
                client_id=str(user.id),
                subject=str(user.id),
                scopes=[],
                claims={"user_id": str(user.id)},
            )


#: Set only by Genie's own chat route, after it has authenticated the user
#: itself. Genie talks to these tools over FastMCP's in-memory transport —
#: the same tool objects, the same schemas, the same guardrails — but with no
#: HTTP request there is no Authorization header to read.
#:
#: This does not weaken anything. Identity still comes from the server, never
#: from a tool argument, which is the property that matters: a prompt
#: injection has no parameter to set. A context variable is also per-task, so
#: two concurrent chats cannot see each other's user.
_acting_user_id: ContextVar[str | None] = ContextVar("twiggy_acting_user_id", default=None)


@contextmanager
def acting_as(user_id) -> Iterator[None]:
    """Run tool calls as this user. Only Genie's authenticated route may call it."""
    token = _acting_user_id.set(str(user_id))
    try:
        yield
    finally:
        _acting_user_id.reset(token)


async def current_user(session: AsyncSession) -> User | None:
    """The caller, loaded fresh in the tool's own session.

    Two ways in, both server-controlled:
      1. the bearer token on the HTTP request (every external MCP client)
      2. `acting_as`, set by Genie's own route after it authenticated the user

    The verifier runs in a session that is already closed by now, so the
    `User` it saw cannot be reused — only its id travels. Re-loading here also
    means a profile edited between calls is picked up.
    """
    user_id = _acting_user_id.get()

    if user_id is None:
        access_token = get_access_token()
        if access_token is None:
            return None
        user_id = (access_token.claims or {}).get("user_id") or access_token.subject

    if not user_id:
        return None
    return await session.get(User, _as_uuid(user_id))


def _as_uuid(value: str):
    import uuid

    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None

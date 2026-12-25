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


async def current_user(session: AsyncSession) -> User | None:
    """The caller, loaded fresh in the tool's own session.

    The verifier runs in a different session that is already closed by now, so
    the `User` it saw cannot be reused — only its id travels, on the access
    token. Re-loading also means a profile edited between calls is seen.
    """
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

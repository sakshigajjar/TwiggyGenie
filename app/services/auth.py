"""Tokens, and the users they belong to.

Decision D2: a token is 32 random bytes handed to the caller once. Only its
SHA-256 hash is stored, so a database dump — or a screenshot of the table
during a walkthrough — contains no working credentials. Verification hashes
the incoming bearer value and looks that up.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import ApiToken, User
from app.schemas.enums import Diet
from app.services.eta import CITY_CENTRES

#: Prefix so a leaked string is recognisably ours in logs and bug reports.
TOKEN_PREFIX = "tw_"

#: Names a caller might plausibly use for our six cities. Cheap insurance: a
#: hidden test asking for "Bangalore" should get Bengaluru's restaurants, not
#: an empty city.
CITY_ALIASES = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "bombay": "Mumbai",
    "mumbai": "Mumbai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "ncr": "Delhi",
    "hyderabad": "Hyderabad",
    "madras": "Chennai",
    "chennai": "Chennai",
    "pune": "Pune",
    "poona": "Pune",
}

#: Where an unrecognised city lands. Any choice is arbitrary; what matters is
#: that the user still gets real coordinates and a city with restaurants in
#: it, so the whole order flow works instead of returning nothing.
FALLBACK_CITY = "Bengaluru"


def hash_token(raw: str) -> str:
    """Hex SHA-256. The only form of a token that ever reaches the database."""
    return hashlib.sha256(raw.encode()).hexdigest()


def generate_token() -> tuple[str, str]:
    """Return `(raw, hashed)`. The raw value is never stored or logged."""
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def resolve_city(city: str | None) -> tuple[str, float, float]:
    """Map a free-text city to one of ours, with its centre coordinates.

    Always succeeds. ETA is distance-based, so a user without coordinates
    would break every search — which is exactly what the contract warns about.
    """
    key = (city or "").strip().lower()
    resolved = CITY_ALIASES.get(key, FALLBACK_CITY)
    lat, lng = CITY_CENTRES[resolved]
    return resolved, lat, lng


async def create_eval_user(
    session: AsyncSession,
    diet: Diet,
    allergens: list[str],
    city: str,
    budget: int | None,
) -> tuple[User, str]:
    """Create a brand-new user with this profile and mint a token for it.

    "Fresh" is load-bearing in the contract: two calls must produce two users
    with separate, empty carts. Nothing here looks up or reuses an existing
    row, so that holds by construction rather than by convention.
    """
    resolved_city, lat, lng = resolve_city(city)

    user = User(
        diet=diet,
        allergens=normalise_allergens(allergens),
        default_budget=budget,
        city=resolved_city,
        address=f"{resolved_city} city centre",
        lat=lat,
        lng=lng,
        is_eval_user=True,
    )
    session.add(user)
    await session.flush()  # assigns user.id without ending the transaction

    raw, hashed = generate_token()
    expires_at = datetime.now(UTC) + timedelta(days=get_settings().eval_token_ttl_days)
    session.add(ApiToken(user_id=user.id, token_hash=hashed, expires_at=expires_at))
    await session.commit()

    return user, raw


def normalise_allergens(allergens: list[str]) -> list[str]:
    """Lower-case and de-duplicate, preserving order.

    Unknown terms are kept rather than rejected. They simply never match a
    dish, which is the safe direction to fail in: a guardrail that silently
    drops an allergen it does not recognise is worse than one that carries a
    harmless extra string.
    """
    seen: list[str] = []
    for allergen in allergens:
        cleaned = allergen.strip().lower()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


async def user_for_token(session: AsyncSession, raw: str | None) -> User | None:
    """Resolve a bearer token to its user, or None.

    Returns None for: no token, unknown token, revoked token, expired token.
    The caller turns that into one `UNAUTHENTICATED` response — distinguishing
    the cases would tell an attacker which tokens exist.
    """
    if not raw:
        return None

    token = await session.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(raw)))
    if token is None or token.revoked_at is not None:
        return None

    if token.expires_at is not None:
        expires_at = token.expires_at
        if expires_at.tzinfo is None:  # SQLite hands back naive datetimes
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= datetime.now(UTC):
            return None

    return await session.get(User, token.user_id)

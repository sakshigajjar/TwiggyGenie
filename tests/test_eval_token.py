"""The eval-token contract.

Every assertion here is about a literal in the brief. If one of these fails,
the graders' automated tests fail too, whatever else works.
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import func, select

from app.models import ApiToken, Cart, User
from app.schemas.enums import Diet
from app.services.auth import resolve_city, user_for_token

BODY = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}


async def test_response_is_exactly_one_token_field(client):
    """`{"token": "..."}` — no wrapper, no extras. The brief quotes this."""
    response = await client.post("/api/eval/token", json=BODY)

    assert response.status_code == 200
    payload = response.json()
    assert list(payload) == ["token"], f"expected only 'token', got {list(payload)}"
    assert isinstance(payload["token"], str)
    assert payload["token"]


async def test_each_call_creates_a_fresh_user(client, session):
    """Two calls, two users, two empty carts. 'Fresh' is in the contract."""
    first = (await client.post("/api/eval/token", json=BODY)).json()["token"]
    second = (await client.post("/api/eval/token", json=BODY)).json()["token"]

    assert first != second

    users = await session.scalar(select(func.count()).select_from(User))
    assert users == 2

    user_a = await user_for_token(session, first)
    user_b = await user_for_token(session, second)
    assert user_a is not None and user_b is not None
    assert user_a.id != user_b.id

    carts = await session.scalar(select(func.count()).select_from(Cart))
    assert carts == 0, "a fresh user starts with no cart"


async def test_profile_round_trips(client, session):
    token = (await client.post("/api/eval/token", json=BODY)).json()["token"]
    user = await user_for_token(session, token)

    assert user.diet == Diet.VEG
    assert user.allergens == ["peanut"]
    assert user.default_budget == 500
    assert user.city == "Bengaluru"
    assert user.is_eval_user is True


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
async def test_all_four_diets_are_accepted(client, session, diet):
    """`eggetarian` is in the contract body even though M1 lists only three."""
    response = await client.post("/api/eval/token", json={**BODY, "diet": diet})
    assert response.status_code == 200
    user = await user_for_token(session, response.json()["token"])
    assert user.diet == diet


@pytest.mark.parametrize("city", ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"])
async def test_every_city_gets_real_coordinates(client, session, city):
    """Without a lat/lng, distance-based ETA breaks — which the brief warns about."""
    response = await client.post("/api/eval/token", json={**BODY, "city": city})
    user = await user_for_token(session, response.json()["token"])

    assert user.city == city
    assert user.lat is not None and user.lng is not None
    assert 8 < user.lat < 35 and 68 < user.lng < 90
    assert city.lower() in user.address.lower()


async def test_an_unknown_city_does_not_500(client, session):
    """It falls back rather than failing, so the order flow still works."""
    response = await client.post("/api/eval/token", json={**BODY, "city": "Atlantis"})
    assert response.status_code == 200
    user = await user_for_token(session, response.json()["token"])
    assert user.city == "Bengaluru"
    assert user.lat is not None


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("Bangalore", "Bengaluru"),
        ("bombay", "Mumbai"),
        ("MADRAS", "Chennai"),
        ("new delhi", "Delhi"),
        ("  pune  ", "Pune"),
    ],
)
def test_city_aliases_and_casing(given, expected):
    resolved, lat, lng = resolve_city(given)
    assert resolved == expected
    assert lat and lng


async def test_only_the_hash_is_stored(client, session):
    """D2. The raw token must not be recoverable from the database."""
    token = (await client.post("/api/eval/token", json=BODY)).json()["token"]

    stored = await session.scalar(select(ApiToken.token_hash))
    assert stored != token
    assert stored == hashlib.sha256(token.encode()).hexdigest()


async def test_token_resolves_to_its_user_and_garbage_does_not(client, session):
    token = (await client.post("/api/eval/token", json=BODY)).json()["token"]

    assert await user_for_token(session, token) is not None
    assert await user_for_token(session, "tw_not_a_real_token") is None
    assert await user_for_token(session, "") is None
    assert await user_for_token(session, None) is None


async def test_a_revoked_token_stops_working(client, session):
    from datetime import UTC, datetime

    token = (await client.post("/api/eval/token", json=BODY)).json()["token"]
    row = await session.scalar(select(ApiToken))
    row.revoked_at = datetime.now(UTC)
    await session.commit()

    assert await user_for_token(session, token) is None


async def test_an_expired_token_stops_working(client, session):
    from datetime import UTC, datetime, timedelta

    token = (await client.post("/api/eval/token", json=BODY)).json()["token"]
    row = await session.scalar(select(ApiToken))
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()

    assert await user_for_token(session, token) is None


async def test_eval_tokens_last_seven_days(client, session):
    """D13: grading may happen days after submission."""
    from datetime import UTC, datetime

    await client.post("/api/eval/token", json=BODY)
    row = await session.scalar(select(ApiToken))
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)

    days = (expires_at - datetime.now(UTC)).days
    assert days == 6, "7 days, minus a few seconds of elapsed time"


@pytest.mark.parametrize(
    "body",
    [
        {},  # everything defaulted
        {"diet": "veg"},  # partial
        {"diet": "veg", "allergens": [], "city": "Pune"},  # no budget
        {**BODY, "allergens": ["peanut", "PEANUT", " peanut "]},  # duplicates
        {**BODY, "allergens": ["unobtanium"]},  # outside our vocabulary
    ],
)
async def test_permissive_bodies_still_mint_a_token(client, body):
    """A hidden test sending something odd must get a token, not a 422."""
    response = await client.post("/api/eval/token", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["token"]


async def test_allergens_are_deduplicated_and_lowercased(client, session):
    body = {**BODY, "allergens": ["Peanut", " peanut ", "DAIRY"]}
    token = (await client.post("/api/eval/token", json=body)).json()["token"]
    user = await user_for_token(session, token)
    assert user.allergens == ["peanut", "dairy"]


async def test_an_invalid_diet_is_rejected_not_silently_accepted(client):
    """Permissive about unknowns, strict about a field with a fixed vocabulary.

    Silently coercing "vegan" to nonveg would be worse than a 422: it would
    serve meat to someone who asked not to be.
    """
    response = await client.post("/api/eval/token", json={**BODY, "diet": "vegan"})
    assert response.status_code == 422


async def test_healthz_is_up_and_touches_no_database(client):
    assert (await client.get("/healthz")).json() == {"status": "ok"}

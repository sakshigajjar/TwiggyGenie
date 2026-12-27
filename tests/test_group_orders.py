"""Bonus — group orders over a shared link.

A shared cart is a small feature with a large security question attached:
whose rules apply to a dish a friend adds? The answer here is the host's,
always, and these tests are mostly about proving that rather than proving
that adding works.
"""

from __future__ import annotations

import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Dish, Restaurant
from app.schemas.enums import VegType


@pytest_asyncio.fixture
async def menu(session: AsyncSession) -> None:
    """One open restaurant with a safe dish, a nutty dish and a chicken dish."""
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
                jain_friendly=True,
                spice_level=4,
                allergens=[],
                price=200,
                prep_minutes=10,
                rating=4.1,
            ),
            Dish(
                id="D0002",
                restaurant_id="R001",
                name="Peanut Chutney Bowl",
                veg_type=VegType.VEG,
                jain_friendly=True,
                spice_level=2,
                allergens=["peanut"],
                price=120,
                prep_minutes=8,
                rating=4.2,
            ),
            Dish(
                id="D0003",
                restaurant_id="R001",
                name="Chicken Ghee Roast",
                veg_type=VegType.NONVEG,
                jain_friendly=False,
                spice_level=5,
                allergens=[],
                price=300,
                prep_minutes=18,
                rating=4.6,
            ),
        ]
    )
    await session.commit()


async def _token(client: AsyncClient, diet: str = "veg", allergens: list[str] | None = None) -> str:
    response = await client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": "Bengaluru",
            "budget": 500,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _share(client: AsyncClient, token: str) -> str:
    response = await client.post("/api/group/share", headers=_auth(token))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["share_path"] == f"/?group={body['code']}"
    return body["code"]


async def test_a_guest_can_add_without_a_token(client, menu):
    """Holding the link is the credential — that is the whole feature."""
    host = await _token(client)
    code = await _share(client, host)

    response = await client.post(f"/api/group/{code}/items", json={"dish_id": "D0001"})
    assert response.status_code == 200, response.text
    assert response.json()["cart"]["items"][0]["dish_id"] == "D0001"


async def test_a_guest_cannot_add_the_hosts_allergen(client, menu):
    """The link does not become a way around the host's allergy."""
    host = await _token(client, allergens=["peanut"])
    code = await _share(client, host)

    response = await client.post(f"/api/group/{code}/items", json={"dish_id": "D0002"})
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == "ALLERGEN_CONFLICT"


async def test_a_guest_cannot_add_outside_the_hosts_diet(client, menu):
    """A friend ordering chicken onto a veg host's cart is still a refusal."""
    host = await _token(client, diet="veg")
    code = await _share(client, host)

    response = await client.post(f"/api/group/{code}/items", json={"dish_id": "D0003"})
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == "DIET_CONFLICT"


async def test_a_guest_gets_no_ordering_verbs(client, menu):
    """The group router exposes view and add. Preview, place and cancel are
    the host's alone, and they live behind the bearer token."""
    host = await _token(client)
    code = await _share(client, host)

    for path in (f"/api/group/{code}/preview", f"/api/group/{code}/orders"):
        assert (await client.post(path, json={})).status_code == 404

    # ...and the real ordering routes still demand a token.
    assert (await client.post("/api/orders/preview", json={})).status_code == 401


async def test_only_the_host_can_close_the_link(client, menu):
    host = await _token(client)
    stranger = await _token(client)
    code = await _share(client, host)

    assert (await client.post(f"/api/group/{code}/close")).status_code == 401
    assert (
        await client.post(f"/api/group/{code}/close", headers=_auth(stranger))
    ).status_code == 403
    assert (await client.post(f"/api/group/{code}/close", headers=_auth(host))).status_code == 200


async def test_a_closed_link_stops_accepting_items(client, menu):
    host = await _token(client)
    code = await _share(client, host)
    await client.post(f"/api/group/{code}/close", headers=_auth(host))

    response = await client.post(f"/api/group/{code}/items", json={"dish_id": "D0001"})
    assert response.status_code == 409
    assert "already been placed" in response.json()["detail"]


async def test_placing_the_order_closes_the_link(client, menu):
    """A link pasted into a group chat outlives the meal. Once the host has
    ordered, a friend tapping it tomorrow must not land in the next cart."""
    host = await _token(client)
    code = await _share(client, host)
    await client.post(f"/api/group/{code}/items", json={"dish_id": "D0001"})

    preview = await client.post("/api/orders/preview", json={}, headers=_auth(host))
    assert preview.status_code == 200, preview.text
    placed = await client.post(
        "/api/orders",
        json={"confirmation_id": preview.json()["confirmation_id"]},
        headers=_auth(host),
    )
    assert placed.status_code == 201, placed.text

    response = await client.post(f"/api/group/{code}/items", json={"dish_id": "D0001"})
    assert response.status_code == 409


async def test_an_unknown_code_is_a_404_not_a_crash(client, menu):
    assert (await client.get("/api/group/nope")).status_code == 404
    add = await client.post("/api/group/nope/items", json={"dish_id": "D0001"})
    assert add.status_code == 404


async def test_re_sharing_returns_the_same_code(client, menu):
    """Tapping Share twice must not orphan the first link friends already have."""
    host = await _token(client)
    assert await _share(client, host) == await _share(client, host)


async def test_the_guest_menu_only_shows_dishes_the_host_can_eat(client, menu):
    """A guest has no profile. Hiding unsafe dishes keeps the common path
    refusal-free; the refusal in add_to_cart is still the actual guarantee."""
    host = await _token(client, diet="veg", allergens=["peanut"])
    code = await _share(client, host)

    # No restaurant yet — nothing to show, and saying so beats an empty list.
    assert (await client.get(f"/api/group/{code}/menu")).status_code == 409

    await client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=_auth(host))

    response = await client.get(f"/api/group/{code}/menu")
    assert response.status_code == 200, response.text
    ids = {d["id"] for d in response.json()["dishes"]}
    assert ids == {"D0001"}  # D0002 has peanut, D0003 is non-veg


# --- a link that never expires is a credential that never expires ----------


async def _age_share(session, code: str, hours: float) -> None:
    """Backdate a share, so expiry can be tested without waiting a day."""
    from datetime import UTC, datetime, timedelta

    from app.models import CartShare

    share = await session.get(CartShare, code)
    share.created_at = datetime.now(UTC) - timedelta(hours=hours)
    await session.commit()


async def test_a_fresh_link_is_inside_the_window(client, session, menu):
    host = await _token(client)
    code = await _share(client, host)
    await _age_share(session, code, 23)
    assert (await client.get(f"/api/group/{code}")).status_code == 200


async def test_an_old_link_stops_working(client, session, menu):
    """The code *is* the credential — holding it is the permission — so it
    must not outlive the meal it was shared for."""
    host = await _token(client)
    code = await _share(client, host)
    await _age_share(session, code, 25)

    response = await client.get(f"/api/group/{code}")
    assert response.status_code == 410
    assert "expired" in response.json()["detail"]


async def test_an_expired_link_cannot_be_added_to(client, session, menu):
    host = await _token(client)
    code = await _share(client, host)
    await _age_share(session, code, 25)

    add = await client.post(f"/api/group/{code}/items", json={"dish_id": "D0001"})
    assert add.status_code == 410


async def test_expired_is_distinguished_from_already_placed(client, session, menu):
    """Different advice: one means ask for a new link, the other means the
    food is already on its way. Collapsing them into one message would make
    the product lie about what happened."""
    host = await _token(client)
    code = await _share(client, host)
    await client.post(f"/api/group/{code}/close", headers=_auth(host))
    closed = await client.get(f"/api/group/{code}")
    assert closed.status_code == 409 and "already been placed" in closed.json()["detail"]


async def test_re_sharing_after_expiry_mints_a_new_code(client, session, menu):
    """Otherwise Share would hand back a code that no longer opens."""
    host = await _token(client)
    first = await _share(client, host)
    await _age_share(session, first, 25)

    second = await _share(client, host)
    assert second != first
    assert (await client.get(f"/api/group/{second}")).status_code == 200
    assert (await client.get(f"/api/group/{first}")).status_code == 410

"""Group orders over a shared link.

One person starts a cart, shares a code, and friends add to it from their
own phones. The host places the order.

The security question a shared link raises is "who is this cart's rules
for?", and the answer is the **host, always**. Every guest addition is
checked against the host's diet and allergens, because the food arrives at
the host's address on the host's account. A link that let a friend add
peanuts to a peanut-allergic host's cart would be a neat feature and a
genuine hazard.

Guests therefore get exactly two verbs — look at the cart, add to it. No
preview, no place, no cancel.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.auth import require_user
from app.api.deps import SessionDep
from app.config import get_settings
from app.mcp_server.views import cart_view, dish_view, restaurant_view
from app.models import Cart, CartShare, Restaurant, User
from app.schemas.rest import AddItemRequest, CartResponse, MenuResponse
from app.services import cart as cart_service
from app.services import catalog as catalog_service
from app.services.eta import eta_minutes

router = APIRouter(prefix="/api/group", tags=["group"])


class ShareResponse(BaseModel):
    code: str = Field(description="Put this in a link: /?group=<code>")
    share_path: str = Field(description="Relative URL to send to friends")
    cart_id: str
    host: str = Field(description="Whose diet and allergens govern the cart")


def _share_cutoff() -> datetime:
    """The moment before which a share is too old to use."""
    return datetime.now(UTC) - timedelta(hours=get_settings().cart_share_ttl_hours)


def _expired(share: CartShare) -> bool:
    created = share.created_at
    if created.tzinfo is None:  # SQLite hands back naive datetimes
        created = created.replace(tzinfo=UTC)
    return created < _share_cutoff()


async def _open_share(session, code: str) -> tuple[CartShare, Cart, User]:
    """Resolve a code to a live share, or refuse with a readable reason.

    Three ways to be unusable, and they are told apart on purpose: a link
    that never existed, one whose order was already placed, and one that has
    simply aged out. "Ask for a fresh one" is only the right advice for the
    last two.
    """
    share = await session.get(CartShare, code)
    if share is None:
        raise HTTPException(status_code=404, detail="That group link isn't valid.")
    if share.closed_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That group order has already been placed.",
        )
    if _expired(share):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=(
                f"That group link expired after "
                f"{get_settings().cart_share_ttl_hours} hours. Ask the host for a new one."
            ),
        )

    cart = await session.get(Cart, share.cart_id)
    if cart is None:
        raise HTTPException(status_code=404, detail="That group's cart no longer exists.")

    host = await session.get(User, cart.user_id)
    return share, cart, host


@router.post("/share", response_model=ShareResponse, summary="Start a group order")
async def create_share(
    session: SessionDep, authorization: str | None = Header(default=None)
) -> ShareResponse:
    """Mint a link for the caller's cart. Re-opening returns the same code."""
    host = await require_user(session, authorization)
    cart = await cart_service.get_or_create_cart(session, host)

    # An expired share is not reusable, so it must not be found here either —
    # otherwise re-sharing would hand back a code that no longer opens.
    existing = await session.scalar(
        select(CartShare)
        .where(
            CartShare.cart_id == cart.id,
            CartShare.closed_at.is_(None),
            CartShare.created_at > _share_cutoff(),
        )
        .order_by(CartShare.created_at.desc())
    )
    if existing is None:
        existing = CartShare(code=secrets.token_urlsafe(16)[:22], cart_id=cart.id)
        session.add(existing)
        await session.commit()

    return ShareResponse(
        code=existing.code,
        share_path=f"/?group={existing.code}",
        cart_id=str(cart.id),
        host=host.email or f"{host.diet} diner in {host.city}",
    )


@router.get("/{code}", response_model=CartResponse, summary="See a group cart")
async def view_group_cart(code: str, session: SessionDep) -> CartResponse:
    """Open to anyone holding the link — this is the point of sharing it."""
    _, cart, host = await _open_share(session, code)
    _, items = await cart_service.load_cart(session, host)
    totals = await cart_service.totals_for(session, host, cart, items)
    name = None
    if cart.restaurant_id:
        restaurant = await session.get(Restaurant, cart.restaurant_id)
        name = restaurant.name if restaurant else None
    return CartResponse(cart=cart_view(cart, items, totals, name), warning=None)


@router.get("/{code}/menu", response_model=MenuResponse, summary="What a guest may order")
async def group_menu(code: str, session: SessionDep) -> MenuResponse:
    """The menu the host's cart is locked to, filtered to what the host can eat.

    `safe_only=True` is not cosmetic. A guest has no profile of their own, so
    showing them dishes that would be refused on submit would be a worse
    experience *and* would leak the fact that the host avoids peanuts. Showing
    only safe dishes means the common path never hits a refusal — and the
    refusal in `add_to_cart` is still there for anyone who posts a dish id by
    hand.
    """
    _, cart, host = await _open_share(session, code)
    if cart.restaurant_id is None:
        raise HTTPException(
            status_code=409,
            detail="The host hasn't picked a restaurant yet. Ask them to add something first.",
        )

    restaurant = await session.get(Restaurant, cart.restaurant_id)
    _, scored = await catalog_service.get_menu(session, host, restaurant.id, safe_only=True)
    distance = catalog_service.restaurant_distance_km(host, restaurant)
    soonest = min((s.dish.prep_minutes for s in scored), default=0)
    return MenuResponse(
        restaurant=restaurant_view(restaurant, round(distance, 2), eta_minutes(soonest, distance)),
        dishes=[dish_view(s) for s in scored],
    )


@router.post("/{code}/items", response_model=CartResponse, summary="Add to a group cart")
async def add_to_group_cart(code: str, body: AddItemRequest, session: SessionDep) -> CartResponse:
    """Add a dish as a guest.

    No authentication: holding the link is the credential, which is what
    makes it shareable. The guardrails are not relaxed for it — the addition
    runs through exactly the same `cart_service.add_to_cart` the host uses,
    against the **host's** profile. A guest gets no privilege the host would
    not have.
    """
    _, _, host = await _open_share(session, code)

    verdict, _ = await cart_service.add_to_cart(
        session, host, body.dish_id.upper(), body.quantity, body.mode
    )
    if not verdict.allowed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error_code": verdict.code,
                "error_message": verdict.message,
                "violated_rule": verdict.rule_id,
            },
        )
    return await view_group_cart(code, session)


@router.post("/{code}/close", summary="Stop a group link accepting items")
async def close_share(
    code: str, session: SessionDep, authorization: str | None = Header(default=None)
) -> dict[str, str]:
    """Only the host may close it, and placing the order closes it anyway."""
    user = await require_user(session, authorization)
    share, cart, _ = await _open_share(session, code)
    if cart.user_id != user.id:
        raise HTTPException(status_code=403, detail="Only the host can close this group order.")

    share.closed_at = datetime.now(UTC)
    await session.commit()
    return {"code": code, "status": "closed"}

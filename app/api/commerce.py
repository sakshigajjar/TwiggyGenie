"""Restaurants, menus, carts and orders over REST (M2).

Every route here calls the same service function the matching MCP tool calls,
and builds its response with the same view helpers. That is not tidiness for
its own sake: it is the reason a cart built in the web UI and an order placed
from Claude Desktop cannot disagree, and the reason a guardrail cannot hold
on one surface and not the other.

If you find yourself writing domain logic in this file, it belongs in
`app/services/`.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Query, status
from sqlalchemy import select

from app.api.auth import require_user
from app.api.deps import SessionDep
from app.mcp_server.views import cart_view, dish_view, order_view, restaurant_view
from app.models import Order, Restaurant
from app.schemas.rest import (
    AddItemRequest,
    CartResponse,
    MenuResponse,
    OrderListResponse,
    OrderResponse,
    PlaceOrderRequest,
    PreviewRequest,
    PreviewResponse,
    RestaurantListResponse,
)
from app.services import cart as cart_service
from app.services import catalog as catalog_service
from app.services import orders as order_service
from app.services.catalog import SearchFilters, dish_safety
from app.services.eta import eta_minutes

router = APIRouter(prefix="/api", tags=["commerce"])


def _refuse(verdict) -> HTTPException:
    """Turn a guardrail refusal into an HTTP error.

    MCP returns refusals as `ok=false` results so a model can recover; HTTP
    has status codes for this, and a browser client expects them. Same
    verdict, two idioms — 409 because the request was understood and
    declined, not malformed.
    """
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "error_code": verdict.code,
            "error_message": verdict.message,
            "violated_rule": verdict.rule_id,
        },
    )


# --- catalogue --------------------------------------------------------------


@router.get("/restaurants", response_model=RestaurantListResponse)
async def list_restaurants(
    session: SessionDep,
    authorization: str | None = Header(default=None),
    cuisine: str | None = Query(default=None),
    veg_only: bool = Query(default=False),
    max_price: int | None = Query(default=None, ge=0),
    min_rating: float | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, ge=1),
    spice_min: int | None = Query(default=None, ge=0, le=5),
    spice_max: int | None = Query(default=None, ge=0, le=5),
    q: str | None = Query(default=None, description="Dish name to look for"),
    include_closed: bool = Query(default=False),
    limit: int = Query(default=10, ge=1, le=20),
) -> RestaurantListResponse:
    """Search. The caller's diet and allergens are always applied (M2)."""
    user = await require_user(session, authorization)
    hits = await catalog_service.search_restaurants(
        session,
        user,
        SearchFilters(
            query=q,
            cuisine=cuisine,
            veg_only=veg_only,
            max_price=max_price,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            spice_min=spice_min,
            spice_max=spice_max,
            include_closed=include_closed,
            limit=limit,
        ),
    )
    return RestaurantListResponse(
        restaurants=[
            restaurant_view(
                hit.restaurant,
                hit.distance_km,
                hit.eta_minutes,
                [dish_safety(user, d, None) for d in hit.matching_dishes],
            )
            for hit in hits
        ],
        note=None if hits else "Nothing matched those filters in your city.",
    )


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResponse)
async def get_menu(
    restaurant_id: str,
    session: SessionDep,
    authorization: str | None = Header(default=None),
    safe_only: bool = Query(default=False),
) -> MenuResponse:
    user = await require_user(session, authorization)
    restaurant = await catalog_service.resolve_restaurant(session, user, restaurant_id)
    if restaurant is None:
        raise HTTPException(status_code=404, detail=f"No restaurant {restaurant_id}.")

    _, scored = await catalog_service.get_menu(session, user, restaurant.id, safe_only)
    distance = catalog_service.restaurant_distance_km(user, restaurant)
    soonest = min((s.dish.prep_minutes for s in scored), default=0)
    return MenuResponse(
        restaurant=restaurant_view(restaurant, round(distance, 2), eta_minutes(soonest, distance)),
        dishes=[dish_view(s) for s in scored],
    )


# --- cart -------------------------------------------------------------------


async def _cart_response(session, user) -> CartResponse:
    cart, items = await cart_service.load_cart(session, user)
    totals = await cart_service.totals_for(session, user, cart, items)
    name = None
    if cart.restaurant_id:
        restaurant = await session.get(Restaurant, cart.restaurant_id)
        name = restaurant.name if restaurant else None
    over = user.default_budget is not None and totals.subtotal > user.default_budget
    return CartResponse(
        cart=cart_view(cart, items, totals, name, over),
        warning=await cart_service.budget_note(user, totals),
    )


@router.get("/cart", response_model=CartResponse)
async def view_cart(
    session: SessionDep, authorization: str | None = Header(default=None)
) -> CartResponse:
    return await _cart_response(session, await require_user(session, authorization))


@router.post("/cart/items", response_model=CartResponse)
async def add_item(
    body: AddItemRequest,
    session: SessionDep,
    authorization: str | None = Header(default=None),
) -> CartResponse:
    """Add or set a quantity. Refuses allergens, diet conflicts and closed shops."""
    user = await require_user(session, authorization)
    verdict, _ = await cart_service.add_to_cart(
        session, user, body.dish_id.upper(), body.quantity, body.mode
    )
    if not verdict.allowed:
        raise _refuse(verdict)
    return await _cart_response(session, user)


@router.delete("/cart/items/{dish_id}", response_model=CartResponse)
async def remove_item(
    dish_id: str, session: SessionDep, authorization: str | None = Header(default=None)
) -> CartResponse:
    user = await require_user(session, authorization)
    await cart_service.remove_from_cart(session, user, dish_id.upper())
    return await _cart_response(session, user)


@router.delete("/cart", response_model=CartResponse)
async def clear_cart(
    session: SessionDep, authorization: str | None = Header(default=None)
) -> CartResponse:
    user = await require_user(session, authorization)
    await cart_service.clear_cart(session, user)
    return await _cart_response(session, user)


# --- orders -----------------------------------------------------------------


@router.post("/orders/preview", response_model=PreviewResponse)
async def preview(
    body: PreviewRequest,
    session: SessionDep,
    authorization: str | None = Header(default=None),
) -> PreviewResponse:
    """Mint a single-use confirmation id. Over Rs 2000 this refuses once."""
    user = await require_user(session, authorization)
    result = await order_service.preview_order(session, user, body.acknowledge_budget)
    if not result.verdict.allowed:
        raise _refuse(result.verdict)

    cart, items = await cart_service.load_cart(session, user)
    name = None
    if cart.restaurant_id:
        restaurant = await session.get(Restaurant, cart.restaurant_id)
        name = restaurant.name if restaurant else None

    return PreviewResponse(
        confirmation_id=str(result.confirmation.id),
        expires_at=result.confirmation.expires_at.isoformat(),
        cart=cart_view(cart, items, result.totals, name),
        requires_high_value_confirm=result.requires_high_value_confirm,
        warnings=result.warnings or [],
    )


@router.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def place_order(
    body: PlaceOrderRequest,
    session: SessionDep,
    authorization: str | None = Header(default=None),
) -> OrderResponse:
    """Place the previewed order. Never succeeds without a valid confirmation id."""
    user = await require_user(session, authorization)
    verdict, order = await order_service.place_order(
        session, user, body.confirmation_id, body.high_value_ack
    )
    if not verdict.allowed or order is None:
        raise _refuse(verdict)

    tracked = await order_service.track_order(session, user, str(order.id))
    restaurant = await session.get(Restaurant, order.restaurant_id)
    return OrderResponse(
        order=order_view(
            order,
            tracked.status,
            restaurant.name if restaurant else None,
            tracked.eta_remaining_minutes,
            tracked.events,
        )
    )


@router.get("/orders", response_model=OrderListResponse)
async def list_orders(
    session: SessionDep, authorization: str | None = Header(default=None)
) -> OrderListResponse:
    """The caller's orders, newest first. Scoped by user, never by id alone."""
    user = await require_user(session, authorization)
    rows = await session.scalars(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(20)
    )
    orders = []
    for order in rows:
        tracked = await order_service.track_order(session, user, str(order.id))
        restaurant = await session.get(Restaurant, order.restaurant_id)
        orders.append(
            order_view(
                order,
                tracked.status,
                restaurant.name if restaurant else None,
                tracked.eta_remaining_minutes,
                tracked.events,
            )
        )
    return OrderListResponse(orders=orders)


@router.get("/orders/{order_id}", response_model=OrderResponse)
async def track(
    order_id: str, session: SessionDep, authorization: str | None = Header(default=None)
) -> OrderResponse:
    """Current status. Materialises any transitions that have come due (D10)."""
    user = await require_user(session, authorization)
    tracked = await order_service.track_order(session, user, order_id)
    if not tracked.verdict.allowed or tracked.order is None:
        raise HTTPException(status_code=404, detail="No such order.")

    restaurant = await session.get(Restaurant, tracked.order.restaurant_id)
    return OrderResponse(
        order=order_view(
            tracked.order,
            tracked.status,
            restaurant.name if restaurant else None,
            tracked.eta_remaining_minutes,
            tracked.events,
        )
    )


@router.post("/orders/{order_id}/cancel", response_model=OrderResponse)
async def cancel(
    order_id: str, session: SessionDep, authorization: str | None = Header(default=None)
) -> OrderResponse:
    """Cancel, if the kitchen has not started (D14)."""
    user = await require_user(session, authorization)
    verdict, order = await order_service.cancel_order(session, user, order_id)
    if not verdict.allowed:
        if order is None:
            raise HTTPException(status_code=404, detail="No such order.")
        raise _refuse(verdict)

    tracked = await order_service.track_order(session, user, str(order.id))
    restaurant = await session.get(Restaurant, order.restaurant_id)
    return OrderResponse(
        order=order_view(
            order, tracked.status, restaurant.name if restaurant else None, 0, tracked.events
        )
    )

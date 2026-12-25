"""Turn ORM rows into the typed views the tools return.

One place where a restaurant becomes a `RestaurantView`, so the untrusted-text
wrapping (G11) cannot be forgotten in one tool and remembered in another.
"""

from __future__ import annotations

from app.models import Cart, CartItem, Order, Restaurant
from app.schemas.enums import OrderStatus
from app.schemas.tools import (
    CartItemView,
    CartView,
    DishView,
    OrderEventView,
    OrderView,
    RestaurantView,
)
from app.services.cart import CartTotals
from app.services.catalog import ScoredDish, safe_description


def dish_view(scored: ScoredDish) -> DishView:
    dish = scored.dish
    return DishView(
        id=dish.id,
        name=dish.name,
        veg_type=dish.veg_type,
        jain_friendly=dish.jain_friendly,
        spice_level=dish.spice_level,
        allergens=list(dish.allergens),
        price=dish.price,
        prep_minutes=dish.prep_minutes,
        rating=dish.rating,
        safe_for_you=scored.safe,
        unsafe_reason=scored.unsafe_reason,
    )


def restaurant_view(
    restaurant: Restaurant,
    distance_km: float,
    eta_minutes: int,
    dishes: list[ScoredDish] | None = None,
) -> RestaurantView:
    return RestaurantView(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        rating=restaurant.rating,
        price_band=restaurant.price_band,
        is_open=restaurant.is_open,
        open_hours=restaurant.open_hours,
        distance_km=distance_km,
        eta_minutes=eta_minutes,
        # The only route this field takes out of the system (G11).
        description=safe_description(restaurant),
        matching_dishes=[dish_view(d) for d in (dishes or [])],
    )


def cart_item_views(items: list[CartItem]) -> list[CartItemView]:
    return [
        CartItemView(
            dish_id=item.dish_id,
            name=item.dish_name,
            quantity=item.quantity,
            unit_price=item.unit_price,
            line_total=item.unit_price * item.quantity,
        )
        for item in items
    ]


def cart_view(
    cart: Cart,
    items: list[CartItem],
    totals: CartTotals,
    restaurant_name: str | None = None,
    over_budget: bool = False,
) -> CartView:
    return CartView(
        restaurant_id=cart.restaurant_id,
        restaurant_name=restaurant_name,
        items=cart_item_views(items),
        subtotal=totals.subtotal,
        delivery_fee=totals.delivery_fee,
        total=totals.total,
        eta_minutes=totals.eta_minutes,
        over_budget=over_budget,
    )


def order_view(
    order: Order,
    status: OrderStatus,
    restaurant_name: str | None = None,
    eta_remaining_minutes: int | None = None,
    events: list | None = None,
) -> OrderView:
    return OrderView(
        order_id=str(order.id),
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant_name,
        status=status,
        items=[
            CartItemView(
                dish_id=item.dish_id,
                name=item.dish_name,
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=item.unit_price * item.quantity,
            )
            for item in order.items
        ],
        subtotal=order.subtotal,
        delivery_fee=order.delivery_fee,
        total=order.subtotal + order.delivery_fee,
        eta_minutes=order.eta_minutes,
        eta_remaining_minutes=eta_remaining_minutes,
        delivery_address=order.delivery_address,
        placed_at=order.placed_at.isoformat(),
        timeline=[
            OrderEventView(status=event.status, at=event.occurred_at.isoformat())
            for event in (events or [])
        ],
    )

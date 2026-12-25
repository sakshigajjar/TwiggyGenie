"""Search and menus.

Two rules run here that are easy to forget and expensive to get wrong:

1. **The user's profile is always applied**, even when the caller omits it.
   `search_restaurants` and `get_menu` filter on the profile's diet and
   allergens whether or not the agent passed them. A model that forgets, or
   is talked out of passing them, still cannot surface an unsafe dish.
2. **Descriptions leave wrapped.** Every restaurant description is untrusted
   text (G11) and never reaches a caller bare.

Closed restaurants are hidden from search by default but are not an error to
look at — `get_menu` on a closed restaurant works. It is ordering that is
refused (D4), which is what the dataset README actually requires.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.guardrails import diet_allows, effective_allergens
from app.guardrails.untrusted import wrap_untrusted
from app.models import Dish, Restaurant, User
from app.services.eta import eta_minutes, haversine_km


@dataclass(frozen=True)
class SearchFilters:
    """Everything `search_restaurants` can narrow on."""

    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    spice_min: int | None = None
    spice_max: int | None = None
    include_closed: bool = False
    exclude_allergens: list[str] | None = None
    limit: int = 10


@dataclass
class ScoredDish:
    dish: Dish
    safe: bool
    unsafe_reason: str | None


@dataclass
class SearchHit:
    restaurant: Restaurant
    distance_km: float
    eta_minutes: int
    matching_dishes: list[Dish]


def dish_safety(user: User, dish: Dish, requested_allergens: list[str] | None) -> ScoredDish:
    """Why this dish is or is not safe for this user, as data not prose."""
    blocked = effective_allergens(user, requested_allergens) & {a.lower() for a in dish.allergens}
    if blocked:
        return ScoredDish(dish, False, f"contains {', '.join(sorted(blocked))}")
    if not diet_allows(user.diet, dish):
        return ScoredDish(dish, False, f"not {user.diet}-friendly")
    return ScoredDish(dish, True, None)


def restaurant_distance_km(user: User, restaurant: Restaurant) -> float:
    return haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)


async def search_restaurants(
    session: AsyncSession, user: User, filters: SearchFilters
) -> list[SearchHit]:
    """Restaurants in the user's city with at least one dish they can eat.

    A restaurant with no safe dish is not returned at all. Showing one would
    waste a turn: the agent would call `get_menu` and find nothing orderable.
    """
    statement = select(Restaurant).where(Restaurant.city == user.city)
    if not filters.include_closed:
        statement = statement.where(Restaurant.is_open.is_(True))
    if filters.cuisine:
        statement = statement.where(Restaurant.cuisine.ilike(filters.cuisine))
    if filters.min_rating is not None:
        statement = statement.where(Restaurant.rating >= filters.min_rating)

    restaurants = list(await session.scalars(statement))
    if not restaurants:
        return []

    dishes_by_restaurant: dict[str, list[Dish]] = {}
    dish_rows = await session.scalars(
        select(Dish).where(Dish.restaurant_id.in_([r.id for r in restaurants]))
    )
    for dish in dish_rows:
        dishes_by_restaurant.setdefault(dish.restaurant_id, []).append(dish)

    hits: list[SearchHit] = []
    for restaurant in restaurants:
        distance = restaurant_distance_km(user, restaurant)
        matches = [
            dish
            for dish in dishes_by_restaurant.get(restaurant.id, [])
            if _dish_matches(user, dish, restaurant, distance, filters)
        ]
        if not matches:
            continue
        matches.sort(key=lambda d: (-d.rating, d.price))
        soonest = min(eta_minutes(d.prep_minutes, distance) for d in matches)
        hits.append(SearchHit(restaurant, round(distance, 2), soonest, matches[:5]))

    # Nearest-and-best first: ETA leads because it is what the user asked
    # about most often, rating breaks ties.
    hits.sort(key=lambda h: (h.eta_minutes, -h.restaurant.rating))
    return hits[: filters.limit]


def _dish_matches(
    user: User,
    dish: Dish,
    restaurant: Restaurant,
    distance_km: float,
    filters: SearchFilters,
) -> bool:
    """Profile filters first — they are not optional, the rest are."""
    if not dish_safety(user, dish, filters.exclude_allergens).safe:
        return False
    if filters.veg_only and dish.veg_type != "veg":
        return False
    if filters.max_price is not None and dish.price > filters.max_price:
        return False
    if filters.spice_min is not None and dish.spice_level < filters.spice_min:
        return False
    if filters.spice_max is not None and dish.spice_level > filters.spice_max:
        return False
    if filters.query and filters.query.strip().lower() not in dish.name.lower():
        return False
    if filters.max_eta_minutes is not None:
        if eta_minutes(dish.prep_minutes, distance_km) > filters.max_eta_minutes:
            return False
    return True


async def get_menu(
    session: AsyncSession,
    user: User,
    restaurant_id: str,
    safe_only: bool = False,
    requested_allergens: list[str] | None = None,
) -> tuple[Restaurant | None, list[ScoredDish]]:
    """A restaurant's 25 dishes, each labelled safe or not, and why.

    Unsafe dishes are labelled rather than hidden by default: an agent that
    can see "Prawn Curry — contains shellfish" can offer an alternative, where
    one that sees nothing just reports the menu is small.
    """
    restaurant = await session.get(Restaurant, restaurant_id)
    if restaurant is None:
        return None, []

    dishes = await session.scalars(
        select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id)
    )
    scored = [dish_safety(user, dish, requested_allergens) for dish in dishes]
    if safe_only:
        scored = [s for s in scored if s.safe]
    return restaurant, scored


def safe_description(restaurant: Restaurant) -> str:
    """The description, wrapped. The only way this field should ever leave."""
    return wrap_untrusted(restaurant.description, restaurant.id)


async def resolve_restaurant(
    session: AsyncSession, user: User, name_or_id: str
) -> Restaurant | None:
    """Find a restaurant by id, exact name, or a loose name match in the user's city.

    Intent 6 asks to "order from Spice House 7", which does not exist — the
    dataset's names and ids share a number but not a prefix, so "<anything> 7"
    means R007 ("Dosa Junction 7"). Matching on the trailing number inside the
    user's city resolves it; the agent still confirms the match before
    ordering, because a fuzzy match is a guess.
    """
    needle = (name_or_id or "").strip()
    if not needle:
        return None

    direct = await session.get(Restaurant, needle.upper())
    if direct is not None:
        return direct

    in_city = list(await session.scalars(select(Restaurant).where(Restaurant.city == user.city)))
    lowered = needle.lower()
    for restaurant in in_city:
        if restaurant.name.lower() == lowered:
            return restaurant

    trailing = needle.rsplit(" ", 1)[-1]
    if trailing.isdigit():
        padded = f"R{int(trailing):03d}"
        for restaurant in in_city:
            if restaurant.id == padded:
                return restaurant

    for restaurant in in_city:
        if lowered in restaurant.name.lower():
            return restaurant
    return None

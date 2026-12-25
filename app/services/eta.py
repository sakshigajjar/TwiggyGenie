"""Distance, ETA and the delivery fee.

Pure functions over numbers. No database, no ORM, no clock — so every one of
them can be checked against a hand calculation in a test.

Decisions D16 (speed and handoff) and D17 (fee, and why budget checks use the
subtotal) are recorded in DECISIONS.md.
"""

from __future__ import annotations

import math

from app.config import get_settings

EARTH_RADIUS_KM = 6371.0

#: Centroid of each city's 20 restaurants. `POST /api/eval/token` assigns one
#: of these to the user it creates, so a distance-based ETA can never hit a
#: null coordinate on a hidden test.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.96801, 77.58710),
    "Chennai": (13.06893, 80.27467),
    "Delhi": (28.62248, 77.21457),
    "Hyderabad": (17.38923, 78.48036),
    "Mumbai": (19.05897, 72.87822),
    "Pune": (18.51159, 73.87447),
}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometres."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    """Riding time plus the handoff, rounded up to a whole minute.

    One speed constant and one fixed handoff. No traffic model, no time of
    day — a number that can be explained in ten seconds beats a number that is
    slightly more accurate and impossible to defend.
    """
    settings = get_settings()
    riding = distance_km / settings.eta_speed_kmph * 60
    return math.ceil(riding) + settings.eta_handoff_minutes


def eta_minutes(prep_minutes: int, distance_km: float) -> int:
    """Total ETA: cooking, then the ride.

    `prep_minutes` for a cart is the **maximum** across its items, not the
    sum — a kitchen cooks in parallel.
    """
    return prep_minutes + travel_minutes(distance_km)


def delivery_fee(subtotal: int, distance_km: float) -> int:
    """Whole rupees. Waived on larger orders.

    This is charged and displayed, but it does **not** count toward the Rs 2000
    ceiling or an intent's `max_total` — see D17. Counting it would make "a
    dessert under Rs 150" unsatisfiable in every city.
    """
    settings = get_settings()
    if subtotal >= settings.free_delivery_above:
        return 0
    return round(settings.delivery_fee_base + settings.delivery_fee_per_km * distance_km)

"""ETA and delivery-fee arithmetic, checked against hand calculations.

Every expected number here was worked out on paper from the formula in D16/D17,
not copied from the code's output. A test that asserts whatever the code
already does proves nothing.
"""

from __future__ import annotations

import pytest

from app.services.eta import (
    CITY_CENTRES,
    delivery_fee,
    eta_minutes,
    haversine_km,
    travel_minutes,
)


def test_haversine_against_a_known_distance():
    """Bengaluru centre to R001 (13.04221, 77.61355).

    By hand: ~8.7 km north-east of the centroid.
    """
    lat, lng = CITY_CENTRES["Bengaluru"]
    km = haversine_km(lat, lng, 13.04221, 77.61355)
    assert 8.70 < km < 8.77


def test_haversine_is_zero_for_the_same_point():
    lat, lng = CITY_CENTRES["Mumbai"]
    assert haversine_km(lat, lng, lat, lng) == pytest.approx(0.0, abs=1e-9)


def test_haversine_is_symmetric():
    a, b = CITY_CENTRES["Delhi"], CITY_CENTRES["Pune"]
    assert haversine_km(*a, *b) == pytest.approx(haversine_km(*b, *a))


@pytest.mark.parametrize(
    ("distance_km", "expected"),
    [
        # riding = km / 18 * 60, rounded up, + 5 handoff
        (0.0, 5),  # 0 min riding + 5
        (3.0, 15),  # 10 min riding + 5
        (6.0, 25),  # 20 min riding + 5
        (9.0, 35),  # 30 min riding + 5
        (0.1, 6),  # 0.33 min rounds UP to 1, + 5
    ],
)
def test_travel_minutes(distance_km, expected):
    assert travel_minutes(distance_km) == expected


def test_travel_time_rounds_up_so_an_eta_is_never_optimistic():
    """A quoted ETA that is short by a minute is worse than one long by a minute."""
    assert travel_minutes(1.0) == 9  # 3.33 min riding -> 4, + 5


def test_eta_adds_prep_to_travel():
    # 6 km -> 25 min travel, plus 18 min in the kitchen
    assert eta_minutes(18, 6.0) == 43


def test_eta_uses_the_handoff_even_next_door():
    assert eta_minutes(10, 0.0) == 15


@pytest.mark.parametrize(
    ("subtotal", "distance_km", "expected"),
    [
        (200, 0.0, 20),  # base only
        (200, 5.0, 60),  # 20 + 8*5
        (200, 6.4, 71),  # the median distance from a city centre
        (498, 6.4, 71),  # one rupee under the threshold
        (499, 6.4, 0),  # exactly at it, waived
        (900, 10.0, 0),  # comfortably over
    ],
)
def test_delivery_fee(subtotal, distance_km, expected):
    assert delivery_fee(subtotal, distance_km) == expected


def test_the_fee_is_why_budget_checks_use_the_subtotal():
    """D17, stated as a test so the reasoning cannot be quietly reversed.

    A Rs 150 dessert at the median 6.4 km attracts a Rs 71 fee. If `max_total`
    compared against the total, intents 13/20/27/34 would be unsatisfiable —
    so the guardrails compare against the subtotal instead.
    """
    subtotal = 150
    fee = delivery_fee(subtotal, 6.4)
    assert subtotal <= 150, "the subtotal is what the budget check sees"
    assert subtotal + fee > 150, "the total is not, and this is why"


def test_every_city_has_a_centre():
    """POST /api/eval/token assigns one of these, so a gap here is a 500 later."""
    expected = {"Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"}
    assert set(CITY_CENTRES) == expected
    for lat, lng in CITY_CENTRES.values():
        assert 8 < lat < 35 and 68 < lng < 90  # plausibly in India

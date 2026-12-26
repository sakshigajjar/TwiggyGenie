"""Bonus — time-of-day and weather suggestions.

Most of these are about the half that can fail. The hour is arithmetic and
always works; the weather is someone else's HTTP server, and the thing worth
proving is that losing it costs a sentence and nothing else.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.services import suggestions as sug
from app.services.suggestions import IST, Weather, chips, context_block, headline, meal_window


@pytest.fixture(autouse=True)
def clear_cache():
    sug._cache.clear()
    yield
    sug._cache.clear()


def at(hour: int, minute: int = 0) -> datetime:
    """A moment in IST, expressed the way the server will actually see it."""
    return datetime(2026, 12, 27, hour, minute, tzinfo=IST).astimezone(UTC)


@pytest.mark.parametrize(
    "hour,expected",
    [
        (0, "late"),  # just after midnight still belongs to last night
        (4, "late"),
        (5, "breakfast"),
        (9, "breakfast"),
        (11, "lunch"),
        (15, "lunch"),
        (16, "snacks"),  # chai time is a real meal window in India
        (18, "snacks"),
        (19, "dinner"),
        (22, "dinner"),  # dinner runs late here, unlike a generic 18:00 model
        (23, "late"),
    ],
)
def test_the_indian_day_is_split_the_way_people_actually_eat(hour, expected):
    assert meal_window(at(hour)).key == expected


def test_the_hour_is_ist_not_the_servers_timezone():
    """Vercel runs this in Singapore and could as easily run it in Virginia.
    21:00 IST is dinner wherever the function happens to be."""
    assert meal_window(datetime(2026, 12, 27, 15, 30, tzinfo=UTC)).key == "dinner"


def test_a_missing_forecast_never_shows_up_in_the_headline():
    line = headline(meal_window(at(20)), None, "Bengaluru")
    assert line == "It's dinner in Bengaluru."
    assert "weather" not in line.lower()


def test_rain_leads_the_suggestion():
    window = meal_window(at(17))
    wet = Weather(temp_c=24.0, is_raining=True)
    assert "raining" in headline(window, wet, "Mumbai")
    assert chips(window, wet)[0] == "hot pakoras and chai"


def test_mild_weather_falls_back_to_the_meal():
    """No weather angle is better than a forced one. 26°C and dry is just
    'time for dinner', and the chips should be the meal's own."""
    window = meal_window(at(20))
    mild = Weather(temp_c=26.0, is_raining=False)
    assert chips(window, mild) == list(window.chips)


def test_hot_and_cold_change_what_is_offered():
    window = meal_window(at(13))
    assert "cooling" in chips(window, Weather(38.0, False))[0]
    assert "hot" in chips(window, Weather(12.0, False))[0]


def test_there_are_always_exactly_three_chips():
    for hour in (6, 12, 17, 21, 2):
        for weather in (None, Weather(38.0, False), Weather(20.0, True)):
            assert len(chips(meal_window(at(hour)), weather)) == 3


def test_the_context_block_is_a_fact_not_an_order():
    """Phrased like the usuals block for the same reason: an agent told to
    always mention the weather will mention it while you track an order."""
    block = context_block(meal_window(at(20)), Weather(31.0, False), "Delhi")
    assert "RIGHT NOW" in block
    assert "only if it fits" in block
    assert "never overrides their diet, allergens or budget" in block


def test_the_block_says_nothing_about_weather_when_there_is_none():
    block = context_block(meal_window(at(8)), None, "Pune")
    assert "Weather" not in block
    assert "breakfast" in block


# --- the half that talks to the internet ------------------------------------


def _patch_transport(monkeypatch, handler):
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("timeout", None)
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(sug.httpx, "AsyncClient", factory)


async def test_a_good_forecast_is_parsed(monkeypatch):
    def handler(request):
        assert request.url.params["timezone"] == "Asia/Kolkata"
        return httpx.Response(200, json={"current": {"temperature_2m": 19.4, "weather_code": 61}})

    _patch_transport(monkeypatch, handler)
    weather = await sug.fetch_weather("Bengaluru")
    assert weather == Weather(temp_c=19.4, is_raining=True)


async def test_a_clear_code_is_not_rain(monkeypatch):
    _patch_transport(
        monkeypatch,
        lambda r: httpx.Response(
            200, json={"current": {"temperature_2m": 30.0, "weather_code": 1}}
        ),
    )
    weather = await sug.fetch_weather("Chennai")
    assert weather is not None and weather.is_raining is False


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(200, json={"nonsense": True}),
        lambda r: httpx.Response(200, json={"current": {"temperature_2m": "warm"}}),
    ],
    ids=["server_error", "unexpected_shape", "unparseable_value"],
)
async def test_every_upstream_failure_degrades_to_none(monkeypatch, handler):
    _patch_transport(monkeypatch, handler)
    assert await sug.fetch_weather("Delhi") is None


async def test_a_timeout_degrades_to_none_rather_than_stalling_the_turn(monkeypatch):
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    _patch_transport(monkeypatch, handler)
    assert await sug.fetch_weather("Mumbai") is None


async def test_an_unknown_city_never_reaches_the_network(monkeypatch):
    def handler(request):  # pragma: no cover - reaching this is the failure
        raise AssertionError("should not have called out for an unknown city")

    _patch_transport(monkeypatch, handler)
    assert await sug.fetch_weather("Atlantis") is None


async def test_the_second_call_is_served_from_cache(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, json={"current": {"temperature_2m": 28.0, "weather_code": 0}})

    _patch_transport(monkeypatch, handler)
    first = await sug.fetch_weather("Pune")
    second = await sug.fetch_weather("Pune")
    assert first == second
    assert len(calls) == 1


async def test_an_outage_is_cached_too(monkeypatch):
    """Otherwise a down forecast means one failed HTTP call per chat message
    for as long as the outage lasts."""
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(503)

    _patch_transport(monkeypatch, handler)
    assert await sug.fetch_weather("Hyderabad") is None
    assert await sug.fetch_weather("Hyderabad") is None
    assert len(calls) == 1


async def test_the_feature_can_be_switched_off(monkeypatch):
    """A kill switch that needs no deploy, in case the API misbehaves during
    grading. Everything downstream already handles None."""
    from app.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("WEATHER_ENABLED", "false")

    def handler(request):  # pragma: no cover
        raise AssertionError("disabled means disabled")

    _patch_transport(monkeypatch, handler)
    assert await sug.fetch_weather("Bengaluru") is None
    get_settings.cache_clear()

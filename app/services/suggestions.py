"""Bonus — what to suggest, given the hour and the weather.

Two inputs, one output. The hour is free and always right; the weather costs
an HTTP call and sometimes isn't there. The whole module is built so the
second one failing changes nothing structural — you get a slightly less
interesting suggestion, never an error and never a stalled turn.

Nothing here decides anything. It produces a sentence the agent is given as
context and a few chips the landing page shows, and both go through the same
guardrails as any other request. "It's raining, have pakoras" is a nudge; if
the pakoras have peanuts and the user is allergic, `add_to_cart` still refuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

import httpx

from app.config import get_settings
from app.models import User
from app.services.eta import CITY_CENTRES

#: India has one timezone, and every city in the dataset is in it.
IST = timezone(timedelta(hours=5, minutes=30), name="IST")

#: Open-Meteo needs no key and no signup, which is the reason it is here
#: rather than a provider that would have put a secret in the repo.
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"

#: WMO weather codes, collapsed to the only distinction that changes what
#: someone wants to eat. The full table has 28 entries and the difference
#: between "slight" and "moderate" drizzle does not change the answer.
_RAIN_CODES = range(51, 100)  # drizzle, rain, snow, showers, thunderstorm


@dataclass(frozen=True)
class Weather:
    temp_c: float
    is_raining: bool

    @property
    def mood(self) -> str:
        if self.is_raining:
            return "rainy"
        if self.temp_c >= 33:
            return "hot"
        if self.temp_c <= 18:
            return "cold"
        return "mild"


@dataclass(frozen=True)
class MealWindow:
    key: str
    label: str
    chips: tuple[str, ...]


#: Indian meal times, not the generic 12:00 lunch. Dinner starts late and
#: "chai and something fried" at 5pm is a real meal window here, which is
#: exactly the kind of thing a generic time-of-day model gets wrong.
MEAL_WINDOWS: tuple[tuple[int, MealWindow], ...] = (
    (
        5,
        MealWindow(
            "breakfast",
            "breakfast",
            ("idli sambar", "poha", "a light breakfast under 150"),
        ),
    ),
    (11, MealWindow("lunch", "lunch", ("a veg thali", "biryani for lunch", "a light jain lunch"))),
    (
        16,
        MealWindow(
            "snacks",
            "evening chai and snacks",
            ("samosa and chai", "something fried", "a snack under 150"),
        ),
    ),
    (
        19,
        MealWindow(
            "dinner",
            "dinner",
            ("butter naan and curry", "dinner for two under 600", "something spicy for dinner"),
        ),
    ),
    (
        23,
        MealWindow(
            "late",
            "a late-night bite",
            ("something quick", "a late dessert", "anything open right now"),
        ),
    ),
)


def meal_window(now: datetime | None = None) -> MealWindow:
    """Which meal it is in India right now. Pure, so it is trivially testable."""
    hour = (now or datetime.now(UTC)).astimezone(IST).hour
    chosen = MEAL_WINDOWS[-1][1]  # 23:00-05:00 wraps to late night
    for start, window in MEAL_WINDOWS:
        if hour >= start:
            chosen = window
    return chosen


async def fetch_weather(city: str) -> Weather | None:
    """Current conditions at a city centre, or None if anything goes wrong.

    `None` is a first-class answer, not an error path bolted on. A food app
    that cannot order because a weather API is slow would be a worse product
    than one that never mentioned the weather, so every failure — timeout,
    non-200, unknown city, malformed JSON — returns None and the caller
    carries on with the hour alone.
    """
    settings = get_settings()
    if not settings.weather_enabled or city not in CITY_CENTRES:
        return None

    cached = _cache_get(city)
    if cached is not None:
        return cached.value

    lat, lng = CITY_CENTRES[city]
    try:
        async with httpx.AsyncClient(timeout=settings.weather_timeout_seconds) as client:
            response = await client.get(
                WEATHER_URL,
                params={
                    "latitude": lat,
                    "longitude": lng,
                    "current": "temperature_2m,weather_code",
                    "timezone": "Asia/Kolkata",
                },
            )
            response.raise_for_status()
            current = response.json()["current"]
            weather = Weather(
                temp_c=float(current["temperature_2m"]),
                is_raining=int(current["weather_code"]) in _RAIN_CODES,
            )
    except (TimeoutError, httpx.HTTPError, KeyError, ValueError, TypeError):
        # Cache the miss too, briefly, so an outage does not mean one failed
        # HTTP call per request for as long as it lasts.
        _cache_put(city, None)
        return None

    _cache_put(city, weather)
    return weather


# --- cache ------------------------------------------------------------------
#
# This is the one dictionary in the codebase that survives between requests,
# and it is worth being precise about why that does not break the zero-in-
# memory-state rule. State is something whose loss changes an answer: a cart,
# a confirmation id, an order. Losing this costs one HTTP call. Two serverless
# instances disagreeing about the temperature by twenty minutes is not a bug,
# and putting the weather in Postgres would be a write on the read path to
# protect nothing.


@dataclass(frozen=True)
class _Entry:
    value: Weather | None
    expires_at: datetime


_cache: dict[str, _Entry] = {}


def _cache_get(city: str) -> _Entry | None:
    entry = _cache.get(city)
    if entry is None or entry.expires_at <= datetime.now(UTC):
        return None
    return entry


def _cache_put(city: str, value: Weather | None) -> None:
    minutes = get_settings().weather_cache_minutes if value else 1
    _cache[city] = _Entry(value, datetime.now(UTC) + timedelta(minutes=minutes))


# --- what the user actually sees --------------------------------------------


def headline(window: MealWindow, weather: Weather | None, city: str) -> str:
    """One line for the top of the page. Never mentions a missing forecast."""
    if weather is None:
        return f"It's {window.label} in {city}."
    if weather.is_raining:
        return f"It's raining in {city} — good {window.label} weather for something hot."
    if weather.mood == "hot":
        return f"{round(weather.temp_c)}°C in {city}. Something cooling for {window.label}?"
    if weather.mood == "cold":
        return f"{round(weather.temp_c)}°C in {city} — {window.label}, and warm food weather."
    return f"{round(weather.temp_c)}°C in {city}. Time for {window.label}."


#: What the weather makes people want, as search text a user might have typed.
#: Kept as plain phrases rather than dish ids on purpose — a dish id would go
#: stale against the dataset and would skip search, which is where the diet
#: and allergen labelling happens.
_WEATHER_CHIPS: dict[str, tuple[str, ...]] = {
    "rainy": ("hot pakoras and chai", "something warm and spicy"),
    "hot": ("something cooling", "a cold lassi or dessert"),
    "cold": ("something hot and comforting", "soup or a warm curry"),
    "mild": (),
}


def chips(window: MealWindow, weather: Weather | None) -> list[str]:
    """Three suggestions for the landing page, weather first when it has one."""
    weather_first = _WEATHER_CHIPS[weather.mood] if weather else ()
    out: list[str] = []
    for phrase in (*weather_first, *window.chips):
        if phrase not in out:
            out.append(phrase)
    return out[:3]


def context_block(window: MealWindow, weather: Weather | None, city: str) -> str:
    """The block handed to the agent.

    Phrased as a fact, not an instruction, for the same reason the usuals
    block is: the model should mention the weather when it fits the request
    and shut up about it when someone has asked for a specific dish. An
    instruction to "always suggest something seasonal" produces an agent that
    talks about the rain when you asked it to track your order.
    """
    lines = [f"RIGHT NOW: it is {window.label} time in {city} (IST)."]
    if weather is not None:
        condition = "raining" if weather.is_raining else f"{weather.mood}, no rain"
        lines.append(f"Weather there: {round(weather.temp_c)}°C, {condition}.")
    lines.append(
        "Use this only if it fits what they asked for — a seasonal nudge is "
        "welcome on an open-ended request and unwelcome on a specific one. "
        "It never overrides their diet, allergens or budget."
    )
    return "\n".join(lines)


async def for_user(user: User, now: datetime | None = None) -> tuple[str, list[str], str]:
    """Everything a surface needs: headline, chips, agent context block."""
    window = meal_window(now)
    weather = await fetch_weather(user.city)
    return (
        headline(window, weather, user.city),
        chips(window, weather),
        context_block(window, weather, user.city),
    )

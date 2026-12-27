"""The guard that stops a run which cannot finish.

Written after exhausting two providers' daily allowances in one afternoon.
Both failures were the same shape: a run was started that needed more
requests than the day had left, and nothing in the code knew the difference
between a per-minute ceiling and a per-day one.
"""

from __future__ import annotations

import pytest

from app.agent.limits import KNOWN, MODEL_CALLS_PER_INTENT, UNKNOWN, limits_for
from evals import budget


@pytest.fixture(autouse=True)
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(budget, "LEDGER", tmp_path / "budget.json")
    yield


def test_an_unknown_model_is_assumed_small():
    """Guessing high is how you lose a day. Guessing low costs one short run."""
    assert limits_for("whoever", "some-new-model") is UNKNOWN
    assert UNKNOWN.requests_per_day <= 100


def test_the_limits_we_learned_the_hard_way_are_recorded():
    groq = limits_for("groq", "openai/gpt-oss-120b")
    assert groq.requests_per_day == 100  # quoted in the 429 body
    gemini = limits_for("gemini", "gemini-3.5-flash-lite")
    assert (gemini.requests_per_minute, gemini.requests_per_day) == (15, 500)


def test_every_known_entry_cites_where_its_numbers_came_from():
    """A limits table nobody can audit becomes folklore."""
    for key, limits in KNOWN.items():
        assert limits.source, f"{key} has no source"


def test_a_fresh_day_affords_the_full_suite_on_gemini():
    allowed, why = budget.plan("gemini", "gemini-3.5-flash-lite", 40)
    assert allowed == 40
    assert "fits" in why


def test_groq_cannot_afford_forty_intents_and_says_so():
    """The exact mistake: 40 intents need ~400 requests, Groq allows 100."""
    allowed, why = budget.plan("groq", "openai/gpt-oss-120b", 40)
    assert allowed == 10  # 100 requests / 10 calls per intent
    assert "Trimming" in why


def test_spending_accumulates_across_runs():
    """Each run used to start blind. Four reasonable runs emptied the day."""
    budget.record("gemini", "gemini-3.5-flash-lite", 300)
    budget.record("gemini", "gemini-3.5-flash-lite", 150)
    state = budget.check("gemini", "gemini-3.5-flash-lite")
    assert state.spent == 450
    assert state.remaining == 50
    assert state.intents_left == 5


def test_an_exhausted_day_refuses_rather_than_trying():
    budget.record("groq", "openai/gpt-oss-120b", 100)
    allowed, why = budget.plan("groq", "openai/gpt-oss-120b", 25)
    assert allowed == 0
    assert "Nothing left today" in why


def test_one_provider_running_dry_does_not_block_another():
    budget.record("groq", "openai/gpt-oss-120b", 100)
    allowed, _ = budget.plan("gemini", "gemini-3.5-flash-lite", 25)
    assert allowed == 25


def test_a_corrupt_ledger_does_not_block_a_run():
    """The provider's own 429 is the backstop; a bad local file must not be
    the thing that stops a run on deadline day."""
    budget.LEDGER.parent.mkdir(parents=True, exist_ok=True)
    budget.LEDGER.write_text("{not json", encoding="utf-8")
    assert budget.check("gemini", "gemini-2.5-flash").spent == 0


def test_the_per_intent_estimate_is_not_optimistic():
    """Measured at 7.9 tool calls per intent; the estimate must sit above it."""
    assert MODEL_CALLS_PER_INTENT >= 9


# --- the limiter must not tax a single conversation ------------------------


async def test_one_chat_turn_is_never_paced():
    """The bug this replaced: a fixed gap charged every call five seconds,
    adding ~40s of invented latency to every conversation on the live site.
    Eight calls is a normal turn and sits well under any per-minute limit."""
    import time

    from app.agent.providers import _RateLimiter

    limiter = _RateLimiter()
    started = time.monotonic()
    for _ in range(8):
        await limiter.wait()
    assert time.monotonic() - started < 0.5


async def test_pacing_still_engages_once_the_window_is_full():
    """Protection must survive the fix, or we are back to 429s on eval runs."""
    import asyncio
    import time

    from app.agent.providers import _RateLimiter

    limiter = _RateLimiter()
    for _ in range(limiter._limit()):
        await limiter.wait()

    started = time.monotonic()
    waiter = asyncio.create_task(limiter.wait())
    await asyncio.sleep(0.3)
    assert not waiter.done(), "the window was full; this call should be waiting"
    waiter.cancel()
    assert time.monotonic() - started < 2


# --- a per-minute limit is not the end of the day --------------------------


def test_a_daily_exhaustion_stops_the_run():
    from evals.run import is_quota_error

    assert is_quota_error(
        "429 RESOURCE_EXHAUSTED ... Quota exceeded for metric: "
        "generate_content_free_tier_requests, limit: 500 ... per day limit exceeded"
    )


def test_a_per_minute_limit_does_not():
    """This aborted a ten-intent run after one intent, on a key that was
    still fine a second later. Backoff recovers from these."""
    from evals.run import is_quota_error

    assert not is_quota_error(
        "429 RESOURCE_EXHAUSTED ... limit: 15 ... Generate content requests per "
        "minute limit exceeded ... Please retry in 44.4s"
    )


def test_groqs_daily_wording_is_recognised_too():
    from evals.run import is_quota_error

    assert is_quota_error("rate_limit_exceeded ... on requests per day (RPD): Limit 100, Used 100")

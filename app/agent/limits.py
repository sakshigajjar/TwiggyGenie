"""What each free tier actually allows, as data.

Written after burning two providers' daily allowances in one afternoon. The
rate limiter I had paced requests per *minute*; both providers died on
requests per *day*. Two different ceilings, and knowing one of them is the
same as knowing none.

Every number here is either published by the provider or read straight out
of a 429 we received — the message bodies quote the limit, which makes them
the most trustworthy source available. Where a model is unknown the default
is deliberately pessimistic: running fewer intents than possible costs a
smaller table, running more costs the whole run.

Nothing here talks to the network. It is a lookup table and two dataclasses,
so it can be read in ten seconds during the walkthrough.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    """One provider/model's free-tier ceilings."""

    requests_per_minute: int
    requests_per_day: int
    #: How the numbers were obtained, so a stale entry can be audited rather
    #: than trusted.
    source: str


#: Conservative enough that an unknown model cannot run us dry before we
#: notice. If a real limit is higher, the cost is a smaller first run.
UNKNOWN = Limits(requests_per_minute=10, requests_per_day=100, source="unknown model, assumed low")

#: Keyed by "provider:model". Exact strings, because a near-miss silently
#: falls back to UNKNOWN rather than guessing wrong in the dangerous
#: direction.
KNOWN: dict[str, Limits] = {
    # Quoted verbatim in the 429 we received on 26 Dec:
    # "limit: 15 ... per minute" and "limit: 500 ... per day".
    "gemini:gemini-3.5-flash-lite": Limits(15, 500, "429 body, 26 Dec 2026"),
    "gemini:gemini-2.5-flash-lite": Limits(15, 500, "429 body, 26 Dec 2026"),
    "gemini:gemini-2.5-flash": Limits(10, 250, "429 body + published free tier"),
    # The 3.8 line has a much smaller free allowance than the flash-lite line.
    "gemini:gemini-3.8-flash": Limits(5, 20, "published free tier, conservative"),
    # "requests per day (RPD): Limit 100, Used 100" — 429 body, 27 Dec.
    "groq:openai/gpt-oss-120b": Limits(25, 100, "429 body, 27 Dec 2026"),
    "groq:llama-3.3-70b-versatile": Limits(25, 100, "same org-wide RPD"),
}


def limits_for(provider: str, model: str) -> Limits:
    """The ceilings for one provider/model, pessimistic when unrecognised."""
    return KNOWN.get(f"{provider}:{model}", UNKNOWN)


#: Measured, not guessed. The one clean 40-intent run averaged 7.9 tool calls
#: per intent, and the loop makes about one model call per tool call plus a
#: final one to write the reply. Rounded up: the expensive mistake is
#: under-estimating.
MODEL_CALLS_PER_INTENT = 10


def intents_affordable(remaining_requests: int) -> int:
    """How many intents fit in what is left of today's allowance."""
    return max(0, remaining_requests // MODEL_CALLS_PER_INTENT)

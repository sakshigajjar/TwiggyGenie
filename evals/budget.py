"""A daily ledger of model requests, so repeated runs cannot run us dry.

The gap this closes: each eval run started knowing nothing about what the
previous runs that day had already spent. Four runs in one afternoon, each
individually reasonable, together exhausted two providers — including the
key a grader's live demo depends on.

So requests are counted on disk, keyed by provider, model and the date in
the provider's own reset timezone. A run asks "how much is left" before it
starts and refuses to begin one it cannot finish.

Deliberately **not** in `app/`. Production must stay free of disk state —
it runs on serverless functions where a local file is a lie. This is a
developer tool for the harness, and the limiter inside the app stays a pure
in-process pacer.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.agent.limits import MODEL_CALLS_PER_INTENT, limits_for

LEDGER = Path(__file__).resolve().parent / "results" / ".budget.json"

#: Google and Groq both reset on US Pacific midnight, not on local midnight.
#: Counting by IST date would roll the ledger over at the wrong moment and
#: hand back an allowance the provider has not actually restored.
PACIFIC = timezone(timedelta(hours=-8))


@dataclass(frozen=True)
class Budget:
    provider: str
    model: str
    spent: int
    allowed: int

    @property
    def remaining(self) -> int:
        return max(0, self.allowed - self.spent)

    @property
    def intents_left(self) -> int:
        return self.remaining // MODEL_CALLS_PER_INTENT


def _today() -> str:
    return datetime.now(PACIFIC).strftime("%Y-%m-%d")


def _fingerprint() -> str:
    """Eight hex characters identifying the active API key, never the key.

    Quota is per credential, so the tally has to be too. Keyed by model
    alone, swapping in a fresh key inherited the old key's spend and the
    guard refused a run the new key could easily afford — which is the
    mirror image of the bug it was written to prevent.
    """
    from app.config import get_settings

    settings = get_settings()
    secret = settings.gemini_api_key or settings.groq_api_key or ""
    return hashlib.sha256(secret.encode()).hexdigest()[:8] if secret else "nokey"


def _key(provider: str, model: str) -> str:
    return f"{_today()}|{provider}|{model}|{_fingerprint()}"


def _read() -> dict[str, int]:
    if not LEDGER.is_file():
        return {}
    try:
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # A corrupt ledger must not block a run; treat it as "spent nothing
        # recorded" and let the provider's own 429 be the backstop.
        return {}


def check(provider: str, model: str) -> Budget:
    """What is left of today's allowance for this provider and model."""
    limits = limits_for(provider, model)
    return Budget(provider, model, _read().get(_key(provider, model), 0), limits.requests_per_day)


def record(provider: str, model: str, requests: int) -> None:
    """Add to today's tally. Called once per run with what it actually used."""
    ledger = _read()
    ledger[_key(provider, model)] = ledger.get(_key(provider, model), 0) + requests
    # Keep only the last few days so the file stays readable by eye.
    recent = sorted(ledger)[-12:]
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(
        json.dumps({k: ledger[k] for k in recent}, indent=2, sort_keys=True), encoding="utf-8"
    )


def plan(provider: str, model: str, wanted_intents: int) -> tuple[int, str]:
    """How many intents to actually run, and why.

    Returns the number to run — never more than today's allowance affords —
    and a line explaining it. Trimming beats failing: sixteen intents
    completed is a table, forty abandoned at intent two is not.
    """
    budget = check(provider, model)
    limits = limits_for(provider, model)
    header = (
        f"{provider}:{model} — {budget.spent}/{budget.allowed} requests used today "
        f"(limit source: {limits.source})"
    )

    if budget.remaining <= 0:
        return 0, f"{header}\n  Nothing left today. Wait for the reset or switch provider."

    affordable = budget.intents_left
    if affordable >= wanted_intents:
        return wanted_intents, f"{header}\n  Running {wanted_intents} intents, which fits."
    return affordable, (
        f"{header}\n  {wanted_intents} intents would need "
        f"{wanted_intents * MODEL_CALLS_PER_INTENT} requests but only {budget.remaining} "
        f"remain. Trimming to {affordable} so the run completes; use --resume later."
    )

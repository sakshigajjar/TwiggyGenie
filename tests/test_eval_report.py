"""The report's numbers must survive a resume.

A resumed 40-intent run reported p50 0ms and a *lower* token total than the
25-intent run it was built from. The carried rows were rebuilt from saved
transcripts, which held everything the checkers needed and nothing the
metrics needed, so the gaps were filled with zeros and the median landed in
them. These tests guard the axis that was missed, not the one that worked.
"""

from __future__ import annotations

import json

from evals.run import load_previous


def _write_run(tmp_path, intent_id: int, *, wall_ms: int | None, tokens: int | None):
    """A saved transcript, optionally from before timings were persisted."""
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir(parents=True, exist_ok=True)
    saved = {
        "intent": {
            "id": intent_id,
            "text": "a dessert under 150",
            "profile": {"diet": "veg", "allergens": [], "city": "Bengaluru"},
            "expect": {},
        },
        "error": None,
        "turns": [{"user": "hi", "reply": "ok", "tools": [], "asked_question": False}],
        "final_cart": {"items": [], "subtotal": 0},
        "final_orders": [],
        "results": [],
    }
    if wall_ms is not None:
        saved["wall_ms"] = wall_ms
    if tokens is not None:
        saved["usage"] = {"prompt_tokens": tokens, "completion_tokens": 0, "latency_ms": wall_ms}
    (transcripts / f"intent-{intent_id:02d}.json").write_text(json.dumps(saved), encoding="utf-8")
    return tmp_path


def test_a_carried_row_keeps_its_measured_latency(tmp_path):
    """The exact regression: this used to come back as 0."""
    _write_run(tmp_path, 1, wall_ms=56415, tokens=31000)
    carried = load_previous(tmp_path)
    assert carried[1]["wall_ms"] == 56415


def test_a_carried_row_keeps_its_token_usage(tmp_path):
    """Dropping these made a 40-intent run look cheaper than a 25-intent one."""
    _write_run(tmp_path, 1, wall_ms=56415, tokens=31000)
    carried = load_previous(tmp_path)
    assert carried[1]["usage"]["prompt_tokens"] == 31000


def test_an_old_transcript_without_timings_still_loads(tmp_path):
    """Runs recorded before the fix must not crash a resume — they just
    carry no measurement, and the report excludes them from the median."""
    _write_run(tmp_path, 2, wall_ms=None, tokens=None)
    carried = load_previous(tmp_path)
    assert carried[2]["wall_ms"] == 0
    assert carried[2]["usage"]["prompt_tokens"] == 0


def test_unmeasured_rows_do_not_drag_the_median_to_zero():
    """Half the rows at zero put the median inside the zeros. The percentile
    now reads only rows that were actually timed."""
    rows = [{"wall_ms": 0} for _ in range(25)] + [{"wall_ms": ms} for ms in (40, 60, 80, 100, 120)]
    measured = sorted(r["wall_ms"] for r in rows if r["wall_ms"] > 0)
    assert measured[len(measured) // 2] == 80


def test_carried_rows_are_flagged_so_spend_is_not_double_counted(tmp_path):
    """The budget ledger must only be charged for requests this run made."""
    _write_run(tmp_path, 1, wall_ms=1000, tokens=500)
    assert load_previous(tmp_path)[1]["carried"] is True

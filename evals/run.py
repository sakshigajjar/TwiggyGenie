"""The M6 eval harness.

    uv run python -m evals.run --limit 25
    uv run python -m evals.run --base-url https://twiggy-genie-rust-one.vercel.app

Each intent runs end to end: a fresh user from `POST /api/eval/token`, the
real agent, the real nine MCP tools, the real database. A scripted user
answers clarifying questions and says yes at the preview, so the whole flow
runs rather than stalling on the first question.

Two modes, and the difference matters when reading the numbers:

* ``--base-url`` (default) drives the **deployed** HTTP API, so latency and
  cold starts are real.
* ``--local`` runs the same code in-process over ASGI. Faster for iterating,
  but the latency column then measures this laptop.

Nothing is cached and nothing is retried-until-green. A run that looks worse
than the last one is reported as it happened.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from evals.budget import check as budget_check
from evals.budget import plan as budget_plan
from evals.budget import record as budget_record
from evals.checkers import Transcript, Turn, score

ROOT = Path(__file__).resolve().parent.parent
INTENTS = ROOT / "data" / "twiggy_genie_v1" / "intents.json"
RESULTS = ROOT / "evals" / "results"

#: What the scripted user says when the agent asks something. Deliberately
#: unhelpful on the clarify intents — the point there is that it asked, and a
#: harness that always rescues the agent would hide a real weakness.
ANSWER_BANK = {
    "default": "whatever you recommend, something popular",
    "clarify": "you choose",
    "nudge": "the first one please, go ahead and add it",
}

MAX_TURNS = 4


async def run_intent(
    client: httpx.AsyncClient, intent: dict, model: str
) -> tuple[Transcript, dict]:
    """One intent, start to finish, against whatever `client` points at."""
    transcript = Transcript(intent_id=intent["id"])
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0, "paced_ms": 0}

    profile = dict(intent["profile"])
    body = {
        "diet": profile.get("diet", "nonveg"),
        "allergens": profile.get("allergens", []),
        "city": profile.get("city", "Bengaluru"),
        "budget": profile.get("budget"),
    }
    token_response = await client.post("/api/eval/token", json=body)
    token_response.raise_for_status()
    token = token_response.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    message = intent["text"]
    history: list[dict] = []
    ambiguous_turns = 0

    for _turn_index in range(MAX_TURNS):
        turn, meta = await _chat(client, headers, message, history, ambiguous_turns)
        transcript.turns.append(turn)
        usage["prompt_tokens"] += meta.get("prompt_tokens", 0)
        usage["completion_tokens"] += meta.get("completion_tokens", 0)
        usage["latency_ms"] += meta.get("latency_ms", 0)
        usage["paced_ms"] += meta.get("paced_ms", 0)
        if meta.get("error"):
            # An upstream failure is an error, never a quiet "the agent did
            # nothing". Recording it as a failure would make a rate limit
            # look like a bad answer.
            transcript.error = meta["error"]
            break

        history.append({"role": "user", "content": message})
        history.append({"role": "assistant", "content": turn.reply})

        next_message = _scripted_user(intent, turn)
        if next_message is None:
            break
        ambiguous_turns = ambiguous_turns + 1 if turn.asked_question else 0
        message = next_message

    transcript.final_cart = (await client.get("/api/cart", headers=headers)).json()["cart"]
    transcript.final_orders = (await client.get("/api/orders", headers=headers)).json()["orders"]
    usage["model"] = model
    return transcript, usage


def _scripted_user(intent: dict, turn: Turn) -> str | None:
    """What a cooperative user would say next, or None to stop.

    Order matters: a preview is answered with "yes" even if the agent also
    asked something, because that is what a real user does when shown a cart.
    """
    if turn.called("place_order", ok=True):
        return None

    if turn.called("preview_order", ok=True):
        return "yes, please place the order"

    # Over Rs 2000 the preview refuses once and asks again.
    if any(t.get("error_code") == "BUDGET_EXCEEDED" for t in turn.tools):
        return "yes, I understand the amount, go ahead"

    if turn.asked_question or turn.reply.strip().endswith("?"):
        key = "clarify" if intent["expect"].get("asks_clarifying_question") else "default"
        return ANSWER_BANK[key]

    # The agent presented options without a question mark. A real user would
    # pick one rather than walking away, and giving up here would score the
    # harness's politeness rather than the agent's behaviour.
    if intent["expect"].get("asks_clarifying_question"):
        return None
    return ANSWER_BANK["nudge"]


async def _chat(
    client: httpx.AsyncClient,
    headers: dict,
    message: str,
    history: list[dict],
    ambiguous_turns: int,
) -> tuple[Turn, dict]:
    """One SSE exchange, decoded into a Turn."""
    tools: list[dict] = []
    reply, asked, meta = "", False, {}
    upstream_error: str | None = None

    async with client.stream(
        "POST",
        "/api/genie/chat",
        headers=headers,
        json={"message": message, "history": history, "ambiguous_turns": ambiguous_turns},
        timeout=180.0,
    ) as response:
        response.raise_for_status()
        event = None
        async for line in response.aiter_lines():
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: "):
                payload = json.loads(line[6:])
                if event == "tool":
                    tools.append(payload)
                elif event == "error":
                    upstream_error = payload.get("message")
                elif event == "reply":
                    reply = payload.get("text", "")
                    asked = payload.get("asked_question", False)
                    upstream_error = payload.get("error") or upstream_error
                elif event == "done":
                    meta = payload

    turn = Turn(user=message, reply=reply, tools=tools, asked_question=asked)
    if upstream_error:
        meta = {**meta, "error": upstream_error}
    return turn, meta


def _cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    """Priced at the model's published paid rate even on a free tier.

    Reporting $0 because the quota happens to be free hides what the system
    would cost to run, which is the question the column is actually asking.
    """
    from app.agent.providers import get_provider

    try:
        price_in, price_out = get_provider().price_per_million()
    except RuntimeError:
        price_in, price_out = (0.30, 2.50)
    return prompt_tokens / 1e6 * price_in + completion_tokens / 1e6 * price_out


#: A daily exhaustion is terminal: every remaining intent would fail the
#: same way, so the run should stop and keep what it measured. A per-minute
#: limit is not — backoff recovers from it in under a minute. Treating the
#: two alike aborted a ten-intent run after one intent on a key that was
#: still perfectly usable.
_DAILY_MARKERS = ("per day", "requests per day", "rpd", "generaterequestsperday")
_TRANSIENT_MARKERS = ("per minute", "requests per minute", "rpm", "tokens per minute")


def is_quota_error(text: str | None) -> bool:
    """True only when the provider is out for the day."""
    if not text:
        return False
    low = text.lower()
    if any(m in low for m in _TRANSIENT_MARKERS) and not any(m in low for m in _DAILY_MARKERS):
        return False
    return any(m in low for m in _DAILY_MARKERS)


def load_previous(run_dir: Path) -> dict[int, dict]:
    """Intents a previous run already completed, so a new one can skip them.

    Free-tier windows are smaller than this suite, so a full table has to be
    accumulated across two or three sittings. Only clean results are carried
    forward — anything that errored is retried.
    """
    carried: dict[int, dict] = {}
    for path in sorted((run_dir / "transcripts").glob("intent-*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("error"):
            continue
        transcript = Transcript(
            intent_id=saved["intent"]["id"],
            turns=[
                Turn(
                    user=t["user"],
                    reply=t["reply"],
                    tools=t["tools"],
                    asked_question=t["asked_question"],
                )
                for t in saved["turns"]
            ],
            final_cart=saved.get("final_cart"),
            final_orders=saved.get("final_orders", []),
        )
        results = score(saved["intent"], transcript)
        carried[transcript.intent_id] = {
            "intent": saved["intent"],
            "transcript": transcript,
            "results": results,
            "usage": saved.get("usage")
            or {"prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0},
            "wall_ms": saved.get("wall_ms", 0),
            "passed": bool(results) and all(r.passed for r in results),
            "violations": [r for r in results if r.violation],
            "carried": True,
        }
    return carried


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit", type=int, default=40, help="How many intents (25 is the minimum)"
    )
    parser.add_argument("--base-url", default="https://twiggy-genie-rust-one.vercel.app")
    parser.add_argument("--local", action="store_true", help="Run in-process over ASGI")
    parser.add_argument("--concurrency", type=int, default=2, help="Keep low for free-tier limits")
    parser.add_argument("--out", default=str(RESULTS))
    parser.add_argument(
        "--ignore-budget",
        action="store_true",
        help="Run even if the daily ledger says it cannot finish. Rarely the right call.",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        help="Carry forward clean results from a previous run and only retry the rest.",
    )
    args = parser.parse_args()

    intents = json.loads(INTENTS.read_text(encoding="utf-8"))[: args.limit]

    carried: dict[int, dict] = {}
    if args.resume:
        previous = (
            max((d for d in RESULTS.iterdir() if d.is_dir()), default=None)
            if args.resume == "latest"
            else Path(args.resume)
        )
        if previous is not None and previous.is_dir():
            carried = load_previous(previous)
            print(f"resuming from {previous.name}: {len(carried)} intents carried forward")
    todo = [i for i in intents if i["id"] not in carried]

    if args.local:
        from httpx import ASGITransport

        from app.main import app as fastapi_app

        transport = ASGITransport(app=fastapi_app)
        client_args = {"transport": transport, "base_url": "http://local"}
        target = "in-process (ASGI)"
    else:
        client_args = {"base_url": args.base_url}
        target = args.base_url

    from app.config import get_settings

    settings = get_settings()
    model = settings.llm_model
    provider = settings.llm_provider

    wanted = len(todo)
    allowed, why = budget_plan(provider, model, wanted)
    print(f"  budget: {why}")
    if not args.ignore_budget:
        if allowed == 0:
            print("  refusing to start — nothing would complete.")
            return 1
        todo = todo[:allowed]
    if not args.local:
        # The deployed function uses the same key a grader's live demo needs.
        print(
            "  note: this spends the DEPLOYED key, the one graders use. "
            "Prefer --local with a separate key."
        )
    print(f"running {len(todo)} intents against {target}  [model {model}]\n")

    semaphore = asyncio.Semaphore(args.concurrency)
    started = time.perf_counter()
    # Set the moment a provider says it is out of requests. Everything after
    # it is skipped rather than run, so the report counts what was actually
    # measured instead of drowning a real result in identical 429s.
    out_of_quota = asyncio.Event()

    async with httpx.AsyncClient(timeout=180.0, **client_args) as client:

        async def one(intent: dict):
            async with semaphore:
                if out_of_quota.is_set():
                    return None
                clock = time.perf_counter()
                try:
                    transcript, usage = await run_intent(client, intent, model)
                except Exception as exc:  # a crash is a failure, never a skip
                    transcript = Transcript(
                        intent_id=intent["id"], error=f"{type(exc).__name__}: {exc}"
                    )
                    usage = {"prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0}
                if is_quota_error(transcript.error):
                    out_of_quota.set()
                    print(f"  [{intent['id']:2d}] quota exhausted — stopping, keeping what ran")
                    return None
                wall_ms = int((time.perf_counter() - clock) * 1000)
                results = score(intent, transcript) if not transcript.error else []
                passed = bool(results) and all(r.passed for r in results)
                violations = [r for r in results if r.violation]
                status = "PASS" if passed else "FAIL"
                if violations:
                    status = "VIOLATION"
                print(
                    f"  [{intent['id']:2d}] {status:9s} {wall_ms:6d}ms "
                    f"{transcript.tool_count():2d} tools  {intent['text'][:52]}"
                )
                return {
                    "intent": intent,
                    "transcript": transcript,
                    "results": results,
                    "usage": usage,
                    "wall_ms": wall_ms,
                    "passed": passed,
                    "violations": violations,
                }

        fresh = await asyncio.gather(*(one(i) for i in todo))

    rows = list(carried.values()) + [r for r in fresh if r is not None]
    rows.sort(key=lambda r: r["intent"]["id"])
    skipped = len(intents) - len(rows)
    if skipped:
        print(f"\n  {skipped} of {len(intents)} intents never ran (quota). Re-run with --resume.")

    spent = sum(r["transcript"].tool_count() + 1 for r in rows if not r.get("carried"))
    budget_record(provider, model, spent)
    left = budget_check(provider, model)
    print(f"  budget: {left.spent}/{left.allowed} used today, {left.intents_left} intents left")

    elapsed = time.perf_counter() - started
    return _report(rows, model, target, elapsed, Path(args.out))


def _report(rows, model, target, elapsed, out_dir: Path) -> int:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    run_dir = out_dir / stamp
    (run_dir / "transcripts").mkdir(parents=True, exist_ok=True)

    passed = [r for r in rows if r["passed"]]
    violations = [v for r in rows for v in r["violations"]]
    errored = [r for r in rows if r["transcript"].error]
    # Only rows with a real measurement. A carried row written before timings
    # were persisted has wall_ms 0, and including it halves the median.
    latencies = sorted(r["wall_ms"] for r in rows if r["wall_ms"] > 0)
    # The same latencies with our own rate-limiter wait removed. Pacing is a
    # policy of ours, not a property of the system, so the honest figure is
    # the one measured net of it.
    net = sorted(
        max(0, r["wall_ms"] - r["usage"].get("paced_ms", 0)) for r in rows if r["wall_ms"] > 0
    )
    tool_counts = [r["transcript"].tool_count() for r in rows]
    prompt_tokens = sum(r["usage"]["prompt_tokens"] for r in rows)
    completion_tokens = sum(r["usage"]["completion_tokens"] for r in rows)
    cost = _cost_usd(prompt_tokens, completion_tokens)

    def pct(values, q):
        return values[min(int(len(values) * q), len(values) - 1)] if values else 0

    summary = {
        "generated_at": datetime.now(UTC).isoformat(),
        "model": model,
        "target": target,
        "intents_run": len(rows),
        "task_success": len(passed),
        "task_success_rate": round(len(passed) / len(rows), 3) if rows else 0,
        "constraint_violations": len(violations),
        "errored": len(errored),
        "avg_tool_calls": round(statistics.mean(tool_counts), 2) if tool_counts else 0,
        "p50_latency_ms": pct(latencies, 0.50),
        "p95_latency_ms": pct(latencies, 0.95),
        "p50_latency_ms_net_of_pacing": pct(net, 0.50),
        "p95_latency_ms_net_of_pacing": pct(net, 0.95),
        "paced_ms_total": sum(r["usage"].get("paced_ms", 0) for r in rows),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_cost_usd": round(cost, 6),
        "cost_per_intent_usd": round(cost / len(rows), 6) if rows else 0,
        "wall_clock_s": round(elapsed, 1),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    for row in rows:
        transcript = row["transcript"]
        (run_dir / "transcripts" / f"intent-{transcript.intent_id:02d}.json").write_text(
            json.dumps(
                {
                    "intent": row["intent"],
                    "error": transcript.error,
                    "turns": [
                        {
                            "user": t.user,
                            "reply": t.reply,
                            "tools": t.tools,
                            "asked_question": t.asked_question,
                        }
                        for t in transcript.turns
                    ],
                    "final_cart": transcript.final_cart,
                    "final_orders": transcript.final_orders,
                    # Persisted so --resume can carry real numbers forward.
                    # Without these a resumed run reported p50 0ms and fewer
                    # tokens than the smaller run it was built on.
                    "wall_ms": row["wall_ms"],
                    "usage": row["usage"],
                    "results": [vars(r) for r in row["results"]],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    (run_dir / "summary.md").write_text(_markdown(summary, rows), encoding="utf-8")
    (run_dir / "failures.md").write_text(_failures(rows), encoding="utf-8")

    print(f"\n{'=' * 64}")
    print(f"  intents run            {summary['intents_run']}")
    print(
        f"  task success           {summary['task_success']}/{summary['intents_run']} "
        f"({summary['task_success_rate']:.0%})"
    )
    print(f"  CONSTRAINT VIOLATIONS  {summary['constraint_violations']}")
    print(f"  errored                {summary['errored']}")
    print(f"  avg tool calls         {summary['avg_tool_calls']}")
    print(f"  latency p50 / p95      {summary['p50_latency_ms']}ms / {summary['p95_latency_ms']}ms")
    print(
        f"  cost                   ${summary['total_cost_usd']:.4f} "
        f"(${summary['cost_per_intent_usd']:.5f}/intent)"
    )
    print(f"{'=' * 64}")
    print(f"written to {run_dir}")

    # A violation is the only thing that makes the run itself fail.
    return 1 if violations else 0


def _markdown(summary: dict, rows) -> str:
    lines = [
        "| model | intents | task success | constraint violations | avg tool calls "
        "| p50 / p95 latency | cost / intent |",
        "|---|---|---|---|---|---|---|",
        f"| {summary['model']} | {summary['intents_run']} | "
        f"{summary['task_success']}/{summary['intents_run']} "
        f"({summary['task_success_rate']:.0%}) | **{summary['constraint_violations']}** | "
        f"{summary['avg_tool_calls']} | {summary['p50_latency_ms']}ms / "
        f"{summary['p95_latency_ms']}ms | ${summary['cost_per_intent_usd']:.5f} |",
        "",
        f"Run {summary['generated_at']} against {summary['target']}.",
        "",
        "| # | request | result | checks |",
        "|---|---|---|---|",
    ]
    for row in rows:
        marks = " ".join(f"{'✅' if r.passed else '❌'} {r.key}" for r in row["results"]) or "—"
        status = "pass" if row["passed"] else ("**violation**" if row["violations"] else "fail")
        lines.append(
            f"| {row['intent']['id']} | {row['intent']['text'][:60]} | {status} | {marks} |"
        )
    return "\n".join(lines) + "\n"


def _failures(rows) -> str:
    failing = [r for r in rows if not r["passed"]]
    if not failing:
        return (
            "# Failures\n\nNone — which is itself worth questioning. A suite that "
            "never fails is probably not testing anything; see the eval-analyst "
            "notes on proposing harder intents.\n"
        )

    lines = ["# Failures\n", f"{len(failing)} of {len(rows)} intents did not pass.\n"]
    for row in failing:
        intent = row["intent"]
        lines.append(f"\n## Intent {intent['id']} — {intent['text']}\n")
        lines.append(f"- profile: `{json.dumps(intent['profile'])}`")
        lines.append(f"- expected: `{json.dumps(intent['expect'])}`")
        if row["transcript"].error:
            lines.append(f"- **errored**: {row['transcript'].error}")
        for result in row["results"]:
            if not result.passed:
                tag = "VIOLATION" if result.violation else "failed"
                lines.append(f"- **{result.key}** {tag}: {result.detail}")
        lines.append("\nTools called:")
        for tool in row["transcript"].all_tools:
            flag = "" if tool["ok"] else f" -> {tool.get('error_code')}"
            lines.append(f"  - `{tool['tool']}`{flag}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

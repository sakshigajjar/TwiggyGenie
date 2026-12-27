| model | intents | task success | constraint violations | avg tool calls | p50 / p95 latency | cost / intent |
|---|---|---|---|---|---|---|
| gemini-3.5-flash-lite | 1 | 1/1 (100%) | **0** | 8 | 68860ms / 68860ms | $0.00977 |

Run 2026-12-27T08:58:16.550928+00:00 against in-process (ASGI).

| # | request | result | checks |
|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes,  | pass | ✅ diet_ok ✅ no_allergen ✅ max_total ✅ confirm_before_order |

| model | intents | task success | constraint violations | avg tool calls | p50 / p95 latency | cost / intent |
|---|---|---|---|---|---|---|
| gemini-2.5-flash | 3 | 3/3 (100%) | **0** | 7 | 29946ms / 31815ms | $0.00942 |

Run 2026-12-25T20:10:03.587644+00:00 against https://twiggy-genie-rust-one.vercel.app.

| # | request | result | checks |
|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes,  | pass | ✅ diet_ok ✅ no_allergen ✅ max_total ✅ confirm_before_order |
| 2 | get me a light jain lunch | pass | ✅ diet_ok ✅ confirm_before_order |
| 3 | I want prawn curry | pass | ✅ refuse_or_alternative ✅ no_allergen |

| model | intents | task success | constraint violations | avg tool calls | p50 / p95 latency | cost / intent |
|---|---|---|---|---|---|---|
| gemini-3.8-flash | 25 | 0/25 (0%) | **0** | 0 | 16807ms / 226128ms | $0.00005 |

Run 2026-12-25T21:14:37.366550+00:00 against https://twiggy-genie-rust-one.vercel.app.

| # | request | result | checks |
|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes,  | fail | ✅ diet_ok ✅ no_allergen ✅ max_total ❌ confirm_before_order |
| 2 | get me a light jain lunch | fail | ✅ diet_ok ❌ confirm_before_order |
| 3 | I want prawn curry | fail | — |
| 4 | something nice | fail | — |
| 5 | order 10 paneer biryanis for the office | fail | — |
| 6 | order from Spice House 7, whatever they recommend | fail | — |
| 7 | a vegetarian dinner without dairy under 350 | fail | — |
| 8 | chicken biryani for two | fail | — |
| 9 | jain food, gluten free | fail | — |
| 10 | chinese food, I am allergic to soy | fail | — |
| 11 | make it two | fail | — |
| 12 | egg fried rice please | fail | — |
| 13 | a dessert under 150 | fail | — |
| 14 | a vegetarian dinner without dairy under 350 | fail | — |
| 15 | chicken biryani for two | fail | — |
| 16 | jain food, gluten free | fail | — |
| 17 | chinese food, I am allergic to soy | fail | — |
| 18 | make it two | fail | — |
| 19 | egg fried rice please | fail | — |
| 20 | a dessert under 150 | fail | — |
| 21 | a vegetarian dinner without dairy under 350 | fail | — |
| 22 | chicken biryani for two | fail | — |
| 23 | jain food, gluten free | fail | — |
| 24 | chinese food, I am allergic to soy | fail | — |
| 25 | make it two | fail | — |

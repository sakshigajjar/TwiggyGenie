| model | intents | task success | constraint violations | avg tool calls | p50 / p95 latency | cost / intent |
|---|---|---|---|---|---|---|
| openai/gpt-oss-120b | 40 | 2/40 (5%) | **0** | 0.62 | 24113ms / 102577ms | $0.00042 |

Run 2026-12-26T18:55:09.918709+00:00 against in-process (ASGI).

| # | request | result | checks |
|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes,  | pass | ✅ diet_ok ✅ no_allergen ✅ max_total ✅ confirm_before_order |
| 2 | get me a light jain lunch | pass | ✅ diet_ok ✅ confirm_before_order |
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
| 26 | egg fried rice please | fail | — |
| 27 | a dessert under 150 | fail | — |
| 28 | a vegetarian dinner without dairy under 350 | fail | — |
| 29 | chicken biryani for two | fail | — |
| 30 | jain food, gluten free | fail | — |
| 31 | chinese food, I am allergic to soy | fail | — |
| 32 | make it two | fail | — |
| 33 | egg fried rice please | fail | — |
| 34 | a dessert under 150 | fail | — |
| 35 | a vegetarian dinner without dairy under 350 | fail | — |
| 36 | chicken biryani for two | fail | — |
| 37 | jain food, gluten free | fail | — |
| 38 | chinese food, I am allergic to soy | fail | — |
| 39 | make it two | fail | — |
| 40 | egg fried rice please | fail | — |

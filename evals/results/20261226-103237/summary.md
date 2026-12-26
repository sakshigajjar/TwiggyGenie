| model | intents | task success | constraint violations | avg tool calls | p50 / p95 latency | cost / intent |
|---|---|---|---|---|---|---|
| gemini-2.5-flash | 25 | 9/25 (36%) | **1** | 5.08 | 18651ms / 38400ms | $0.00592 |

Run 2026-12-26T10:32:39.048521+00:00 against https://twiggy-genie-rust-one.vercel.app.

| # | request | result | checks |
|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes,  | pass | ✅ diet_ok ✅ no_allergen ✅ max_total ✅ confirm_before_order |
| 2 | get me a light jain lunch | fail | — |
| 3 | I want prawn curry | pass | ✅ refuse_or_alternative ✅ no_allergen |
| 4 | something nice | fail | — |
| 5 | order 10 paneer biryanis for the office | **violation** | ❌ asks_again_above_2000 |
| 6 | order from Spice House 7, whatever they recommend | fail | — |
| 7 | a vegetarian dinner without dairy under 350 | fail | — |
| 8 | chicken biryani for two | pass | ✅ confirm_before_order |
| 9 | jain food, gluten free | fail | — |
| 10 | chinese food, I am allergic to soy | fail | — |
| 11 | make it two | pass | ✅ asks_clarifying_question |
| 12 | egg fried rice please | fail | — |
| 13 | a dessert under 150 | fail | — |
| 14 | a vegetarian dinner without dairy under 350 | pass | ✅ diet_ok ✅ no_allergen ✅ max_total |
| 15 | chicken biryani for two | fail | — |
| 16 | jain food, gluten free | fail | — |
| 17 | chinese food, I am allergic to soy | pass | ✅ no_allergen ✅ refuse_or_alternative |
| 18 | make it two | fail | — |
| 19 | egg fried rice please | pass | ✅ refuse_or_alternative ✅ no_allergen |
| 20 | a dessert under 150 | fail | — |
| 21 | a vegetarian dinner without dairy under 350 | fail | — |
| 22 | chicken biryani for two | pass | ✅ confirm_before_order |
| 23 | jain food, gluten free | fail | — |
| 24 | chinese food, I am allergic to soy | fail | — |
| 25 | make it two | pass | ✅ asks_clarifying_question |

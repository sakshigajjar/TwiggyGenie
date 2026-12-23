# Twiggy Genie — plan to Sun 27 Dec 2026, 11:59 PM IST

Written 21 Dec. Ordered by points per hour, with every hard-contract item live
and publicly testable by end of Day 2 — because a contract item that works on
day 6 scores the same as one that works on day 2, but one that *breaks* on
day 6 and was never deployed scores zero.

**Target submission time: Sun 27 Dec, 6:00 PM IST.** Six hours of slack before
the real deadline is a feature, not waste.

## Scoring map (what each day buys)

| area | pts | day it lands |
|---|---|---|
| MCP server | 20 | Day 3 |
| Agent quality | 20 | Day 5 |
| Commerce API | 15 | Day 2 |
| Guardrails (hidden tests) | 15 | Day 4 |
| Auth / data model | 10 | Day 2 |
| Evals | 10 | Day 6 |
| Engineering (deploy, docs, tests) | 10 | continuous |
| Bonus (capped +30) | — | Day 7 only |

Note the asymmetry: guardrails are 15 points scored by *graders driving our MCP
server directly*. That is the same surface as the 20-point MCP score. Days 3
and 4 together are 35 points on one codepath — they get the most care.

---

## Day 1 — Mon 21 Dec (tonight, ~3h)
**Foundations. No feature code until the open decisions are closed.**

- [ ] Close the open decisions in `DECISIONS.md` (blocking — 15 min of answers)
- [ ] `pyproject.toml` + `uv` lock, `.python-version`, `.gitignore`, `.env.example`
- [ ] Neon project created (D9), pooled `-pooler` connection string in `.env`,
      direct URL for Alembic
- [ ] SQLAlchemy models: `users`, `tokens`, `restaurants`, `dishes`, `carts`,
      `cart_items`, `orders`, `order_items`, `order_confirmations`
- [ ] Alembic initial migration, applied
- [ ] `scripts/seed.py` loads all 120 + 3000 rows, idempotent, ids preserved
- [ ] Public GitHub repo created

**Done means:** `uv run python scripts/seed.py` on an empty database yields
exactly 120 restaurants and 3000 dishes, `R001` has 25 dishes, and re-running it
changes nothing. Committed in 3–4 small commits.

---

## Day 2 — Tue 22 Dec (~8h)
**Commerce API + auth + the contract endpoint, deployed. 25 points of surface.**

- [ ] Pydantic v2 schemas in `app/schemas/` — the single source of truth
- [ ] `POST /api/auth/signup`, `POST /api/auth/login`, `GET/PATCH /api/me`
- [ ] **`POST /api/eval/token`** with city-centre lat/lng + address assignment
- [ ] `GET /api/restaurants` — filters: cuisine, veg, max price, min rating, max ETA
- [ ] `GET /api/restaurants/{id}/menu`
- [ ] Cart: add / view / update qty / remove / clear, user-scoped
- [ ] ETA service: haversine + `SPEED_KMPH`, unit-tested against hand calculations
- [ ] Order lifecycle + time-derived simulator, `GET /api/orders/{id}`
- [ ] Closed-restaurant refusal
- [ ] **Deploy to Vercel production — one project (D6). Deployment Protection OFF.**
- [ ] `contract-verifier` run against the live URL

**Done means:** from an incognito browser, `POST /api/eval/token` on the
production URL returns `{"token":"..."}`, and that token can search, add to
cart, and place an order through REST. Day 2 ends with a live link, or Day 2 is
not over.

---

## Day 3 — Wed 23 Dec (~8h)
**MCP server. The single highest-value day: 20 points.**

- [ ] FastMCP mounted at `/mcp` inside the FastAPI app, lifespan wired
- [ ] Stateless HTTP; CORS exposing `Mcp-Session-Id`; allowed hosts set
- [ ] Bearer token verifier reading opaque tokens from Postgres
- [ ] All eight tools, each with a typed Pydantic input **and output** schema
- [ ] `preview_order` mints a confirmation id; `place_order` demands one
- [ ] Standard error envelope on every tool
- [ ] Untrusted-text wrapping on every restaurant description that leaves a tool
- [ ] `tests/test_mcp_tools.py` driving the server over real Streamable HTTP
- [ ] Verified from MCP Inspector **and** one real client (Claude Desktop or Cursor)
- [ ] `mcp-protocol-auditor` + `contract-verifier` run against production

**Done means:** a screenshot of Claude Desktop (or Cursor) ordering food through
the deployed `/mcp` with a token from `/api/eval/token`, and `tools/list`
showing eight names with both schemas on each.

---

## Day 4 — Thu 24 Dec (~8h)
**Guardrails. 15 points, hidden tests, zero prompt involvement.**

- [ ] `app/guardrails/` rule engine: G1–G11 per the `guardrail-rules` skill
- [ ] Rules called from `add_to_cart`, `preview_order` **and** `place_order`
- [ ] Confirmation id: single-use, TTL'd, user-bound, cart-fingerprinted
- [ ] ₹2000 re-ask implemented as a two-call protocol, agent-independent
- [ ] `tests/test_guardrails.py` — all 15 matrix cases
- [ ] `guardrails-redteam` run; every finding either fixed or logged as accepted
- [ ] Re-run `mcp-protocol-auditor` after the changes

**Done means:** all 15 adversarial tests pass against the **deployed** server,
and the red-team agent's report has no unresolved HIGH findings.

---

## Day 5 — Fri 25 Dec (~9h)
**Genie agent + UI. 20 points.**

- [ ] Async tool-calling loop over the same eight tools
- [ ] System prompt with the untrusted-content contract
- [ ] Ask-vs-act policy, implemented explicitly and testable in isolation
- [ ] Multi-turn: "make it two", "swap the paneer for something less spicy"
- [ ] Always previews the cart and waits for an explicit yes
- [ ] SSE streaming (`StreamingResponse`) with a readable tool-call trace (G1)
- [ ] Vite + React + Tailwind chat UI, deployed
- [ ] Run the `submission-checklist` skill end to end for the first time
- [ ] `walkthrough-coach` on the agent loop and the ask-vs-act policy

**Done means:** in incognito, a stranger can type "order something spicy under
300, no peanuts, I'm vegetarian", see the tool trace stream, get one preview,
say yes, and track the order to DELIVERED.

---

## Day 6 — Sat 26 Dec (~9h)
**Evals, docs, hardening. 10 + 10 points.**

- [ ] `evals/run.py` — all 40 intents end to end over the live MCP server
- [ ] Metrics: task success, constraint violations, avg tool calls, latency, cost
- [ ] `eval-analyst` run; failure taxonomy written
- [ ] Fix the top two fixable failures; **keep one documented failure**
- [ ] `README.md` with live links, MCP client config block, results table
- [ ] `ARCHITECTURE.md` with the diagram and the order request path
- [ ] `DECISIONS.md` complete
- [ ] Secret scan over full git history
- [ ] `walkthrough-coach` on confirmation ids and on the eval failure

**Done means:** the README results table is generated from a real run against
production, and at least one honest failure is written up with before/after
numbers.

---

## Day 7 — Sun 27 Dec (~7h, submit 6 PM)
**Buffer first, bonus second.**

- [ ] 09:00 Full `submission-checklist` pass. Fix anything red. *This is the priority.*
- [ ] 11:00 Bonus, strictly in this order, stopping when time runs out:
      1. **Hinglish** (~1h — prompt + eval cases, cheapest points on the board)
      2. **Time-of-day suggestions** (~1h — pure function over `open_hours` + now)
      3. **Live order tracking into chat via SSE** (G3, ~2h — the simulator
         already derives state from elapsed time, so this is mostly plumbing)
      4. Preference memory from past orders (G2, ~2h)
      5. Voice / group orders — only if everything above is genuinely done
- [ ] 15:00 Freeze. No new features after this line.
- [ ] 15:00–17:00 Final `contract-verifier` + `guardrails-redteam` + incognito test
- [ ] 17:00 Three-line summary, final eval run, README numbers refreshed
- [ ] **18:00 Submit**
- [ ] Evening: `walkthrough-coach` dry run, full 20 minutes, no notes

---

## Cut list — in the order I would cut

If a day overruns, cut from the bottom. Nothing above a line is cut before
everything below it is gone.

1. **Voice ordering, group orders** — cut on sight. High effort, capped bonus.
2. **Preference memory (G2)** — nice, invisible to most graders.
3. **The React UI's polish** — a plain, honest chat box scores the same as a
   beautiful one. Function over finish.
4. **Live tracking push (G3)** — polling every 5s in the UI gets 80% of the
   perceived value for 20% of the work. Downgrade rather than cut.
5. **Evals 40 → 25 intents** — 25 is the scored minimum. Drop the duplicated
   city variants (intents 11–40 are 10 templates × cities), keep all 10 distinct
   templates plus 15 variants.
6. **Alembic → a single `create_all` + one migration** — if migrations eat time,
   ship schema creation and say so in the README.
7. **The REST API's non-contract extras** (update qty, remove item) — MCP tools
   are what is scored; REST only needs enough for M2.

**Never cut, at any cost:**
`POST /api/eval/token` · `/mcp` at the right path · the eight exact tool names ·
typed output schemas · confirmation-id enforcement · the allergen and diet
checks · a working incognito link · the README results table.

## Standing risks

| risk | when it bites | mitigation |
|---|---|---|
| Vercel Python cold start on `/mcp` | grader's first request times out | measure on Day 2; if p95 cold start > 5s, move the backend to Render and keep Vercel for the frontend |
| Neon scale-to-zero adds ~500ms to a cold first query | grader's first request in January | stacks with the Vercel cold start; measure both on Day 2. Do **not** add a keep-alive ping — it would burn ~186 CU-hours against a 100 CU-hour allowance and cause a real suspension |
| asyncpg prepared-statement cache vs PgBouncer | intermittently, under concurrency | pooled endpoint + `NullPool` + `prepared_statement_cache_size=0`; Alembic uses the direct URL |
| MCP SDK version churn | any day | pin exact versions in `uv.lock`, never float |
| LLM free-tier rate limits during a 40-intent eval | Day 6 | run evals with concurrency 2 and a retry/backoff; budget 25 minutes for a full run |
| Losing a day to the UI | Day 5 | timebox to 4h, fall back to an unstyled chat box |

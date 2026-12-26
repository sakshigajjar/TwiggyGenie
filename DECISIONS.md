# Decisions

My architecture decisions for Twiggy Genie, with the alternatives I turned down
and why. Written as I go, so the walkthrough has a paper trail.

---

## D0 — Stack (set by the brief, recorded for completeness)

Python 3.12 + FastAPI + Pydantic v2 on Vercel; Postgres via async SQLAlchemy 2.0
+ Alembic; MCP over Streamable HTTP mounted at `/mcp`; agent as an async
tool-calling loop with SSE; Vite + React + Tailwind frontend.

**Why I'm comfortable with it:** one language across the API, the MCP server and
the agent means one set of Pydantic models and nothing to keep in sync. That is
the whole reason the shared-schema rule in `CLAUDE.md` is enforceable.

**What I'm accepting:** Vercel's Python runtime is serverless, so cold starts and
per-request database connections are real costs. Logged as a standing risk in
`PLAN.md` with Render as the escape hatch.

---

## D1 — MCP SDK: standalone `fastmcp` v4

**Decided 22 Dec: A — `fastmcp>=4,<5` (currently 4.2.10).**

The brief said "official Python MCP SDK (`mcp` / `FastMCP`)", but those are now
two different packages. On 28 Jul 2026 the official SDK shipped v2.0 and renamed
`mcp.server.fastmcp.FastMCP` to `mcp.server.mcpserver.MCPServer`, with no
deprecation shim. The standalone `fastmcp` package is a separate project, and it
is what Vercel's own FastAPI + MCP guide uses.

**Why A.** Twenty points ride on this working on a serverless host, and A is the
only option with a vendor-tested deployment recipe:
`mcp.http_app(path="/mcp", stateless_http=True, json_response=True)` mounted
into FastAPI with `mcp_app.lifespan`. It also gives me the two things the
contract needs for free — a `TokenVerifier` base class that accepts plain opaque
bearer tokens with no OAuth discovery endpoints, and automatic `outputSchema`
generation from a Pydantic return annotation.

**Rejected — B, official `mcp` v2 (`MCPServer`).** Unambiguously "official" and
closest to the spec, but the docs are thin on ASGI mounting, the stateless flag
moved onto `run()` which is the wrong shape for a mounted app, and the auth
story is less worked out. Vercel does not document this path. I'm not spending
Day 3 reverse-engineering a transport.

**Rejected — C, support both.** Two transports is two bugs.

**The "official vs third-party" worry turned out to be moot.** Resolving the
lock shows `fastmcp` 4.2.10 depends on `fastmcp-slim[client,server]`, which
depends on the official SDK, `mcp` 2.4.0:

```
mcp v2.4.0
└── fastmcp-slim v4.2.10 (extras: client, server)
    └── fastmcp[client, server] v4.2.10
```

So choosing A does not mean *not* using the official SDK — it means using the
official SDK through the high-level wrapper that Vercel tests against. The
protocol on the wire is the official implementation either way, and the wire is
what graders test. That goes in the README.

**Verified against the installed package, not the docs** (`uv run python` +
`inspect.signature`):
`FastMCP.http_app(path, stateless_http, json_response, transport,
allowed_hosts, allowed_origins, auth, ...)` — so allowed-hosts and CORS origins
are first-class arguments, not middleware I have to hand-roll.
`fastmcp.server.auth.TokenVerifier.verify_token(token) -> AccessToken | None`
exists, and `fastmcp.server.dependencies` exports `get_http_request`,
`get_http_headers` and `get_access_token` for reading the caller inside a tool.

**What I'm accepting:** a wrapper on the critical path. Mitigated by pinning
exact versions in `uv.lock` and never floating them.

## D2 — Auth tokens: opaque, stored as a SHA-256 hash

**Decided 22 Dec: A — random opaque token, only its SHA-256 hash in Postgres.**

`POST /api/eval/token` generates 32 bytes from `secrets.token_urlsafe`, returns
the token once in the response body, and stores **only `sha256(token)`** in the
`tokens` table alongside `user_id` and `created_at`. Verification hashes the
incoming bearer value and looks up by hash.

**Why A.** Revocation is a DELETE. The token is opaque, so there is nothing in
it to tamper with. And hashing at rest means a leaked database dump — or a
screenshot of a table during the walkthrough — doesn't hand over live
credentials. It is the same reason you don't store passwords in plaintext, and
it costs one `hashlib` call.

**Rejected — B, signed JWT.** Stateless and no lookup, but it can't be revoked,
a leaked signing key is total compromise, and the saving is imaginary: every
tool call hits Postgres for the user's cart anyway, so the token lookup rides
along on a connection I already have open.

**What I'm accepting:** one indexed SELECT per MCP call, and the token is
unrecoverable if lost — the user calls `/api/eval/token` again.

## D3 — `confirmation_id`: a row, consumed atomically

**Decided 22 Dec: A — `order_confirmations` table.**

This is the one the walkthrough will dig into, so it gets the most detail.

```
order_confirmations
  id                          uuid primary key      -- the confirmation_id
  user_id                     fk -> users
  cart_fingerprint            char(64)              -- sha256
  subtotal                    int                   -- whole rupees
  requires_high_value_confirm boolean
  expires_at                  timestamptz           -- created_at + 5 minutes
  consumed_at                 timestamptz null
  created_at                  timestamptz
```

- **TTL 5 minutes.** Long enough for a human conversation, short enough that a
  leaked id is worthless by the time anyone finds it.
- **Fingerprint** = SHA-256 over the sorted `(dish_id, quantity)` pairs plus the
  restaurant id and the subtotal. If the cart changed at all since the preview,
  the hash changes and `place_order` refuses — that's G10.
- **Single use is enforced by the database, not by application logic:**
  ```sql
  UPDATE order_confirmations
     SET consumed_at = now()
   WHERE id = :cid AND user_id = :uid AND consumed_at IS NULL AND expires_at > now()
  RETURNING id, cart_fingerprint, subtotal, requires_high_value_confirm;
  ```
  Zero rows returned means refuse. One statement decides valid, unexpired,
  unconsumed and belongs-to-caller, and it is atomic, so two concurrent
  `place_order` calls with the same id cannot both win. This matters on
  serverless, where those two calls are genuinely on different machines.
- **`requires_high_value_confirm`** is set at preview time when the subtotal
  exceeds ₹2000. It travels on the row rather than in the conversation, so the
  ₹2000 re-ask survives a caller that never reads our prompt — which is exactly
  the hidden-test scenario.

**Why A.** Every property being tested — reuse, replay after mutation,
cross-user, expiry — becomes a column and a WHERE clause. I can point at one SQL
statement and say "that is the guarantee."

**Rejected — B, signed HMAC token encoding the cart hash.** No table needed, but
there is nowhere to record that it was consumed, so reuse is unstoppable. Reuse
is explicitly on the test matrix. This option fails the requirement by
construction.

**Rejected — C, store the confirmation on the cart row.** Fewest tables, but it
allows only one live preview per cart and leaves no audit trail of refused
attempts. I want the refused attempts — they're evidence the guardrail works.

**What I'm accepting:** one more table, and expired rows accumulate. A cleanup
is not worth writing before 27 Dec; I'll note it as a known limitation.

## D4 — "Closed": `is_open` is the gate, `open_hours` is metadata

**Decided 22 Dec: C.**

The data gives both fields and they disagree: 12 restaurants have `open_hours`
`18:00-02:00` but `is_open: true` regardless of the clock.

So: **`is_open == false` is the single hard gate** on `add_to_cart`,
`preview_order` and `place_order`. `open_hours` is returned as metadata on every
restaurant, and may act as a weak tie-breaker in search ranking — never as a
filter, so it can never hide a result.

**Why C.** The dataset README says exactly one thing about ordering:
"restaurants with `is_open: false` must not take orders." That sentence is the
contract. A hidden test that runs at 3 PM IST and expects a `18:00-02:00`
restaurant to be orderable would fail under a time-based gate, and I'd lose
points to a rule nobody asked for. Deterministic at any hour is worth more than
clever.

**Rejected — A, `is_open AND within(open_hours, now IST)`.** Honours both fields
and the midnight-wrap handling is a nice thing to demo, but it makes 12
restaurants disappear for most of the day and gambles hidden-test points on what
time the grader runs.

**Rejected — B, `is_open` only, ignore `open_hours` entirely.** Safe, but throws
away a field that is obviously there to be used, and surfacing it costs nothing.

**What I'm accepting:** the midnight-wrap logic still gets written and
unit-tested (it drives the displayed "open until" string), it just doesn't gate
ordering. The 9 `is_open: false` restaurants — R013, R026, R039, R052, R065,
R078, R091, R104, R117 — are the ones that refuse.

## D6 — Deployment topology: one Vercel project

**Decided 22 Dec: B — a single Vercel project. FastAPI serves the built React
app alongside the API and `/mcp`.**

Vercel runs a FastAPI app as one function handling every path, so `/mcp`,
`/api/...` and the Genie UI all live behind one deployment and one URL. The
frontend is promoted to the CDN at build time via
`app.frontend("/", directory="frontend/dist")`.

**Why B.** One URL is one thing that can be down, one thing to keep alive until
31 Jan, and one thing to paste into a submission form. It also removes CORS
between the Genie UI and the API entirely, because they share an origin — and
browser CORS failures are the classic way a demo dies in front of an audience.

**Rejected — A, two projects (backend + frontend).** Cleaner separation, and
frontend redeploys wouldn't touch `/mcp`. But it doubles the things that must
stay up and be un-protected in incognito, and it puts a CORS config between my
UI and my API for no benefit a grader can see.

**What I'm accepting:** the React build is coupled to the Python deploy, so a
broken frontend build blocks an API deploy. Mitigated by keeping the UI
trivial — it's a chat box — and by the fact that `/mcp` and `/api` are what
carry the points. Note that Vercel keeps static files in the function rather
than on the CDN when top-level middleware is present, so I'll avoid adding
global FastAPI middleware unless there's a reason.

## D9 — Database host: Neon

**Decided 22 Dec: Neon, free plan, pooled endpoint.**

The brief allowed Neon or Supabase. The deciding factor is what happens when
nobody touches the project, because the live link has to work in incognito on
an unknown day before 31 Jan.

**Supabase free pauses a project after 7 days of low activity, and resuming it
needs a manual click in the dashboard.** Submission is 27 Dec; a grader could
open the link on 8 Jan after a quiet week, find it dead, and I'd never know.
That is a direct hit on the 50% that is the live product, caused by doing
nothing wrong.

**Neon never pauses projects for inactivity on any plan.** Compute scales to
zero after 5 minutes idle and resumes automatically in a few hundred
milliseconds on the next query. No intervention. The only suspend risk is
burning the 100 CU-hours/month allowance, which a demo project won't approach.

Supabase's real advantage is bundled auth and storage — and I use neither. I'm
issuing my own opaque tokens (D2) and storing no files. So it would be paying a
pause risk for features that aren't in the design.

**Connection setup:** the pooled endpoint (hostname contains `-pooler`,
PgBouncer in transaction mode) with `NullPool` and
`prepared_statement_cache_size=0`. PgBouncer in transaction mode cannot handle
asyncpg's prepared-statement cache, and the failure mode is an intermittent
`DuplicatePreparedStatementError` under concurrency — exactly the kind of bug
that only shows up when a grader is watching. Alembic uses the direct
(non-pooled) URL.

**What I'm accepting:** Neon's ~500ms resume stacks on Vercel's Python cold
start for a grader's first request. Measured on Day 2. I am deliberately *not*
adding a keep-alive ping: holding compute warm would cost roughly 186 CU-hours
a month against a 100 CU-hour allowance, which causes the very suspension it
was meant to prevent.

---

## D5 / D16 — ETA: 18 km/h plus a 5-minute handoff

**Decided 24 Dec.** D5 is superseded by D16, which came out of the comparison
with the external tech spec.

```
travel_min  = round(haversine_km / 18.0 * 60) + 5
eta_minutes = max(prep_minutes across cart items) + travel_min
```

**Why.** 18 km/h is a more honest Indian-city average than the 22 I first
proposed, and the 5-minute handoff is real: a rider waits at the counter and
then finds the door. An independent spec for this brief landed on the same
numbers, which is decent evidence they read as plausible rather than tuned.

**What it costs, stated plainly.** Travel becomes 10-46 min (median 26) and
total ETA 20-76 min (median 44). Intent #1 asks for delivery inside 30 minutes
in Bengaluru, and the qualifying set drops from 8 dishes at 22 km/h to **2** at
18+5. It is still satisfiable, but it is now the likeliest eval failure, and I
would rather report that honestly than tune a physical constant until a test
goes green.

**Rejected:** keeping 22 km/h with no handoff. Easier on the evals, less
defensible out loud.

## D10 — Order lifecycle: lazy materialisation

**Decided 24 Dec: option D.**

No scheduler exists, and that is forced rather than chosen: `pg_cron` runs on
Neon only while the compute is awake and the Free plan cannot disable
scale-to-zero, while Vercel Schedules fire at most every 15 minutes on Hobby.
Neither can drive a five-state lifecycle.

So status is a pure function of elapsed time, and reads materialise it:

```
order_events(order_id, status, occurred_at, recorded_at)
PRIMARY KEY (order_id, status)
```

`status_at(order, now)` computes which transitions should already have
happened; `track_order` inserts any that are missing, with their **exact
derived `occurred_at`** rather than the observation time, via
`ON CONFLICT DO NOTHING`. Current status is the latest event, or `CANCELLED`
when `cancelled_at` is set.

**Why this over the alternatives.** A cron job can only ever record "I noticed
this at 10:31"; this records "this happened at 10:27", because the timestamp is
computed. It is self-healing — a gap in reads cannot desync anything, since the
next read backfills. And it gives G3 live tracking a real event stream for free.

**Rejected — a plain derived function with no table (option A):** simplest, but
no audit trail and nothing queryable. **Rejected — a SQL view (option E):** ten
lines and genuinely tempting, but thresholds move into a migration and a
fake-clock test gets harder. **Rejected — pg_cron / Vercel Schedules:** broken
on our free tiers, as above.

Stage durations, divided by `SIM_SPEED`:
`PLACED → ACCEPTED` 30s · `→ PREPARING` 45s · `→ OUT_FOR_DELIVERY`
max prep_minutes · `→ DELIVERED` travel_min.

**Accepted cost:** a read performs a write. The primary key makes it
idempotent, and concurrent `track_order` calls cannot double-insert.

## D11 — A ninth tool: `remove_from_cart`, and `add_to_cart(mode)`

**Decided 24 Dec: yes.**

M4 names "swap the paneer for something less spicy" as a requirement, and our
eight tools had no way to remove anything — so that requirement was
unimplementable. The contract fixes the *names* of eight tools that must exist;
it does not forbid a ninth.

`add_to_cart` also gains `mode: "add" | "set"`. "Make it two" means set the
quantity to two, not add two more. Without that, the single most-repeated
multi-turn phrase in the intents is ambiguous.

**Accepted cost:** `tools/list` returns nine names. The contract test asserts
the eight required ones are present and correctly spelled, not that the list is
exactly eight.

## D12 — `SIM_SPEED`, default 60

**Decided 24 Dec.** One simulated minute per real second, so a full order
reaches DELIVERED in about 90 seconds. `SIM_SPEED=1` gives real time.

Nobody is going to watch a 44-minute delivery during a demo or a 40-intent eval
run. Putting the compression in an env var rather than in the stage constants
keeps it visible and honest — the lifecycle is real, the clock is scaled.

## D13 — Eval tokens last 7 days

**Decided 24 Dec.**

Submission is 27 Dec and the link has to work until 31 Jan. A token that
expires in 24 hours would return 401 during grading, which looks exactly like a
broken MCP server. Seven days plus per-IP rate limiting on the endpoint.

## D14 — Cancel allowed in PLACED and ACCEPTED only

**Decided 24 Dec.** Tightened from my original PLACED/ACCEPTED/PREPARING.

Once a kitchen has started cooking, a real delivery app stops letting you
cancel. Refusing earlier is the more defensible behaviour and gives
`NOT_CANCELLABLE` a reason I can say out loud. The response names the current
status so the caller understands why.

## D15 — Confirmation TTL stays at 5 minutes

**Decided 24 Dec.** The external spec uses 10; I am keeping 5.

Five minutes is long enough for a human conversation and halves the window in
which a leaked or replayed id is worth anything. Nothing in the intents needs
longer. When a "yes" arrives against an expired confirmation, the correct
behaviour is to re-preview and ask again — never to silently extend.

## D17 — Delivery fee: charged, but outside the budget checks

**Decided 24 Dec.** Fee kept, budget checks run on the **subtotal**.

```
delivery_fee = 0 if subtotal >= 499 else round(20 + 8 * distance_km)
total        = subtotal + delivery_fee
```

**Why budget checks use the subtotal, against the obvious reading.** I measured
it. The median distance from a city centre is 6.4 km, so the fee is ₹71 on
anything under ₹499. Counting that toward `max_total` makes "a dessert under
₹150" — intents 13, 20, 27 and 34 — return **zero** qualifying dishes in every
city, down from 36 in Bengaluru and 22 in Delhi. Four intents would fail by
construction, because of a fee the brief never asked for.

So the fee is computed, stored on the order and shown in `view_cart` and
`preview_order`, and the ₹2000 ceiling and every `max_total` compare against
the subtotal. The breakdown is always visible, so nothing is hidden.

**Rejected — no fee at all.** Simpler, and it makes the question disappear, but
a delivery app with no delivery fee is less complete. **Rejected — fee inside
the budget check.** The conservative-sounding option that silently fails 10% of
the eval set.

---

## D7 — Ask vs act: prompt phrases it, code enforces it

**Decided 26 Dec: C, with a two-strike escalation.**

M4 requires "asks ONE clarifying question when ambiguous", and six of the 40
intents score on it. Leaving that to the model's mood would be gambling six
points, so:

- **`needs_clarification(turn, cart, history)`** is a pure function in
  `app/agent/policy.py`. No LLM, unit-testable, and it is the thing I can
  point at in the walkthrough.
- When it fires, the loop **refuses to dispatch any mutating tool** that turn.
  The model cannot barrel ahead even if it wants to.
- A per-turn counter caps it at **exactly one** question. Not "usually one".

The prompt still writes the question, because a model phrases "two of what —
your cart is empty" far better than a template, and the question the user
reads should sound like a person. The code only guarantees that a question
was asked and that nothing was mutated first.

**Rejected — A, a pure code gate.** Fully deterministic, but it asks in cases
where a human would just get on with it, and template questions read badly.

**Rejected — B, prompt only.** Unverifiable. The eval checker needs to assert
"turn 1 ended in a question with zero cart mutations", and that has to be a
fact about what ran, not an impression of the text.

### What happens when the answer is still ambiguous

"ONE clarifying question" means **one per turn, not one per conversation** —
it is a rule against interrogating, not a budget for the session. But left
there it loops: vague, ask, vague, ask. So a second counter escalates.

| turn | state | behaviour |
|---|---|---|
| 1 | ambiguous | ask exactly one question, mutate nothing |
| 2 | still ambiguous | **stop asking.** Take the most likely reading, say what was assumed, `preview_order`, show the cart |
| 3+ | user declines or is still vague | offer at most three concrete options as a closed question |

Turn 2 converts an open question into a **proposal**. "Two of what?" followed
by "the usual" becomes "I'll assume the Mysore Masala Dosa — Rs 686 for two,
24 minutes. Shall I place it?" A yes/no is much easier to answer than an open
question, and it makes progress instead of stalling.

**Guessing is safe here, and that is the whole argument.** A wrong assumption
at turn 2 cannot do damage, because the guardrails already bound it: it cannot
break the diet or allergens (G1/G2), cannot exceed Rs 2000 without a second
confirmation (G3), cannot order from a closed restaurant (G5), and **cannot
place an order at all** without a `preview_order` and an explicit yes. The
worst case is a cart the user declines. The confirmation gate is what makes
"act on your best interpretation" acceptable rather than reckless.

### Under-specified is not the same as over-constrained

If nothing satisfies the request — jain, gluten-free, under Rs 150, in a city
with no match — that is not a clarifying question, it is
`refuse_or_alternative`, which 11 of the 40 intents score on. Asking "what
would you like instead?" wastes a turn when the honest answer is "nothing fits
under Rs 150; the cheapest jain gluten-free dish is Rs 180, want that?" So
the gate distinguishes the two and only asks in the first case.

## D18 — Group orders: the host's profile governs the whole cart

**Decided 26 Dec.** A shared link is a cart-level capability. Holding it lets
you *view* and *add*; it never lets you preview, place or cancel.

The interesting question isn't how to share a cart, it's **whose rules apply
to a dish a friend adds**. My answer is the host's, every time, because the
food arrives at the host's address on the host's account and against the
host's allergies. `POST /api/group/{code}/items` calls exactly the same
`cart_service.add_to_cart` the host's own route calls, with the host's `User`
row — so a guest gets no privilege the host wouldn't have. A link that let a
friend drop peanuts into a peanut-allergic host's cart would be a nice feature
and a real hazard, and it is the one way this feature could have made the
product less safe than it was before.

Two consequences worth naming in the walkthrough:

- `GET /api/group/{code}/menu` is `safe_only=True`. A guest has no profile of
  their own, so showing them dishes that would bounce on submit would be worse
  UX *and* would leak that the host avoids peanuts. The filter is the courtesy;
  the refusal inside `add_to_cart` is the guarantee, and it still fires for
  anyone who POSTs a dish id by hand.
- `place_order` closes any open share on the cart. A link pasted into a group
  chat outlives the meal, and a friend tapping it tomorrow must not land in
  next week's cart.

**Rejected — give each guest their own token.** Then every guest has a diet
and allergen set, and the cart has to satisfy the union of five profiles. It
is the "correct" model and it is a different product: more schema, more edge
cases, and a worse answer to "whose allergy wins" than simply saying the
host's. Not worth it for a bonus feature.

**Rejected — unauthenticated add with no guardrails.** Faster to write, and it
would have handed a grader a one-line allergen bypass: share a link, post the
dish id, done. The whole point of this project is that the guardrails sit in
the service layer, so a new surface inherits them rather than skipping them.

---

## D19 — Weather suggestions: live Open-Meteo, and never load-bearing

**Decided 26 Dec.** Real forecast from Open-Meteo, server-side, 2s timeout,
cached 30 minutes per city, degrading to time-of-day alone on any failure.

Open-Meteo wins on one specific ground: **no API key and no signup**. Every
other provider would have meant a secret, and the rule for this repo is
`.env.example` only — a weather nicety is not worth a credential in the
history. It also means the feature works on a fresh clone with no setup,
which matters if a grader runs it locally.

The design rule I held myself to is that **the weather is never load-bearing**.
`fetch_weather` returns `Weather | None`, and `None` is a first-class answer
rather than an error path bolted on afterwards: timeout, 500, unknown city,
malformed JSON all return it, and every caller already handles it. A food app
that could not take an order because a weather API was slow would be a worse
product than one that never mentioned the weather. `WEATHER_ENABLED=false`
kills it with an env var and no deploy, which is the switch I want on the one
external dependency on the request path during grading.

Two smaller calls inside it:

- **Meal windows are Indian, not generic.** 16:00–19:00 is its own window
  ("evening chai and snacks") and dinner runs to 23:00. A 12:00-lunch /
  18:00-dinner split would be wrong about this country at both ends.
- **The context block is phrased as a fact, not an instruction**, exactly like
  the usuals block. "Always suggest something seasonal" produces an agent that
  talks about the rain while you are trying to track an order.

**Rejected — simulating the weather from the date.** Deterministic, testable,
and consistent with D12's simulated clock. But a grader opening the demo in
real Ahmedabad heat and reading "cool evening" learns that the feature is a
stub, and I would rather defend a real call with a real fallback.

**Rejected — time of day only.** Always correct, zero dependencies, half an
hour of work. It also only does half of what the brief names, and the half it
skips is the one with an engineering decision in it.

**Rejected — exposing it as a ninth MCP tool.** The brief fixes the tool list
at eight. Handing a grader's automated test an unexpected tool name is a risk
with no upside; this reaches the agent as context, the way the profile does.

---

## D20 — A "yes" places the preview; it cannot rebuild it

**Decided 26 Dec, from a real order.** On a turn where the user says yes and
a live confirmation exists, `add_to_cart`, `remove_from_cart` and
`preview_order` are blocked at dispatch. Only `place_order` survives, and the
confirmation id is handed to the model directly.

**What happened.** I previewed one Chilli Paneer at Rs 272 and typed "YES".
The agent re-ran `search_restaurants`, called `add_to_cart` again — which
defaults to `mode="add"` — re-previewed, and placed **2x for Rs 544**.

Every component behaved correctly. `add_to_cart` added, as asked. The
confirmation gate bound a fingerprint, and because the agent re-previewed
*after* mutating, the fingerprint it checked was honest. D3's single-use
ticket was never reused or replayed. The agent had simply rebuilt the order
it was being asked to confirm, and the gate has no way to know that the cart
it is binding is not the cart the human said yes to.

So the hole was never in the confirmation system — it was in the one gap the
confirmation system cannot see: **between the preview the user read and the
preview the agent later minted.** A fingerprint proves the cart has not
changed since the preview. It cannot prove the preview is the one the human
answered.

**Why this goes in code and not the prompt.** Third time. The budget needed
`extract_budget` because asking the model to pass `max_subtotal` was not
enough (D17 era). The reply language needed `looks_hinglish` because asking
it to mirror the user was not enough. This needed a dispatch block because
asking it to just place the order would not be enough either. A prompt is a
hint; a function is a guarantee, and this one is about money.

**Rejected — detect it server-side instead.** Tempting, because a server rule
also protects a grader connecting straight to `/mcp`. But add → preview →
add → preview → place is a *legitimate* MCP sequence; a direct caller
changing its mind is not an attack. The server cannot see which preview a
human answered, because the server never saw the human. This is genuinely an
agent-layer problem and pretending otherwise would break honest callers.

**Rejected — make `add_to_cart` default to `mode="set"`.** It would have
stopped this exact doubling, and it is the wrong lesson: the agent would
still have rebuilt the cart, just at the right quantity, and "make it two"
would have silently broken. The defect is re-deciding after a yes, not the
arithmetic.

**Rejected — leave it and tighten the prompt.** The failure is a user being
charged double what they agreed to. That is the one class of bug that must
not be left to a hint.

---

## D8 — LLM provider: Gemini, behind a one-line seam

**Decided 26 Dec: `gemini-2.5-flash` via `google-genai`, behind a provider
interface so Groq is a config change rather than a rewrite.**

Gemini Flash has the stronger structured tool-calling of the two free tiers,
which is what this loop lives or dies on. But free-tier rate limits are the
real risk during a 25-intent eval run, and discovering that at 2am on the
27th with the provider hard-wired would be the expensive version of this
mistake. So `app/agent/providers.py` defines one small interface and
`LLM_PROVIDER` picks the implementation.

**Rejected — Groq as primary.** Faster, but a tighter tokens-per-minute cap
that can stall a long multi-turn tool loop mid-eval.

**Rejected — hard-wiring either.** The seam costs about thirty lines and buys
a one-line escape from a rate limit on the last day.

---

*No decisions are open. Every choice above records what was rejected and why.*

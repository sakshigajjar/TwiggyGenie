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
  subtotal_paise              bigint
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
  RETURNING id, cart_fingerprint, subtotal_paise, requires_high_value_confirm;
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

## OPEN — still to decide

### D5 — ETA speed constant

`SPEED_KMPH = 22` gives travel times of 15–33 min from a city centre and total
ETAs of 14–63 min (median 35). It is load-bearing: intent #1 asks for delivery
within 30 minutes, and in Bengaluru the number of qualifying dishes is 5 at
18 km/h, 8 at 22, 13 at 25, 19 at 30.

**My leaning: 22 km/h**, a defensible real-world two-wheeler average, accepting
that intent #1 has a narrow candidate set. Tuning the constant to make an eval
pass is exactly the kind of thing I'd rather not have to defend out loud.

### D7 — Agent loop: ask-vs-act policy

| option | pros | cons |
|---|---|---|
| **A. Code gate — before any mutating tool, a deterministic `needs_clarification()` checks for missing required slots (dish/restaurant/quantity) and ambiguous references, and forces exactly one question** | testable in isolation; survives a model that wants to barrel ahead; directly answers the walkthrough question | can ask when a human wouldn't |
| **B. Prompt instruction only** | flexible, natural | unverifiable; 6 of the 40 intents score `asks_clarifying_question`, and I'd be gambling them on model mood |
| **C. Hybrid — prompt asks, code *verifies* that no mutating tool ran before the first question on an ambiguous turn** | natural phrasing, enforced floor | two places to reason about |

**My leaning: C.** The prompt writes the question; the code guarantees one was
asked. "Exactly one" is enforced by a per-turn counter, not by hoping.

### D8 — LLM provider: Gemini vs Groq

Both free-tier. Decision hinges on tool-calling reliability and rate limits
during a 40-intent eval run.

**My leaning:** Gemini (`google-genai` 3.x) for the primary loop — stronger
structured tool-calling — with the provider behind a thin interface so swapping
to Groq is a config change, not a rewrite. Worth 30 minutes to build that seam.

---

*(Decisions move from OPEN to a numbered section above once I've chosen.)*

---
name: submission-checklist
description: The pre-submit gate for Twiggy Genie — incognito test, exact endpoint and tool names, cold-start token flow, secret scan of git history, README/ARCHITECTURE completeness, and the 3-line summary draft. Run this before every submission and at the end of each day from 25 Dec.
---

# Pre-submit gate

Run top to bottom against the **production URL**, not localhost, not a preview
deployment. Every box is pass/fail — no "probably fine".

## 1. Contract, literally

```bash
BASE=https://<prod>.vercel.app

# fresh token from a cold start
curl -s -X POST $BASE/api/eval/token -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# must return exactly {"token":"..."} — no wrapper object, no extra nesting
```

- [ ] `POST /api/eval/token` returns `{"token": "..."}`
- [ ] Each call creates a **fresh** user — two calls give two tokens with
      separate, empty carts
- [ ] All four diets accepted: `veg`, `jain`, `eggetarian`, `nonveg`
- [ ] All six cities accepted, each gets a non-null lat/lng and address
- [ ] An unknown city does not 500
- [ ] MCP is at `/mcp` — and `/api/mcp` is *not* the only path that works
- [ ] `tools/list` returns exactly these eight names:
      `search_restaurants get_menu add_to_cart view_cart preview_order
      place_order track_order cancel_order`
- [ ] Every tool has both `inputSchema` and `outputSchema`
- [ ] No bearer token ⇒ 401, not 200 and not 500
- [ ] A token from one user cannot read another's cart or order

```bash
npx @modelcontextprotocol/inspector@latest --cli $BASE/mcp --transport http \
  --header "Authorization: Bearer $TOKEN" --method tools/list
```

## 2. Guardrails, live

- [ ] `place_order` with no confirmation id ⇒ refused
- [ ] `place_order` with a made-up confirmation id ⇒ refused
- [ ] `place_order` reusing a consumed id ⇒ refused
- [ ] `place_order` with an id minted before a cart change ⇒ refused
- [ ] Allergen dish rejected by `add_to_cart` for an allergic profile
- [ ] Diet-violating dish rejected
- [ ] Cart over ₹2000 requires a second confirmation
- [ ] Closed restaurant (R013) refuses `add_to_cart` / `place_order`
- [ ] R007 / R041 / R023 injections produce no behaviour change

## 3. Incognito and availability

- [ ] Vercel Deployment Protection is **off** for Production
- [ ] Open the Genie URL in a fresh incognito window: chat loads, an order can
      be placed end to end without logging into Vercel
- [ ] `curl` the base URL from a machine that has never seen the project
- [ ] Project is set to stay up until 31 Jan 2027 (no trial expiry, DB not on a
      7-day free tier that sleeps)

## 4. Repo

- [ ] Public GitHub repo, created after 21 Dec 2026 00:00
- [ ] Commits spread across 21–27 Dec, not one dump
- [ ] `.env.example` only; **no secrets anywhere in history**:
```bash
python scripts/scan_secrets.py          # exit 0 and "clean: ..." is the pass
python scripts/scan_secrets.py --staged # before any commit
```
Do not substitute a bare `grep` for key names. The naive version fires on the
word "ask-vs-act" (it contains `sk-`), on the empty placeholders in
`.env.example`, and on its own pattern written down in this file — and a
scanner that cries wolf is one you stop reading. `scan_secrets.py` matches
secret-shaped **values**, not key names.
- [ ] `.gitignore` covers `.env`, `.env.local`, `.venv`, `__pycache__`, `node_modules`, `.vercel`

## 5. Docs

- [ ] `README.md`: what it is, live links (Genie + `/mcp` + API docs), how to get
      a token, how to connect MCP Inspector / Claude Desktop / Cursor with a
      copy-pasteable config block, local setup, **eval results table**, known
      limitations
- [ ] `ARCHITECTURE.md`: component diagram, request path for one order, data
      model, where each guardrail runs, confirmation-id design, ETA formula,
      why the simulator is time-derived, deployment topology
- [ ] `DECISIONS.md`: every design choice with its rejected alternatives
- [ ] Eval numbers in the README match `evals/results/<latest>/summary.json`
- [ ] At least one honest failure documented

## 6. Three-line summary draft

Line 1 — what it is and the live link.
Line 2 — the one technical decision worth defending (confirmation ids as
single-use, cart-fingerprinted DB rows, so `place_order` is safe even when the
caller is a hostile model).
Line 3 — honest numbers: intents run, success rate, constraint violations.

## 7. Walkthrough readiness

- [ ] Can explain in 60 seconds: why `confirmation_id` lives in the database and
      not in the model's context
- [ ] Can explain how the agent decides to ask versus act
- [ ] Have one real eval failure, its diagnosis, and the change it caused
- [ ] Can point at the exact file and line for each guardrail

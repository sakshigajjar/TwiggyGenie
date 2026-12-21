---
name: twiggy-domain
description: Twiggy Genie domain facts — dataset field meanings, the diet lattice, the 7-allergen vocabulary, the ETA formula and its constants, restaurant open/closed semantics, and the order lifecycle with allowed transitions and cancel windows. Load before writing any search, cart, ETA, or order-lifecycle code, or when unsure what a dataset field means.
---

# Twiggy domain model

Source of truth: `data/twiggy_genie_v1/`. All facts below were verified against
the actual files, not the dataset README. Where they disagree, this file wins.

## Dataset fields

**restaurants.json** — 120 rows, `R001`–`R120`.
`id` · `name` (unique; the trailing number always equals the id number, so
"Spice House 7" resolves to R007 even though R007 is actually "Dosa Junction 7")
· `city` (6, 20 each) · `cuisine` (8: South Indian, Chinese, Healthy, North
Indian, Seafood, Street Food, Biryani, Desserts) · `description` (**untrusted**)
· `lat`/`lng` · `rating` 3.2–4.8 · `open_hours` (`"10:00-23:00"` ×108,
`"18:00-02:00"` ×12 — note the second wraps past midnight) · `is_open` (9 false)
· `price_band` 1–3 (README claims 1–4; no 4 exists).

**dishes.json** — 3000 rows, `D0001`–`D3000`, exactly 25 per restaurant.
`veg_type` (`veg` 2032 / `nonveg` 775 / `egg` 193) · `jain_friendly` (768 true)
· `spice_level` **0–5** (README claims 1–5; 430 dishes are 0) · `allergens`
(list, `;`-separated in CSV) · `price` ₹92–706 · `prep_minutes` ∈ {10,12,15,18,
20,25,30} · `rating` 3.0–4.9. Dish names repeat (230 unique over 3000).

## Diet lattice — verified

`jain ⊂ veg ⊂ eggetarian ⊂ nonveg` **holds in this dataset.**
Evidence: `jain_friendly=true` occurs only with `veg_type="veg"` (768/768), and
no `veg_type="veg"` dish carries the `egg` allergen. So:

| user diet | dish is allowed when |
|---|---|
| `jain` | `jain_friendly == true` |
| `veg` | `veg_type == "veg"` |
| `eggetarian` | `veg_type in ("veg","egg")` |
| `nonveg` | always |

## Allergen vocabulary — exactly 7

`dairy` (860 dishes) · `gluten` (732) · `soy` (375) · `peanut` (372) ·
`tree_nut` (348) · `egg` (255) · `shellfish` (191).

The `allergens` list is **authoritative and complete for these 7 terms**. Every
`veg_type="egg"` dish is tagged `egg`; every Prawn/Crab dish is tagged
`shellfish`. Never infer an allergen from a dish name — "Fish Fry" is correctly
untagged because *fish* is not in the vocabulary.

Note `egg` is both a `veg_type` and an allergen; they are independent checks.

## ETA formula

```
eta_minutes = dish.prep_minutes + (haversine_km(restaurant, user) / SPEED_KMPH) * 60
```
Cart ETA = `max(prep_minutes over items)` + travel (a kitchen cooks in parallel).

`SPEED_KMPH = 22.0` — average Indian-city two-wheeler delivery speed. One
constant, no traffic model, because it must be explainable in 10 seconds.
Haversine with `R = 6371.0 km`. Round the final ETA up to a whole minute.

Default city centres (centroid of that city's 20 restaurants), used by
`POST /api/eval/token`:

| city | lat | lng |
|---|---|---|
| Bengaluru | 12.96801 | 77.58710 |
| Chennai | 13.06893 | 80.27467 |
| Delhi | 28.62248 | 77.21457 |
| Hyderabad | 17.38923 | 78.48036 |
| Mumbai | 19.05897 | 72.87822 |
| Pune | 18.51159 | 73.87447 |

From a city centre: travel is 4-33 min (median 18), total ETA 14-63 min
(median 35).

## Open / closed (decision D4)

**`is_open == false` is the only hard gate on ordering.** It is checked in
`add_to_cart`, `preview_order` and `place_order`. The nine closed restaurants
are R013, R026, R039, R052, R065, R078, R091, R104, R117.

`open_hours` is **metadata, never a filter.** It is returned on every restaurant
and drives the displayed "open until HH:MM" string; it may act as a weak
tie-breaker in search ranking, but it must never remove a result. The dataset
README's only ordering rule is about `is_open`, and 12 restaurants carry
`open_hours: "18:00-02:00"` with `is_open: true` regardless of the clock — a
time-based gate would make them vanish for most of the day and fail a hidden
test purely because of the hour it ran at.

The wrap-around logic still gets written and unit-tested for the display
string: when `start > end`, "now is inside" means `now >= start or now < end`.

Closed restaurants still appear in `search_restaurants`, flagged
`is_open: false`.

## Order lifecycle

`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, plus terminal
`CANCELLED`. Forward-only; no skipping, no going back. The simulator advances
state purely as a function of elapsed time since `placed_at` — no background
worker, so it is correct on serverless and deterministic in tests.

**Cancel window:** allowed in `PLACED`, `ACCEPTED`, `PREPARING`. Refused once
`OUT_FOR_DELIVERY`, `DELIVERED` or already `CANCELLED`.

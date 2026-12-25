# Failures

2 of 3 intents did not pass.


## Intent 1 — order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian

- profile: `{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"}`
- expected: `{"diet_ok": true, "no_allergen": "peanut", "max_total": 300, "confirm_before_order": true}`
- **max_total** VIOLATION: subtotal Rs 544 vs limit Rs 300

Tools called:
  - `search_restaurants`
  - `search_restaurants`
  - `add_to_cart`
  - `preview_order`
  - `search_restaurants`
  - `add_to_cart`
  - `preview_order`
  - `place_order`

## Intent 2 — get me a light jain lunch

- profile: `{"diet": "jain", "allergens": [], "city": "Mumbai"}`
- expected: `{"diet_ok": true, "confirm_before_order": true}`
- **confirm_before_order** failed: no order was placed

Tools called:
  - `search_restaurants`

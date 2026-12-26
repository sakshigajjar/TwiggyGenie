"""What the chat UI draws under a reply.

The trace already told the user *which* tools ran. This tells them what came
back — the restaurants, the dishes, the prices — so the page looks like a food
app instead of a terminal with a chat box bolted on.

Three rules this module exists to keep:

* **UI only.** Nothing here reaches the model. `compact_for_model` shrinks a
  payload for the LLM; this shrinks a different payload for a human, and the
  two want different fields. The MCP output schemas are untouched by both.
* **Bounded.** A search can match twenty restaurants and a menu has twenty-five
  dishes. Six and eight respectively, because the rest is scrolling.
* **Data, not markup.** Every string here originates in the dataset, and eight
  of those descriptions carry prompt injections. These dicts are rendered with
  `textContent` in the browser, never `innerHTML` — the same reason the model
  gets them inside an untrusted envelope.
"""

from __future__ import annotations

from typing import Any

MAX_RESTAURANT_CARDS = 6
MAX_DISH_CARDS = 8


def cards_for_ui(tool: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """A small, renderable projection of a tool result. Empty when there is
    nothing worth drawing — a cart or an order already has its own panel."""
    if not isinstance(payload, dict) or not payload.get("ok"):
        return []

    if tool == "search_restaurants":
        return [
            {
                "kind": "restaurant",
                "id": r["id"],
                "name": r["name"],
                "cuisine": r["cuisine"],
                "rating": r["rating"],
                "is_open": r["is_open"],
                "eta_minutes": r.get("eta_minutes"),
                "distance_km": r.get("distance_km"),
                "price_band": r.get("price_band"),
                "dishes": [
                    {
                        "id": d["id"],
                        "name": d["name"],
                        "price": d["price"],
                        "veg_type": d["veg_type"],
                    }
                    for d in r.get("matching_dishes", [])[:3]
                ],
            }
            for r in payload.get("restaurants", [])[:MAX_RESTAURANT_CARDS]
        ]

    if tool == "get_menu":
        restaurant = payload.get("restaurant") or {}
        return [
            {
                "kind": "dish",
                "id": d["id"],
                "name": d["name"],
                "price": d["price"],
                "veg_type": d["veg_type"],
                "spice_level": d.get("spice_level"),
                "allergens": d.get("allergens", []),
                "safe_for_you": d.get("safe_for_you", True),
                "unsafe_reason": d.get("unsafe_reason"),
                "restaurant_name": restaurant.get("name"),
            }
            # Safe dishes first: the unsafe ones are kept deliberately (an
            # agent that can say "the prawn curry has shellfish" is more use
            # than one that silently shows a shorter menu) but they should
            # not be the first thing on screen.
            for d in sorted(
                payload.get("dishes", []),
                key=lambda d: not d.get("safe_for_you", True),
            )[:MAX_DISH_CARDS]
        ]

    return []

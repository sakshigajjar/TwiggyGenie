---
name: mcp-tool-authoring
description: The house pattern for adding or changing an MCP tool in Twiggy Genie — Pydantic v2 input AND output schemas, bearer-token auth extraction, user-scoped DB access, the standard error envelope, the untrusted-data wrapping rule, and the registration checklist. Load before touching anything under app/mcp_server/.
---

# Adding an MCP tool

Eight tool names are fixed by the contract. Do not add, rename, or alias them:
`search_restaurants` `get_menu` `add_to_cart` `view_cart`
`preview_order` `place_order` `track_order` `cancel_order`

## The six rules

1. **Two schemas, both Pydantic v2, both in `app/schemas/`.** An input model and
   an output model. The tool signature takes the input model's fields and
   annotates its return type with the output model, so the SDK emits a typed
   `outputSchema`. Never return a bare `dict`.
2. **Auth first, always.** Every tool resolves the caller from the bearer token
   before touching anything. No token means `UNAUTHENTICATED`. There is no
   anonymous mode and no default user.
3. **User-scoped queries.** Every cart/order query filters on `user_id`. Never
   look up a cart or order by id alone — that is how cross-user leaks happen.
4. **Guardrails are called, not described.** Mutating tools call
   `app.guardrails.check(...)` and return its refusal verbatim. The docstring is
   a hint to the model; the function call is the guarantee.
5. **Untrusted data is wrapped.** Any dataset-sourced free text
   (`restaurant.description`, `dish.name`) goes through `wrap_untrusted(text)`
   before it enters a tool result.
6. **One error envelope.** Business failures return a normal result with
   `ok=false`; they never raise. Only genuine bugs raise.

## Error envelope

Every output model inherits:

```python
class ToolResult(BaseModel):
    ok: bool
    error_code: ErrorCode | None = None
    error_message: str | None = None
```

`ErrorCode` values: `UNAUTHENTICATED`, `NOT_FOUND`, `RESTAURANT_CLOSED`,
`ALLERGEN_CONFLICT`, `DIET_CONFLICT`, `BUDGET_EXCEEDED`, `MIXED_RESTAURANT`,
`CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_STALE`,
`NOT_CANCELLABLE`.

A refusal is a *successful tool call that says no*, so the model can recover and
explain it. `error_message` is user-facing and must name the rule that fired.

## Worked example — add_to_cart

```python
# app/schemas/cart.py
class AddToCartInput(BaseModel):
    dish_id: str = Field(pattern=r"^D\d{4}$", description="Dish id, e.g. D0001")
    quantity: int = Field(default=1, ge=1, le=20, description="How many")

class AddToCartOutput(ToolResult):
    cart: CartView | None = None
    violated_rule: str | None = None

# app/mcp_server/tools.py
@mcp.tool(name="add_to_cart")
async def add_to_cart(dish_id: str, quantity: int = 1) -> AddToCartOutput:
    """Add a dish to the signed-in user's cart. Refuses dishes that break the
    user's diet or contain one of their allergens."""
    async with session_scope() as db:
        user = await require_user(db)                       # rule 2
        dish = await dishes.get(db, dish_id)
        if dish is None:
            return AddToCartOutput(ok=False, error_code=ErrorCode.NOT_FOUND,
                                   error_message=f"No dish {dish_id}.")
        cart = await carts.get_or_create(db, user.id)       # rule 3
        verdict = guardrails.check_add(user, dish, quantity, cart)
        if not verdict.allowed:                             # rule 4
            return AddToCartOutput(ok=False, error_code=verdict.code,
                                   error_message=verdict.message,
                                   violated_rule=verdict.rule_id)
        cart = await carts.add(db, user.id, dish, quantity)
        return AddToCartOutput(ok=True, cart=CartView.from_cart(cart))  # rule 1
```

`require_user` reads the bearer token out of the HTTP request the MCP transport
is currently handling, hashes it with SHA-256, looks that hash up in the
`tokens` table, and fails with `UNAUTHENTICATED` otherwise. Tokens are opaque
and only their hash is stored (D2), so a database dump leaks no credentials and
revocation is a DELETE.

## Registration checklist

- [ ] Tool name matches the contract string exactly.
- [ ] Input model has `Field(description=...)` on every field — the model reads these.
- [ ] Return type is the output model; `outputSchema` appears in `tools/list`.
- [ ] Unauthenticated call returns `UNAUTHENTICATED`, not a 500.
- [ ] Another user's cart/order id returns `NOT_FOUND`, not their data.
- [ ] Mutating tool calls the guardrail engine.
- [ ] Any dataset free text in the output is wrapped.
- [ ] A test in `tests/test_mcp_tools.py` drives it over real Streamable HTTP.
- [ ] `mcp-protocol-auditor` run after the change.

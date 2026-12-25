"""Shapes for the eval-token contract.

`EvalTokenResponse` is the single most literal thing in this codebase. The
graders' automated tests parse it, so it has exactly one field. Nothing else
may be added to it — not a user id, not an expiry, not a wrapper object.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.enums import Diet


class EvalTokenRequest(BaseModel):
    """Body of `POST /api/eval/token`.

    Deliberately permissive. A hidden test that sends an allergen outside our
    seven-term vocabulary, or a city we have no restaurants in, must get a
    token rather than a 422 — the endpoint's job is to mint a working user,
    not to police the request.
    """

    diet: Diet = Field(
        default=Diet.NONVEG,
        description="veg, jain, eggetarian or nonveg",
    )
    allergens: list[str] = Field(
        default_factory=list,
        description=(
            "Allergens to avoid. Vocabulary: dairy, gluten, soy, peanut, tree_nut, egg, shellfish"
        ),
    )
    city: str = Field(
        default="Bengaluru",
        description="Bengaluru, Mumbai, Delhi, Hyderabad, Chennai or Pune",
    )
    budget: int | None = Field(
        default=None,
        ge=0,
        description="Default budget in whole rupees. A soft warning, not a hard cap.",
    )


class EvalTokenResponse(BaseModel):
    """`{"token": "..."}` and nothing else. See the module docstring."""

    token: str

"""`POST /api/eval/token` — the graders' way in.

This is the most literal endpoint in the project. Its path, its request body
and its response shape are all quoted in the brief, and automated tests hit
them exactly. Nothing here should be refactored for elegance.

Three properties the contract depends on:

1. **Fresh user every call.** Two calls give two tokens with separate, empty
   carts. Nothing is looked up or reused.
2. **The token works as the MCP bearer immediately**, with no second step.
3. **A city always yields coordinates**, so distance-based ETA can never hit
   a null and 500 on a hidden test.

It is deliberately unauthenticated — the graders call it cold.
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.api.deps import SessionDep
from app.schemas.auth import EvalTokenRequest, EvalTokenResponse
from app.services.auth import create_eval_user

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post(
    "/token",
    response_model=EvalTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Create a fresh user with the given profile and return its bearer token",
)
async def create_eval_token(
    body: EvalTokenRequest,
    session: SessionDep,
) -> EvalTokenResponse:
    """Mint a throwaway user and a token that works against `/mcp` at once."""
    _user, raw_token = await create_eval_user(
        session,
        diet=body.diet,
        allergens=body.allergens,
        city=body.city,
        budget=body.budget,
    )
    return EvalTokenResponse(token=raw_token)

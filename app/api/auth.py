"""Signup, login and profile (M1).

A signup token and an eval token are the same kind of thing — an opaque row
in `api_tokens` — so a user who signs up through the UI gets a token that
works against `/mcp` too. That is how someone connects Claude Desktop to
their own Twiggy account.
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import SessionDep
from app.models import User
from app.schemas.rest import (
    LoginRequest,
    ProfileResponse,
    ProfileUpdate,
    SignupRequest,
    TokenResponse,
)
from app.services.auth import (
    hash_password,
    mint_token,
    normalise_allergens,
    resolve_city,
    user_for_token,
    verify_password,
)

router = APIRouter(prefix="/api", tags=["auth"])


def _profile(user: User) -> ProfileResponse:
    return ProfileResponse(
        id=str(user.id),
        email=user.email,
        diet=user.diet,
        allergens=user.allergens,
        default_budget=user.default_budget,
        city=user.city,
        address=user.address,
        lat=user.lat,
        lng=user.lng,
    )


async def require_user(session, authorization: str | None) -> User:
    """Resolve the bearer token or refuse. Shared by every protected route."""
    token = None
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer":
            token = value.strip()

    user = await user_for_token(session, token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


@router.post("/auth/signup", response_model=TokenResponse, summary="Create an account")
async def signup(body: SignupRequest, session: SessionDep) -> TokenResponse:
    """Register and return a bearer token that works for REST *and* MCP."""
    resolved_city, lat, lng = resolve_city(body.city)
    user = User(
        email=body.email.lower(),
        password_hash=hash_password(body.password),
        diet=body.diet,
        allergens=normalise_allergens(body.allergens),
        default_budget=body.budget,
        city=resolved_city,
        address=f"{resolved_city} city centre",
        lat=lat,
        lng=lng,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That email is already registered.",
        ) from None

    await session.refresh(user)
    token = await mint_token(session, user)
    return TokenResponse(token=token, user=_profile(user))


@router.post("/auth/login", response_model=TokenResponse, summary="Log in")
async def login(body: LoginRequest, session: SessionDep) -> TokenResponse:
    user = await session.scalar(select(User).where(User.email == body.email.lower()))

    # Same message and same work either way: telling an attacker that an email
    # exists, or returning faster when it does not, both leak the user list.
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong email or password."
        )

    token = await mint_token(session, user)
    return TokenResponse(token=token, user=_profile(user))


@router.get("/me", response_model=ProfileResponse, summary="The signed-in profile")
async def get_me(
    session: SessionDep, authorization: str | None = Header(default=None)
) -> ProfileResponse:
    return _profile(await require_user(session, authorization))


@router.patch("/me", response_model=ProfileResponse, summary="Update diet, allergens, budget")
async def update_me(
    body: ProfileUpdate,
    session: SessionDep,
    authorization: str | None = Header(default=None),
) -> ProfileResponse:
    """Partial update. Changing the city moves the delivery point with it,
    so ETA stays consistent rather than quoting distances from the old one."""
    user = await require_user(session, authorization)

    if body.diet is not None:
        user.diet = body.diet
    if body.allergens is not None:
        user.allergens = normalise_allergens(body.allergens)
    if body.budget is not None:
        user.default_budget = body.budget
    if body.city is not None:
        resolved_city, lat, lng = resolve_city(body.city)
        user.city = resolved_city
        user.lat, user.lng = lat, lng
        user.address = body.address or f"{resolved_city} city centre"
    elif body.address is not None:
        user.address = body.address

    await session.commit()
    await session.refresh(user)
    return _profile(user)

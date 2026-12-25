"""Users and their API tokens.

A user carries the whole profile the guardrails run against: diet, allergens,
budget, and a delivery location. `POST /api/eval/token` creates one of these
with a city-centre address so distance-based ETA can never divide by a missing
coordinate.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column, uuid_pk
from app.schemas.enums import Diet


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = uuid_pk()

    #: Null for users minted by POST /api/eval/token, which creates a fresh
    #: anonymous profile with no credentials.
    email: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)

    diet: Mapped[Diet] = mapped_column(String(16), nullable=False, default=Diet.NONVEG)

    #: List of allergen strings. JSON for the same reason as Dish.allergens.
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    #: The user's own budget in whole rupees — a soft warning (G4), distinct
    #: from the hard Rs 2000 re-ask ceiling (G3) which applies to everyone.
    default_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)

    city: Mapped[str] = mapped_column(String(64), nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)

    #: True when created by the eval-token endpoint. Lets the seed and any
    #: cleanup tell throwaway grader users apart from real signups.
    is_eval_user: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    created_at: Mapped[datetime] = created_at_column()

    tokens: Mapped[list[ApiToken]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class ApiToken(Base):
    """A bearer token, stored only as a hash.

    Decision D2: the raw token is returned once at creation and never persisted.
    What lives here is `sha256(token)`, so a database dump — or a screenshot of
    this table during the walkthrough — hands over no working credentials.
    Verification hashes the incoming bearer value and looks it up by hash.
    """

    __tablename__ = "api_tokens"

    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    #: Hex-encoded SHA-256 of the raw token: always 64 characters.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)

    created_at: Mapped[datetime] = created_at_column()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    #: Null means it never expires (a signed-up user's own token). Eval tokens
    #: get 7 days (D13): submission is 27 Dec and the link must work into
    #: January, so a short-lived token would 401 during grading and look
    #: exactly like a broken MCP server.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    #: Set instead of deleting, so a revoked token leaves an audit trail.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="tokens")

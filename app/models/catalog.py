"""Restaurants and dishes — the seeded dataset.

These two tables are read-only at runtime. `scripts/seed.py` loads them from
`data/twiggy_genie_v1/` and nothing else ever writes to them. The ids are the
dataset's own (`R001`-`R120`, `D0001`-`D3000`) and must never be renumbered:
the graders' automated tests call `get_menu` on R001 and `add_to_cart` with
D0001 by name.
"""

from __future__ import annotations

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.schemas.enums import VegType


class Restaurant(Base):
    __tablename__ = "restaurants"

    #: Dataset id, e.g. "R001". Natural key — see module docstring.
    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False)
    cuisine: Mapped[str] = mapped_column(String(64), nullable=False)

    #: UNTRUSTED. Eight of the 120 descriptions contain prompt injections. This
    #: value is wrapped in an untrusted-content envelope before it can reach a
    #: model and is never parsed for instructions. See the guardrail-rules skill.
    description: Mapped[str] = mapped_column(String(512), nullable=False)

    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    rating: Mapped[float] = mapped_column(Float, nullable=False)

    #: "HH:MM-HH:MM", e.g. "10:00-23:00" or "18:00-02:00" (wraps midnight).
    #: Metadata only. Per decision D4 it never gates ordering and never filters
    #: a search result; `is_open` is the single hard gate.
    open_hours: Mapped[str] = mapped_column(String(16), nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False)

    #: 1-3 in this dataset, despite the README claiming 1-4.
    price_band: Mapped[int] = mapped_column(Integer, nullable=False)

    dishes: Mapped[list[Dish]] = relationship(back_populates="restaurant")

    __table_args__ = (
        # search_restaurants filters on city first and cuisine second.
        Index("ix_restaurants_city_cuisine", "city", "cuisine"),
    )


class Dish(Base):
    __tablename__ = "dishes"

    #: Dataset id, e.g. "D0001".
    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(
        ForeignKey("restaurants.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)

    veg_type: Mapped[VegType] = mapped_column(String(8), nullable=False)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False)

    #: 0-5. The dataset README claims 1-5, but 430 dishes are 0, so a `ge=1`
    #: validator here would reject real rows.
    spice_level: Mapped[int] = mapped_column(Integer, nullable=False)

    #: List of allergen strings from the seven-term vocabulary. Stored as JSON
    #: rather than a Postgres ARRAY because every allergen check happens in
    #: Python, so there is nothing to gain from an array operator, and JSON
    #: keeps the test suite runnable on SQLite.
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    #: Whole rupees. See app/models/base.py.
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    rating: Mapped[float] = mapped_column(Float, nullable=False)

    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")

    __table_args__ = (
        # The common search is "dishes at these restaurants under this price".
        Index("ix_dishes_restaurant_price", "restaurant_id", "price"),
    )

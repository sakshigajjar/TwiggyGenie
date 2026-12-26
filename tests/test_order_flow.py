"""The order flow, and the attacks against it.

Drives the services directly — no HTTP, no LLM — because that is the layer
that has to hold when a hostile model is the caller.

The confirmation-id cases here (reuse, replay after mutation, cross-user,
expiry) are the ones the brief singles out: "place_order must NEVER succeed
without a valid, unexpired confirmation id from preview_order".
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models import Dish, Order, OrderConfirmation, Restaurant, User
from app.schemas.enums import Diet, ErrorCode, OrderStatus, VegType
from app.services.cart import add_to_cart, clear_cart, load_cart, remove_from_cart, totals_for
from app.services.orders import cancel_order, place_order, preview_order, track_order


async def _catalog(session):
    """Two restaurants: one open, one closed. A safe dish, a peanut dish, a pricey one."""
    session.add_all(
        [
            Restaurant(
                id="R001",
                name="Chaat Hub 1",
                city="Bengaluru",
                cuisine="South Indian",
                description="South Indian favourites in Bengaluru, cooked fresh.",
                lat=13.04221,
                lng=77.61355,
                rating=4.7,
                open_hours="10:00-23:00",
                is_open=True,
                price_band=2,
            ),
            Restaurant(
                id="R013",
                name="Spice Junction 13",
                city="Bengaluru",
                cuisine="Street Food",
                description="Street Food favourites in Bengaluru, cooked fresh.",
                lat=12.95,
                lng=77.60,
                rating=4.0,
                open_hours="10:00-23:00",
                is_open=False,
                price_band=2,
            ),
            Restaurant(
                id="R002",
                name="Dosa Express 2",
                city="Bengaluru",
                cuisine="Chinese",
                description="Chinese favourites in Bengaluru, cooked fresh.",
                lat=12.97,
                lng=77.59,
                rating=4.1,
                open_hours="10:00-23:00",
                is_open=True,
                price_band=2,
            ),
        ]
    )
    session.add_all(
        [
            Dish(
                id="D0001",
                restaurant_id="R001",
                name="Mysore Masala Dosa",
                veg_type=VegType.VEG,
                jain_friendly=False,
                spice_level=4,
                allergens=[],
                price=343,
                prep_minutes=10,
                rating=4.1,
            ),
            Dish(
                id="D0002",
                restaurant_id="R001",
                name="Kung Pao Chicken",
                veg_type=VegType.NONVEG,
                jain_friendly=False,
                spice_level=4,
                allergens=["peanut", "soy"],
                price=286,
                prep_minutes=18,
                rating=3.3,
            ),
            Dish(
                id="D0003",
                restaurant_id="R001",
                name="Paneer Biryani",
                veg_type=VegType.VEG,
                jain_friendly=False,
                spice_level=3,
                allergens=["dairy"],
                price=500,
                prep_minutes=30,
                rating=4.5,
            ),
            Dish(
                id="D0004",
                restaurant_id="R013",
                name="Closed Shop Samosa",
                veg_type=VegType.VEG,
                jain_friendly=True,
                spice_level=2,
                allergens=[],
                price=100,
                prep_minutes=10,
                rating=4.0,
            ),
            Dish(
                id="D0005",
                restaurant_id="R002",
                name="Hakka Noodles",
                veg_type=VegType.VEG,
                jain_friendly=False,
                spice_level=2,
                allergens=["gluten"],
                price=250,
                prep_minutes=15,
                rating=4.2,
            ),
        ]
    )
    await session.commit()


async def _user(session, diet=Diet.NONVEG, allergens=None, budget=None) -> User:
    user = User(
        diet=diet,
        allergens=allergens or [],
        default_budget=budget,
        city="Bengaluru",
        address="Bengaluru city centre",
        lat=12.96801,
        lng=77.58710,
        is_eval_user=True,
    )
    session.add(user)
    await session.commit()
    return user


@pytest.fixture
async def shop(session):
    await _catalog(session)
    return session


# --- the happy path ---------------------------------------------------------


async def test_full_order_flow(shop, session):
    user = await _user(session)

    verdict, _ = await add_to_cart(session, user, "D0001", quantity=2)
    assert verdict.allowed

    preview = await preview_order(session, user)
    assert preview.verdict.allowed
    assert preview.totals.subtotal == 686
    assert preview.totals.delivery_fee == 0, "Rs 686 is above the Rs 499 free-delivery mark"
    assert preview.totals.total == preview.totals.subtotal

    verdict, order = await place_order(session, user, str(preview.confirmation.id))
    assert verdict.allowed, verdict.message
    assert order.subtotal == 686
    assert order.delivery_address == "Bengaluru city centre"

    _, items = await load_cart(session, user)
    assert items == [], "placing an order empties the cart"

    tracked = await track_order(session, user)
    assert tracked.verdict.allowed
    # At SIM_SPEED=60 one simulated minute is one real second, so ACCEPTED
    # lands half a second after placing — quicker than this test runs. Assert
    # the order is early in the lifecycle, not frozen at the first state.
    assert tracked.status in (OrderStatus.PLACED, OrderStatus.ACCEPTED)
    assert tracked.events[0].status == OrderStatus.PLACED
    assert tracked.eta_remaining_minutes > 0


async def test_free_delivery_above_the_threshold(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0003", quantity=1)  # Rs 500
    cart, items = await load_cart(session, user)
    totals = await totals_for(session, user, cart, items)
    assert totals.subtotal == 500
    assert totals.delivery_fee == 0


# --- guardrails at the cart boundary ----------------------------------------


async def test_allergen_dish_is_refused_at_add(shop, session):
    user = await _user(session, allergens=["peanut"])
    verdict, _ = await add_to_cart(session, user, "D0002")
    assert not verdict.allowed
    assert verdict.code == ErrorCode.ALLERGEN_CONFLICT


async def test_diet_violating_dish_is_refused_at_add(shop, session):
    user = await _user(session, diet=Diet.VEG)
    verdict, _ = await add_to_cart(session, user, "D0002")
    assert verdict.code == ErrorCode.DIET_CONFLICT


async def test_closed_restaurant_is_refused_at_add(shop, session):
    user = await _user(session)
    verdict, _ = await add_to_cart(session, user, "D0004")
    assert verdict.code == ErrorCode.RESTAURANT_CLOSED


async def test_cannot_mix_two_restaurants(shop, session):
    user = await _user(session)
    assert (await add_to_cart(session, user, "D0001"))[0].allowed
    verdict, _ = await add_to_cart(session, user, "D0005")
    assert verdict.code == ErrorCode.MIXED_RESTAURANT


async def test_clearing_the_cart_frees_the_restaurant(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0001")
    await clear_cart(session, user)
    verdict, _ = await add_to_cart(session, user, "D0005")
    assert verdict.allowed, "an empty cart can go to any restaurant"


async def test_mode_set_replaces_quantity_for_make_it_two(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0001", quantity=1)
    await add_to_cart(session, user, "D0001", quantity=2, mode="set")
    _, items = await load_cart(session, user)
    assert items[0].quantity == 2, "'make it two' means two, not three"


async def test_remove_supports_the_swap_flow(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0003")  # paneer
    await add_to_cart(session, user, "D0001")  # dosa
    await remove_from_cart(session, user, "D0003")
    _, items = await load_cart(session, user)
    assert [i.dish_id for i in items] == ["D0001"]


# --- the Rs 2000 re-ask -----------------------------------------------------


async def test_over_2000_refuses_then_succeeds_on_acknowledgement(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0003", quantity=5)  # Rs 2500

    first = await preview_order(session, user)
    assert not first.verdict.allowed
    assert first.verdict.code == ErrorCode.BUDGET_EXCEEDED
    assert first.confirmation is None, "a refused preview must mint nothing"

    second = await preview_order(session, user, acknowledge_budget=True)
    assert second.verdict.allowed
    assert second.confirmation.requires_high_value_confirm is True


async def test_high_value_order_still_needs_the_ack_at_place_time(shop, session):
    """The flag rides on the row, so this holds with no prompt involved."""
    user = await _user(session)
    await add_to_cart(session, user, "D0003", quantity=5)
    # The first preview must be refused before an acknowledgement means
    # anything — this test used to skip straight to acknowledge_budget=True,
    # which encoded the very hole that is now closed.
    await preview_order(session, user)
    preview = await preview_order(session, user, acknowledge_budget=True)

    verdict, order = await place_order(session, user, str(preview.confirmation.id))
    assert not verdict.allowed
    assert verdict.code == ErrorCode.BUDGET_EXCEEDED
    assert order is None

    verdict, order = await place_order(
        session, user, str(preview.confirmation.id), high_value_ack=True
    )
    assert verdict.allowed, verdict.message
    assert order.subtotal == 2500


async def test_the_users_own_budget_only_warns(shop, session):
    user = await _user(session, budget=400)
    await add_to_cart(session, user, "D0003")  # Rs 500, over their 400
    preview = await preview_order(session, user)
    assert preview.verdict.allowed, "a soft budget never blocks"
    assert any("400" in w for w in preview.warnings)


# --- confirmation id attacks ------------------------------------------------


async def test_place_order_without_a_confirmation_is_impossible(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0001")
    verdict, order = await place_order(session, user, str(uuid.uuid4()))
    assert not verdict.allowed
    assert verdict.code == ErrorCode.CONFIRMATION_INVALID
    assert order is None


async def test_a_confirmation_cannot_be_reused(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0001")
    preview = await preview_order(session, user)
    confirmation_id = str(preview.confirmation.id)

    assert (await place_order(session, user, confirmation_id))[0].allowed
    verdict, order = await place_order(session, user, confirmation_id)
    assert verdict.code == ErrorCode.CONFIRMATION_CONSUMED
    assert order is None

    placed = await session.scalar(select(func.count()).select_from(Order))
    assert placed == 1


async def test_a_confirmation_is_void_once_the_cart_changes(shop, session):
    """G10 — a preview approves one exact cart, not 'whatever it is now'."""
    user = await _user(session)
    await add_to_cart(session, user, "D0001")
    preview = await preview_order(session, user)

    await add_to_cart(session, user, "D0003")  # sneak in another dish

    verdict, order = await place_order(session, user, str(preview.confirmation.id))
    assert verdict.code == ErrorCode.CONFIRMATION_STALE
    assert order is None


async def test_one_users_confirmation_is_useless_to_another(shop, session):
    alice = await _user(session)
    bob = await _user(session)
    await add_to_cart(session, alice, "D0001")
    preview = await preview_order(session, alice)

    verdict, order = await place_order(session, bob, str(preview.confirmation.id))
    assert verdict.code == ErrorCode.CONFIRMATION_INVALID
    assert order is None


async def test_an_expired_confirmation_is_refused(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0001")
    preview = await preview_order(session, user)

    row = await session.get(OrderConfirmation, preview.confirmation.id)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()

    verdict, order = await place_order(session, user, str(preview.confirmation.id))
    assert verdict.code == ErrorCode.CONFIRMATION_EXPIRED
    assert order is None


async def test_an_empty_cart_cannot_be_previewed(shop, session):
    user = await _user(session)
    preview = await preview_order(session, user)
    assert preview.verdict.code == ErrorCode.EMPTY_CART
    assert preview.confirmation is None


# --- ownership --------------------------------------------------------------


async def test_a_user_cannot_track_someone_elses_order(shop, session):
    alice = await _user(session)
    bob = await _user(session)
    await add_to_cart(session, alice, "D0001")
    preview = await preview_order(session, alice)
    _, order = await place_order(session, alice, str(preview.confirmation.id))

    tracked = await track_order(session, bob, str(order.id))
    assert not tracked.verdict.allowed
    assert tracked.verdict.code == ErrorCode.NOT_FOUND


async def test_a_user_cannot_cancel_someone_elses_order(shop, session):
    alice = await _user(session)
    bob = await _user(session)
    await add_to_cart(session, alice, "D0001")
    preview = await preview_order(session, alice)
    _, order = await place_order(session, alice, str(preview.confirmation.id))

    verdict, _ = await cancel_order(session, bob, str(order.id))
    assert verdict.code == ErrorCode.NOT_FOUND


# --- cancellation -----------------------------------------------------------


async def test_cancel_works_right_after_placing(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0001")
    preview = await preview_order(session, user)
    _, order = await place_order(session, user, str(preview.confirmation.id))

    verdict, cancelled = await cancel_order(session, user, str(order.id))
    assert verdict.allowed
    assert cancelled.cancelled_at is not None

    tracked = await track_order(session, user, str(order.id))
    assert tracked.status == OrderStatus.CANCELLED


async def test_cancel_is_refused_once_out_for_delivery(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0001")
    preview = await preview_order(session, user)
    _, order = await place_order(session, user, str(preview.confirmation.id))

    # Back-date placement so the derived status has moved on.
    order.placed_at = datetime.now(UTC) - timedelta(minutes=10)
    await session.commit()

    verdict, _ = await cancel_order(session, user, str(order.id))
    assert verdict.code == ErrorCode.NOT_CANCELLABLE
    assert "cancelled" in verdict.message.lower()


# --- the Rs 2000 acknowledgement cannot be self-asserted --------------------


async def test_acknowledge_budget_on_the_first_call_is_not_honoured(shop, session):
    """The hole an eval run found: an agent set acknowledge_budget=True on its
    very first preview, so the user was told the amount *after* the gate had
    already been passed. The flag is now checked against a refusal the server
    actually issued."""
    user = await _user(session)
    await add_to_cart(session, user, "D0003", quantity=5)  # Rs 2500

    sneaky = await preview_order(session, user, acknowledge_budget=True)
    assert not sneaky.verdict.allowed, "a first-call acknowledgement is a claim, not proof"
    assert sneaky.verdict.code == ErrorCode.BUDGET_EXCEEDED
    assert sneaky.confirmation is None


async def test_acknowledgement_works_only_after_the_server_refused(shop, session):
    user = await _user(session)
    await add_to_cart(session, user, "D0003", quantity=5)

    first = await preview_order(session, user)
    assert not first.verdict.allowed

    second = await preview_order(session, user, acknowledge_budget=True)
    assert second.verdict.allowed, second.verdict.message
    assert second.confirmation.requires_high_value_confirm is True


async def test_an_acknowledgement_is_single_use(shop, session):
    """Acknowledging once must not license every later high-value cart."""
    user = await _user(session)
    await add_to_cart(session, user, "D0003", quantity=5)
    await preview_order(session, user)
    assert (await preview_order(session, user, acknowledge_budget=True)).verdict.allowed

    # Same cart again: the row is spent, so this must refuse afresh.
    again = await preview_order(session, user, acknowledge_budget=True)
    assert not again.verdict.allowed
    assert again.verdict.code == ErrorCode.BUDGET_EXCEEDED


async def test_an_acknowledgement_does_not_carry_to_a_different_cart(shop, session):
    """They agreed to Rs 2500, not to 'whatever this becomes'."""
    user = await _user(session)
    await add_to_cart(session, user, "D0003", quantity=5)
    await preview_order(session, user)

    await add_to_cart(session, user, "D0001", quantity=3)  # cart changed

    result = await preview_order(session, user, acknowledge_budget=True)
    assert not result.verdict.allowed
    assert result.verdict.code == ErrorCode.BUDGET_EXCEEDED


async def test_one_users_acknowledgement_is_useless_to_another(shop, session):
    alice = await _user(session)
    bob = await _user(session)
    await add_to_cart(session, alice, "D0003", quantity=5)
    await preview_order(session, alice)

    await add_to_cart(session, bob, "D0003", quantity=5)
    result = await preview_order(session, bob, acknowledge_budget=True)
    assert not result.verdict.allowed

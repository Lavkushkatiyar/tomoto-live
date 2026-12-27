import asyncio
import os
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, event, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.exceptions import APIError
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.dispatch.services import create_dispatch_offer
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.restaurants.models import Restaurant
from app.modules.riders.models import Rider


@dataclass(frozen=True)
class DispatchScenario:
    sessions: async_sessionmaker[AsyncSession]
    first_order: UUID
    second_order: UUID
    first_rider: UUID
    second_rider: UUID


@pytest.fixture
async def scenario() -> AsyncIterator[DispatchScenario]:
    url = os.getenv("TEST_DISPATCH_DATABASE_URL")
    if not url:
        pytest.skip(
            "Set TEST_DISPATCH_DATABASE_URL to a migrated PostgreSQL test database"
        )

    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    users = [
        User(
            id=uuid4(),
            email=f"{uuid4()}@example.test",
            password_hash="unused",
            role=role,
        )
        for role in (
            UserRole.CUSTOMER,
            UserRole.RESTAURANT,
            UserRole.RIDER,
            UserRole.RIDER,
        )
    ]
    customer, owner, first, second = users
    restaurant = Restaurant(
        id=uuid4(), user_id=owner.id, name="Test", latitude=12, longitude=77
    )
    riders = [
        Rider(id=uuid4(), user_id=user.id, capacity=1) for user in (first, second)
    ]
    orders = [
        Order(
            id=uuid4(),
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            status=OrderStatus.READY,
            payment_status=PaymentStatus.SUCCEEDED,
            total=Decimal("24.50"),
            delivery_latitude=12,
            delivery_longitude=77,
            idempotency_key=str(uuid4()),
            request_hash="a" * 64,
        )
        for _ in range(2)
    ]
    order_ids = [order.id for order in orders]
    rider_ids = [rider.id for rider in riders]
    try:
        async with sessions.begin() as db:
            db.add_all(users)
            await db.flush()
            db.add_all([restaurant, *riders])
            await db.flush()
            db.add_all(orders)
        try:
            yield DispatchScenario(sessions, *order_ids, *rider_ids)
        finally:
            async with sessions.begin() as db:
                await db.execute(
                    delete(DispatchOffer).where(DispatchOffer.order_id.in_(order_ids))
                )
                await db.execute(delete(Order).where(Order.id.in_(order_ids)))
                await db.execute(delete(Rider).where(Rider.id.in_(rider_ids)))
                await db.execute(
                    delete(Restaurant).where(Restaurant.id == restaurant.id)
                )
                await db.execute(
                    delete(User).where(User.id.in_([user.id for user in users]))
                )
    finally:
        await engine.dispose()


async def persisted_state(
    scenario: DispatchScenario,
) -> tuple[list[DispatchOffer], dict[UUID, int]]:
    order_ids = [scenario.first_order, scenario.second_order]
    rider_ids = [scenario.first_rider, scenario.second_rider]
    async with scenario.sessions() as db:
        offers = list(
            await db.scalars(
                select(DispatchOffer).where(DispatchOffer.order_id.in_(order_ids))
            )
        )
        riders = await db.scalars(select(Rider).where(Rider.id.in_(rider_ids)))
        return offers, {rider.id: rider.reserved_slots for rider in riders}


async def test_creating_offer_commits_one_reservation_and_a_30_second_expiration(
    scenario: DispatchScenario,
) -> None:
    locked_tables: list[str] = []

    def capture_row_lock(state: ORMExecuteState) -> None:
        sql = str(state.statement)
        if "FOR UPDATE" in sql:
            locked_tables.append(sql.split("FROM ", 1)[1].split()[0])

    before = datetime.now(UTC)
    async with scenario.sessions() as db:
        event.listen(db.sync_session, "do_orm_execute", capture_row_lock)
        offer = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
        assert not db.in_transaction()

    assert locked_tables == ["orders", "riders"]
    offers, reservations = await persisted_state(scenario)
    assert len(offers) == 1
    saved = offers[0]
    assert saved.id == offer.id
    assert saved.order_id == scenario.first_order
    assert saved.rider_id == scenario.first_rider
    assert saved.status is OfferStatus.PENDING
    assert saved.resolved_at is None
    assert before <= saved.created_at <= datetime.now(UTC)
    assert saved.expires_at - saved.created_at == timedelta(seconds=30)
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 0}


@pytest.mark.parametrize(
    ("case", "status_code", "error_code"),
    [
        ("not_ready", 409, "ORDER_NOT_DISPATCHABLE"),
        ("already_assigned", 409, "ORDER_NOT_DISPATCHABLE"),
        ("missing_order", 404, "ORDER_NOT_FOUND"),
        ("missing_rider", 404, "RIDER_NOT_FOUND"),
        ("unavailable_rider", 409, "RIDER_UNAVAILABLE"),
        ("at_active_capacity", 409, "RIDER_UNAVAILABLE"),
        ("at_reserved_capacity", 409, "RIDER_UNAVAILABLE"),
    ],
)
async def test_rejected_offer_leaves_no_new_reservation(
    scenario: DispatchScenario, case: str, status_code: int, error_code: str
) -> None:
    order_id, rider_id = scenario.first_order, scenario.first_rider
    async with scenario.sessions.begin() as db:
        order = await db.get_one(Order, order_id)
        rider = await db.get_one(Rider, rider_id)
        if case == "not_ready":
            order.status = OrderStatus.ACCEPTED
        if case == "already_assigned":
            order.rider_id = scenario.second_rider
        if case == "unavailable_rider":
            rider.is_available = False
        if case == "at_active_capacity":
            rider.active_orders = rider.capacity
        if case == "at_reserved_capacity":
            rider.reserved_slots = rider.capacity

    if case == "missing_order":
        order_id = uuid4()
    if case == "missing_rider":
        rider_id = uuid4()

    async with scenario.sessions() as db:
        with pytest.raises(APIError) as error:
            await create_dispatch_offer(db, order_id, rider_id)
        assert not db.in_transaction()
    assert error.value.status_code == status_code
    assert error.value.code == error_code
    offers, reservations = await persisted_state(scenario)
    assert offers == []
    assert reservations == {
        scenario.first_rider: int(case == "at_reserved_capacity"),
        scenario.second_rider: 0,
    }


async def test_repeated_offer_creation_returns_original_without_reserving_again(
    scenario: DispatchScenario,
) -> None:
    async with scenario.sessions() as db:
        first = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
        replay = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )

    assert replay.id == first.id
    assert replay.expires_at == first.expires_at
    offers, reservations = await persisted_state(scenario)
    assert [offer.id for offer in offers] == [first.id]
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 0}


async def test_concurrent_riders_for_same_order_create_one_pending_offer(
    scenario: DispatchScenario,
) -> None:
    ready = asyncio.Barrier(2)

    async def request(rider_id: UUID) -> DispatchOffer:
        async with scenario.sessions() as db:
            await ready.wait()
            return await create_dispatch_offer(db, scenario.first_order, rider_id)

    async with asyncio.timeout(10):
        first, second = await asyncio.gather(
            request(scenario.first_rider), request(scenario.second_rider)
        )

    assert first.id == second.id
    offers, reservations = await persisted_state(scenario)
    assert len(offers) == 1
    assert offers[0].status is OfferStatus.PENDING
    assert reservations[offers[0].rider_id] == 1
    assert sum(reservations.values()) == 1


async def test_concurrent_different_orders_cannot_reserve_the_same_last_slot(
    scenario: DispatchScenario,
) -> None:
    ready = asyncio.Barrier(2)

    async def request(order_id: UUID) -> DispatchOffer:
        async with scenario.sessions() as db:
            await ready.wait()
            return await create_dispatch_offer(db, order_id, scenario.first_rider)

    async with asyncio.timeout(10):
        results = await asyncio.gather(
            request(scenario.first_order),
            request(scenario.second_order),
            return_exceptions=True,
        )

    successes = [result for result in results if isinstance(result, DispatchOffer)]
    failures = [result for result in results if isinstance(result, APIError)]
    assert len(successes) == len(failures) == 1
    assert failures[0].code == "RIDER_UNAVAILABLE"
    offers, reservations = await persisted_state(scenario)
    assert [offer.id for offer in offers] == [successes[0].id]
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 0}


async def test_failure_after_flush_rolls_back_offer_and_reservation(
    scenario: DispatchScenario,
) -> None:
    def fail_commit(session: Session) -> None:
        offer = session.scalar(
            select(DispatchOffer).where(DispatchOffer.order_id == scenario.first_order)
        )
        assert offer is not None
        assert session.get_one(Rider, scenario.first_rider).reserved_slots == 1
        raise RuntimeError("injected failure before commit")

    async with scenario.sessions() as db:
        event.listen(db.sync_session, "before_commit", fail_commit, once=True)
        with pytest.raises(RuntimeError, match="injected failure before commit"):
            await create_dispatch_offer(db, scenario.first_order, scenario.first_rider)
        assert not db.in_transaction()

    offers, reservations = await persisted_state(scenario)
    assert offers == []
    assert reservations == {scenario.first_rider: 0, scenario.second_rider: 0}


async def test_postgres_rejects_duplicate_pending_offer_but_allows_offer_history(
    scenario: DispatchScenario,
) -> None:
    async with scenario.sessions() as db:
        pending = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
        expires_at = pending.expires_at
        with pytest.raises(IntegrityError, match="uq_dispatch_offers_pending_order"):
            async with db.begin():
                await db.execute(
                    insert(DispatchOffer).values(
                        order_id=scenario.first_order,
                        rider_id=scenario.second_rider,
                        expires_at=expires_at,
                    )
                )
        async with db.begin():
            await db.execute(
                insert(DispatchOffer).values(
                    order_id=scenario.first_order,
                    rider_id=scenario.second_rider,
                    status=OfferStatus.EXPIRED,
                    expires_at=expires_at,
                    resolved_at=expires_at,
                )
            )
    offers, _ = await persisted_state(scenario)
    assert {offer.status for offer in offers} == {
        OfferStatus.PENDING,
        OfferStatus.EXPIRED,
    }


@pytest.mark.parametrize(
    ("case", "constraint"),
    [
        ("invalid_expiration", "ck_dispatch_offers_valid_expiration"),
        ("missing_order", "dispatch_offers_order_id_fkey"),
        ("missing_rider", "dispatch_offers_rider_id_fkey"),
    ],
)
async def test_postgres_independently_validates_offer_records(
    scenario: DispatchScenario, case: str, constraint: str
) -> None:
    now = datetime.now(UTC)
    async with scenario.sessions() as db:
        with pytest.raises(IntegrityError, match=constraint):
            async with db.begin():
                await db.execute(
                    insert(DispatchOffer).values(
                        order_id=uuid4()
                        if case == "missing_order"
                        else scenario.first_order,
                        rider_id=uuid4()
                        if case == "missing_rider"
                        else scenario.first_rider,
                        created_at=now,
                        expires_at=now
                        if case == "invalid_expiration"
                        else now + timedelta(seconds=30),
                    )
                )


@pytest.mark.parametrize(
    ("reserved", "constraint"),
    [
        (2, "ck_riders_capacity_limit"),
        (-1, "ck_riders_non_negative_reserved_slots"),
    ],
)
async def test_postgres_independently_enforces_rider_reservation_limits(
    scenario: DispatchScenario, reserved: int, constraint: str
) -> None:
    async with scenario.sessions() as db:
        with pytest.raises(IntegrityError, match=constraint):
            async with db.begin():
                await db.execute(
                    update(Rider)
                    .where(Rider.id == scenario.first_rider)
                    .values(reserved_slots=reserved)
                )


async def test_dispatch_migration_repairs_old_downgrade_and_round_trips() -> None:
    url = os.getenv("TEST_DISPATCH_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DISPATCH_DATABASE_URL to a PostgreSQL test database")

    schema = f"dispatch_migration_{uuid4().hex}"
    parent_revision = "288db5b27eeb"
    revision = "c3a8731efa7b"
    isolated_url = make_url(url).update_query_dict(
        {"options": f"-csearch_path={schema}"}
    )
    engine = create_async_engine(url)

    async def migrate(*args: str) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            *args,
            env={
                **os.environ,
                "DATABASE_URL": isolated_url.render_as_string(hide_password=False),
            },
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await process.communicate()
        assert process.returncode == 0, output.decode()

    try:
        async with engine.begin() as connection:
            await connection.execute(CreateSchema(schema))
        try:
            await migrate("upgrade", parent_revision)
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        f"CREATE TYPE {schema}.offer_status AS ENUM "
                        "('PENDING', 'ACCEPTED', 'EXPIRED', 'CANCELLED')"
                    )
                )
            await migrate("upgrade", revision)
            await migrate("downgrade", parent_revision)
            async with engine.connect() as connection:
                result = await connection.execute(
                    text("SELECT to_regclass(:table), to_regtype(:enum)"),
                    {
                        "table": f"{schema}.dispatch_offers",
                        "enum": f"{schema}.offer_status",
                    },
                )
                assert tuple(result.one()) == (None, None)
            await migrate("upgrade", revision)
            await migrate("check")
        finally:
            async with engine.begin() as connection:
                await connection.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()

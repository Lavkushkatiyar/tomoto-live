import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from celery import Celery
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import delete, event, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import Settings
from app.core.exceptions import APIError
from app.db.session import get_db
from app.main import app
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token
from app.modules.dispatch import services as dispatch_services
from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.dispatch.services import (
    OfferExpirationResult,
    accept_dispatch_offer,
    create_dispatch_offer,
    dispatch_order,
    expire_dispatch_offer,
)
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.orders.schemas import OrderStatusUpdateRequest
from app.modules.orders.service import update_order_status
from app.modules.restaurants.models import Restaurant
from app.modules.riders.models import Rider
from app.modules.riders.schemas import RiderCoordinates
from app.modules.riders.service import (
    RIDERS_GEO_KEY,
    cleanup_offline_riders,
    find_nearby_available_riders,
    rider_heartbeat_key,
    store_rider_locations,
)
from app.workers import tasks
from app.workers.celery_app import DISPATCH_ORDER_TASK, RECONCILE_DISPATCH_TASK


@dataclass(frozen=True)
class DispatchScenario:
    sessions: async_sessionmaker[AsyncSession]
    first_order: UUID
    second_order: UUID
    first_rider: UUID
    second_rider: UUID
    restaurant_owner: UUID
    first_rider_user: UUID
    second_rider_user: UUID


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
            yield DispatchScenario(
                sessions=sessions,
                first_order=orders[0].id,
                second_order=orders[1].id,
                first_rider=riders[0].id,
                second_rider=riders[1].id,
                restaurant_owner=owner.id,
                first_rider_user=first.id,
                second_rider_user=second.id,
            )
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
            await migrate("upgrade", "57f1d0d65923")
            await migrate("downgrade", "3d8c109ff030")
            await migrate("upgrade", "head")
            await migrate("check")
        finally:
            async with engine.begin() as connection:
                await connection.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()


@pytest.fixture
async def dispatch_redis(scenario: DispatchScenario) -> AsyncIterator[Redis]:
    url = os.getenv("TEST_RIDER_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_RIDER_REDIS_URL to a disposable Redis instance")

    async with Redis.from_url(url, decode_responses=True) as redis:
        rider_ids = [scenario.first_rider, scenario.second_rider]
        try:
            await store_rider_locations(
                redis,
                [
                    (rider_ids[0], RiderCoordinates(lat=12.001, lng=77)),
                    (rider_ids[1], RiderCoordinates(lat=12.01, lng=77)),
                ],
            )
            yield redis
        finally:
            for rider_id in rider_ids:
                await redis.delete(
                    rider_heartbeat_key(rider_id), f"rider:{rider_id}:location"
                )
                await redis.zrem(RIDERS_GEO_KEY, str(rider_id))


async def test_concurrent_dispatch_jobs_choose_nearest_and_share_one_reservation(
    scenario: DispatchScenario, dispatch_redis: Redis
) -> None:
    async with asyncio.timeout(10):
        first, duplicate = await asyncio.gather(
            dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order),
            dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order),
        )

    assert first is not None
    assert duplicate == first
    replay = await dispatch_order(
        scenario.sessions, dispatch_redis, scenario.first_order
    )
    assert replay == first
    offers, reservations = await persisted_state(scenario)
    assert [(offer.id, offer.rider_id) for offer in offers] == [
        (first, scenario.first_rider)
    ]
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 0}


async def test_dispatch_tries_next_rider_when_capacity_changes_after_discovery(
    scenario: DispatchScenario,
    dispatch_redis: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def discover(
        db: AsyncSession, redis: Redis, coordinates: RiderCoordinates
    ) -> list[Rider]:
        riders = await find_nearby_available_riders(db, redis, coordinates)
        assert [rider.id for rider in riders] == [
            scenario.first_rider,
            scenario.second_rider,
        ]
        async with scenario.sessions() as competing_session:
            await create_dispatch_offer(
                competing_session, scenario.second_order, scenario.first_rider
            )
        return riders

    monkeypatch.setattr(
        "app.modules.dispatch.services.find_nearby_available_riders", discover
    )
    chosen = await dispatch_order(
        scenario.sessions, dispatch_redis, scenario.first_order
    )

    assert chosen is not None
    offers, reservations = await persisted_state(scenario)
    by_order = {offer.order_id: offer for offer in offers}
    assert by_order[scenario.first_order].id == chosen
    assert by_order[scenario.first_order].rider_id == scenario.second_rider
    assert by_order[scenario.second_order].rider_id == scenario.first_rider
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 1}


async def test_dispatch_returns_no_offer_when_all_nearby_riders_are_offline(
    scenario: DispatchScenario, dispatch_redis: Redis
) -> None:
    await dispatch_redis.delete(
        rider_heartbeat_key(scenario.first_rider),
        rider_heartbeat_key(scenario.second_rider),
    )
    assert (
        await dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order)
        is None
    )
    offers, reservations = await persisted_state(scenario)
    assert offers == []
    assert reservations == {scenario.first_rider: 0, scenario.second_rider: 0}


@pytest.fixture
async def dispatch_client(
    scenario: DispatchScenario,
    dispatch_redis: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncClient]:
    async def session_override() -> AsyncIterator[AsyncSession]:
        async with scenario.sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, session_override)
    monkeypatch.setattr(app.state, "redis", dispatch_redis, raising=False)
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        yield client


def auth_header(user_id: UUID, role: UserRole) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id, role)}"}


@pytest.mark.parametrize(
    ("initial", "target", "commit_failure", "status_code", "enqueued"),
    [
        pytest.param(
            OrderStatus.ACCEPTED, OrderStatus.READY, False, 200, True, id="ready"
        ),
        pytest.param(
            OrderStatus.PLACED,
            OrderStatus.READY,
            False,
            409,
            False,
            id="invalid-transition",
        ),
        pytest.param(
            OrderStatus.PLACED,
            OrderStatus.ACCEPTED,
            False,
            200,
            False,
            id="other-success",
        ),
        pytest.param(
            OrderStatus.ACCEPTED, OrderStatus.READY, True, 500, False, id="commit-fails"
        ),
    ],
)
async def test_dispatch_publish_depends_on_committed_ready_transition(
    scenario: DispatchScenario,
    dispatch_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    initial: OrderStatus,
    target: OrderStatus,
    commit_failure: bool,
    status_code: int,
    enqueued: bool,
) -> None:
    async with scenario.sessions.begin() as db:
        order = await db.get_one(Order, scenario.first_order)
        order.status = initial

    if commit_failure:

        def fail_commit(_: Session) -> None:
            raise RuntimeError("injected commit failure")

        async def failing_session() -> AsyncIterator[AsyncSession]:
            async with scenario.sessions() as db:
                event.listen(db.sync_session, "before_commit", fail_commit, once=True)
                yield db

        monkeypatch.setitem(app.dependency_overrides, get_db, failing_session)

    published: list[tuple[str, list[str], bool]] = []

    async def publish(_: object, name: str, *, args: list[str], retry: bool) -> None:
        async with scenario.sessions() as independent_session:
            committed = await independent_session.get_one(Order, scenario.first_order)
            assert committed.status is OrderStatus.READY
        published.append((name, args, retry))

    monkeypatch.setattr("app.modules.orders.router.run_in_threadpool", publish)
    response = await dispatch_client.post(
        f"/api/orders/{scenario.first_order}/status",
        json={"status": target.value},
        headers=auth_header(scenario.restaurant_owner, UserRole.RESTAURANT),
    )

    assert response.status_code == status_code, response.text
    assert published == (
        [(DISPATCH_ORDER_TASK, [str(scenario.first_order)], False)] if enqueued else []
    )
    async with scenario.sessions() as db:
        saved = await db.get_one(Order, scenario.first_order)
        assert saved.status is (target if status_code == 200 else initial)


@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        ("anonymous", 401),
        ("restaurant", 403),
        ("other_rider", 403),
        ("missing_rider", 404),
        ("owner", 200),
    ],
)
async def test_rider_offers_endpoint_requires_rider_profile_ownership(
    scenario: DispatchScenario, dispatch_client: AsyncClient, caller: str, expected: int
) -> None:
    rider_id = uuid4() if caller == "missing_rider" else scenario.first_rider
    headers = {
        "anonymous": {},
        "restaurant": auth_header(scenario.restaurant_owner, UserRole.RESTAURANT),
        "other_rider": auth_header(scenario.second_rider_user, UserRole.RIDER),
    }.get(caller, auth_header(scenario.first_rider_user, UserRole.RIDER))

    response = await dispatch_client.get(
        f"/api/riders/{rider_id}/offers", headers=headers
    )

    assert response.status_code == expected, response.text
    if expected == 200:
        assert response.json() == {"offers": []}


async def test_rider_offers_returns_only_valid_pending_offers_in_evaluator_format(
    scenario: DispatchScenario, dispatch_client: AsyncClient
) -> None:
    async with scenario.sessions() as db:
        valid = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
    now = datetime.now(UTC)
    async with scenario.sessions.begin() as db:
        db.add_all(
            [
                DispatchOffer(
                    order_id=scenario.first_order,
                    rider_id=scenario.first_rider,
                    status=offer_status,
                    created_at=now - timedelta(seconds=10),
                    expires_at=now + timedelta(seconds=20),
                    resolved_at=now,
                )
                for offer_status in (
                    OfferStatus.EXPIRED,
                    OfferStatus.ACCEPTED,
                    OfferStatus.CANCELLED,
                )
            ]
            + [
                DispatchOffer(
                    order_id=scenario.second_order,
                    rider_id=scenario.first_rider,
                    status=OfferStatus.PENDING,
                    created_at=now - timedelta(seconds=40),
                    expires_at=now - timedelta(seconds=10),
                )
            ]
        )
    headers = auth_header(scenario.first_rider_user, UserRole.RIDER)
    path = f"/api/riders/{scenario.first_rider}/offers"
    response = await dispatch_client.get(path, headers=headers)

    assert response.status_code == 200
    assert response.json() == {
        "offers": [{"offer_id": str(valid.id), "order_id": str(scenario.first_order)}]
    }

    async with scenario.sessions.begin() as db:
        order = await db.get_one(Order, scenario.first_order)
        order.status = OrderStatus.CANCELLED
    response = await dispatch_client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.json() == {"offers": []}


@pytest.mark.parametrize(
    "restart_cycle", [False, True], ids=["next-rider", "next-cycle"]
)
async def test_real_celery_worker_redispatches_after_expiration_or_cooldown(
    scenario: DispatchScenario, dispatch_redis: Redis, restart_cycle: bool
) -> None:
    database_url = os.environ["TEST_DISPATCH_DATABASE_URL"]
    redis_url = os.environ["TEST_RIDER_REDIS_URL"]
    queue = f"dispatch-verification-{uuid4()}"
    producer = Celery("dispatch_verification", broker=redis_url, backend=redis_url)
    if restart_cycle:
        await seed_expired_cycle(scenario, scenario.first_rider, scenario.second_rider)
        async with scenario.sessions.begin() as db:
            order = await db.get_one(Order, scenario.first_order)
            order.dispatch_retry_at = datetime.now(UTC) - timedelta(seconds=1)
            other_order = await db.get_one(Order, scenario.second_order)
            other_order.status = OrderStatus.CANCELLED
        expected_result = None
    else:
        async with scenario.sessions() as db:
            original = await create_dispatch_offer(
                db, scenario.first_order, scenario.first_rider
            )
            async with db.begin():
                now = datetime.now(UTC)
                original.created_at = now - timedelta(seconds=31)
                original.expires_at = now - timedelta(seconds=1)
        expected_result = str(original.id)

    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        (
            "import sys; from app.workers.celery_app import celery_app; "
            "celery_app.conf.task_default_queue = sys.argv[1]; "
            "celery_app.worker_main(sys.argv[2:])"
        ),
        queue,
        "worker",
        "--pool=solo",
        "--loglevel=WARNING",
        "--without-gossip",
        "--without-mingle",
        "--without-heartbeat",
        "--queues",
        queue,
        env={**os.environ, "DATABASE_URL": database_url, "REDIS_URL": redis_url},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    def submit_job() -> None:
        result = producer.send_task(
            RECONCILE_DISPATCH_TASK if restart_cycle else DISPATCH_ORDER_TASK,
            args=[] if restart_cycle else [str(scenario.first_order)],
            queue=queue,
        )
        try:
            assert result.get(timeout=15) == expected_result
        finally:
            result.forget()

    try:
        await asyncio.to_thread(submit_job)
        expected_count = 3 if restart_cycle else 2
        async with asyncio.timeout(15):
            while True:
                offers, reservations = await persisted_state(scenario)
                if len(offers) == expected_count:
                    break
                await asyncio.sleep(0.1)
        pending = [offer for offer in offers if offer.status is OfferStatus.PENDING]
        expected_rider = (
            scenario.first_rider if restart_cycle else scenario.second_rider
        )
        assert [
            (offer.rider_id, offer.order_id, offer.dispatch_cycle) for offer in pending
        ] == [(expected_rider, scenario.first_order, 2 if restart_cycle else 1)]
        assert (
            sum(offer.status is OfferStatus.EXPIRED for offer in offers)
            == expected_count - 1
        )
        assert reservations[expected_rider] == sum(reservations.values()) == 1
    finally:
        if worker.returncode is None:
            worker.terminate()
        try:
            async with asyncio.timeout(5):
                output, _ = await worker.communicate()
        except TimeoutError:
            worker.kill()
            output, _ = await worker.communicate()
        await asyncio.to_thread(producer.close)
        if output:
            print(output.decode())


async def prepare_expiration(
    scenario: DispatchScenario, monkeypatch: pytest.MonkeyPatch, *, due: bool
) -> DispatchOffer:
    async with scenario.sessions() as db:
        offer = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )

    clock = Mock(wraps=datetime)
    clock.now.return_value = (
        offer.expires_at if due else offer.expires_at - timedelta(microseconds=1)
    )
    monkeypatch.setattr("app.modules.dispatch.services.datetime", clock)
    return offer


async def read_expiration_state(
    scenario: DispatchScenario, offer_id: UUID
) -> tuple[DispatchOffer, Order, Rider]:
    async with scenario.sessions() as db:
        return (
            await db.get_one(DispatchOffer, offer_id),
            await db.get_one(Order, scenario.first_order),
            await db.get_one(Rider, scenario.first_rider),
        )


@pytest.mark.parametrize("ready", [True, False], ids=["ready-order", "cancelled-order"])
async def test_expiration_releases_slot_and_only_redispatches_ready_orders(
    scenario: DispatchScenario, monkeypatch: pytest.MonkeyPatch, ready: bool
) -> None:
    offer = await prepare_expiration(scenario, monkeypatch, due=True)
    async with scenario.sessions() as db:
        if not ready:
            async with db.begin():
                order = await db.get_one(Order, scenario.first_order)
                order.status = OrderStatus.CANCELLED
        result = await expire_dispatch_offer(db, offer.id)

    assert result == OfferExpirationResult(
        redispatch_order_id=scenario.first_order if ready else None
    )
    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert saved.status is OfferStatus.EXPIRED
    assert saved.resolved_at == offer.expires_at
    assert order.rider_id is None
    assert rider.reserved_slots == 0
    assert rider.active_orders == 0


async def test_expiration_before_deadline_returns_retry_without_releasing_slot(
    scenario: DispatchScenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer = await prepare_expiration(scenario, monkeypatch, due=False)
    async with scenario.sessions() as db:
        result = await expire_dispatch_offer(db, offer.id)

    assert result == OfferExpirationResult(retry_at=offer.expires_at)
    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert saved.status is OfferStatus.PENDING
    assert saved.resolved_at is None
    assert order.rider_id is None
    assert rider.reserved_slots == 1
    assert rider.active_orders == 0


@pytest.mark.parametrize("terminal", [OfferStatus.ACCEPTED, OfferStatus.CANCELLED])
async def test_expiration_leaves_already_resolved_offers_unchanged(
    scenario: DispatchScenario, monkeypatch: pytest.MonkeyPatch, terminal: OfferStatus
) -> None:
    offer = await prepare_expiration(scenario, monkeypatch, due=True)
    original_resolution = offer.expires_at - timedelta(seconds=1)
    async with scenario.sessions() as db:
        async with db.begin():
            saved = await db.get_one(DispatchOffer, offer.id)
            rider = await db.get_one(Rider, scenario.first_rider)
            order = await db.get_one(Order, scenario.first_order)
            saved.status = terminal
            saved.resolved_at = original_resolution
            rider.reserved_slots = 0
            if terminal is OfferStatus.ACCEPTED:
                rider.active_orders = 1
                order.rider_id = rider.id
        result = await expire_dispatch_offer(db, offer.id)

    assert result == OfferExpirationResult()
    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert saved.status is terminal
    assert saved.resolved_at == original_resolution
    assert order.rider_id == (rider.id if terminal is OfferStatus.ACCEPTED else None)
    assert rider.active_orders == int(terminal is OfferStatus.ACCEPTED)
    assert rider.reserved_slots == 0


async def test_concurrent_duplicate_expiration_releases_one_reservation(
    scenario: DispatchScenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer = await prepare_expiration(scenario, monkeypatch, due=True)
    barrier = asyncio.Barrier(2)

    async def run_expiration() -> OfferExpirationResult:
        async with scenario.sessions() as db:
            await barrier.wait()
            return await expire_dispatch_offer(db, offer.id)

    async with asyncio.timeout(10):
        results = await asyncio.gather(run_expiration(), run_expiration())

    assert (
        results.count(OfferExpirationResult(redispatch_order_id=scenario.first_order))
        == 1
    )
    assert results.count(OfferExpirationResult()) == 1
    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert saved.status is OfferStatus.EXPIRED
    assert saved.resolved_at == offer.expires_at
    assert order.rider_id is None
    assert (rider.reserved_slots, rider.active_orders) == (0, 0)


@pytest.mark.parametrize("due", [False, True], ids=["before-deadline", "at-deadline"])
async def test_concurrent_acceptance_and_expiration_leave_consistent_state(
    scenario: DispatchScenario, monkeypatch: pytest.MonkeyPatch, due: bool
) -> None:
    offer = await prepare_expiration(scenario, monkeypatch, due=due)
    barrier = asyncio.Barrier(2)

    async def run_acceptance() -> str | None:
        async with scenario.sessions() as db:
            user = await db.get_one(User, scenario.first_rider_user)
            await barrier.wait()
            try:
                await accept_dispatch_offer(db, scenario.first_rider, offer.id, user)
            except APIError as error:
                assert error.status_code == 409
                return error.code
            return None

    async def run_expiration() -> OfferExpirationResult:
        async with scenario.sessions() as db:
            await barrier.wait()
            return await expire_dispatch_offer(db, offer.id)

    async with asyncio.timeout(10):
        acceptance_error, result = await asyncio.gather(
            run_acceptance(), run_expiration()
        )

    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert rider.reserved_slots == 0
    assert saved.resolved_at is not None
    if due:
        assert acceptance_error in {"OFFER_EXPIRED", "OFFER_NOT_PENDING"}
        assert result == OfferExpirationResult(redispatch_order_id=scenario.first_order)
        assert saved.status is OfferStatus.EXPIRED
        assert order.rider_id is None
        assert rider.active_orders == 0
    else:
        assert acceptance_error is None
        assert result in {
            OfferExpirationResult(),
            OfferExpirationResult(retry_at=offer.expires_at),
        }
        assert saved.status is OfferStatus.ACCEPTED
        assert order.rider_id == scenario.first_rider
        assert rider.active_orders == 1


async def test_dispatch_excludes_previous_expirations_only_for_the_same_order(
    scenario: DispatchScenario, dispatch_redis: Redis
) -> None:
    now = datetime.now(UTC)
    async with scenario.sessions.begin() as db:
        db.add_all(
            [
                DispatchOffer(
                    order_id=scenario.first_order,
                    rider_id=rider_id,
                    status=OfferStatus.EXPIRED,
                    created_at=now - timedelta(seconds=31),
                    expires_at=now - timedelta(seconds=1),
                    resolved_at=now,
                )
                for rider_id in (scenario.first_rider, scenario.second_rider)
            ]
        )

    assert (
        await dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order)
        is None
    )
    second_offer_id = await dispatch_order(
        scenario.sessions, dispatch_redis, scenario.second_order
    )

    assert second_offer_id is not None
    offers, reservations = await persisted_state(scenario)
    assert [
        (offer.id, offer.rider_id)
        for offer in offers
        if offer.status == OfferStatus.PENDING
    ] == [(second_offer_id, scenario.first_rider)]
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 0}


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("anonymous", 401),
        ("other_rider", 403),
        ("wrong_profile", 403),
        ("missing_offer", 404),
        ("expired", 409),
    ],
)
async def test_offer_acceptance_rejections_preserve_order_and_reservation(
    scenario: DispatchScenario,
    dispatch_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    expected: int,
) -> None:
    offer = await prepare_expiration(scenario, monkeypatch, due=case == "expired")
    rider_id = (
        scenario.second_rider if case == "wrong_profile" else scenario.first_rider
    )
    actor = (
        scenario.second_rider_user
        if case in {"other_rider", "wrong_profile"}
        else scenario.first_rider_user
    )
    offer_id = uuid4() if case == "missing_offer" else offer.id

    response = await dispatch_client.post(
        f"/api/riders/{rider_id}/offers/{offer_id}/accept",
        headers={} if case == "anonymous" else auth_header(actor, UserRole.RIDER),
    )

    assert response.status_code == expected, response.text
    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert saved.status is OfferStatus.PENDING
    assert saved.resolved_at is None
    assert order.rider_id is None
    assert (rider.reserved_slots, rider.active_orders) == (1, 0)


async def test_acceptance_retry_does_not_increment_active_orders_twice(
    scenario: DispatchScenario,
    dispatch_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offer = await prepare_expiration(scenario, monkeypatch, due=False)
    path = f"/api/riders/{scenario.first_rider}/offers/{offer.id}/accept"
    headers = auth_header(scenario.first_rider_user, UserRole.RIDER)
    first = await dispatch_client.post(path, headers=headers)
    second = await dispatch_client.post(path, headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["rider_id"] == str(scenario.first_rider)
    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert saved.status is OfferStatus.ACCEPTED
    assert order.rider_id == scenario.first_rider
    assert (rider.reserved_slots, rider.active_orders) == (0, 1)


async def test_postgres_rejects_second_accepted_offer_for_the_same_order(
    scenario: DispatchScenario,
) -> None:
    now = datetime.now(UTC)
    async with scenario.sessions() as db:
        async with db.begin():
            await db.execute(
                insert(DispatchOffer).values(
                    order_id=scenario.first_order,
                    rider_id=scenario.first_rider,
                    status=OfferStatus.ACCEPTED,
                    created_at=now - timedelta(seconds=1),
                    expires_at=now + timedelta(seconds=29),
                    resolved_at=now,
                )
            )
        with pytest.raises(IntegrityError, match="uq_dispatch_offers_accepted_order"):
            async with db.begin():
                await db.execute(
                    insert(DispatchOffer).values(
                        order_id=scenario.first_order,
                        rider_id=scenario.second_rider,
                        status=OfferStatus.ACCEPTED,
                        created_at=now - timedelta(seconds=1),
                        expires_at=now + timedelta(seconds=29),
                        resolved_at=now,
                    )
                )

    offers, _ = await persisted_state(scenario)
    assert [(offer.status, offer.rider_id) for offer in offers] == [
        (OfferStatus.ACCEPTED, scenario.first_rider)
    ]


async def accept_scenario_offer(
    scenario: DispatchScenario, offer: DispatchOffer
) -> None:
    async with scenario.sessions() as db:
        rider = await db.get_one(User, scenario.first_rider_user)
        await accept_dispatch_offer(db, scenario.first_rider, offer.id, rider)


async def change_scenario_status(
    db: AsyncSession,
    scenario: DispatchScenario,
    status: OrderStatus,
    *,
    by_rider: bool = False,
) -> None:
    user_id = scenario.first_rider_user if by_rider else scenario.restaurant_owner
    user = await db.get_one(User, user_id)
    await update_order_status(
        db, scenario.first_order, user, OrderStatusUpdateRequest(status=status)
    )


@pytest.mark.parametrize("final_status", [OrderStatus.DELIVERED, OrderStatus.CANCELLED])
async def test_assigned_order_releases_active_capacity_once_on_terminal_transition(
    scenario: DispatchScenario, final_status: OrderStatus
) -> None:
    async with scenario.sessions.begin() as db:
        rider = await db.get_one(Rider, scenario.first_rider)
        rider.capacity = 2

    async with scenario.sessions() as db:
        first = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
        second = await create_dispatch_offer(
            db, scenario.second_order, scenario.first_rider
        )
    await accept_scenario_offer(scenario, first)
    await accept_scenario_offer(scenario, second)

    by_rider = final_status is OrderStatus.DELIVERED
    async with scenario.sessions() as db, scenario.sessions() as stale_session:
        if by_rider:
            await change_scenario_status(
                db, scenario, OrderStatus.PICKED_UP, by_rider=True
            )
        stale_order = await stale_session.get_one(Order, scenario.first_order)
        await stale_session.commit()
        assert stale_order.status is not final_status
        await change_scenario_status(db, scenario, final_status, by_rider=by_rider)
        with pytest.raises(APIError) as repeated:
            await change_scenario_status(
                stale_session, scenario, final_status, by_rider=by_rider
            )
        assert repeated.value.code == "INVALID_STATUS_TRANSITION"

    saved, order, rider = await read_expiration_state(scenario, first.id)
    assert order.status is final_status
    assert order.rider_id == rider.id
    assert saved.status is OfferStatus.ACCEPTED
    assert (rider.active_orders, rider.reserved_slots) == (1, 0)

    async with scenario.sessions() as db:
        unrelated = await db.get_one(Order, scenario.second_order)
        assert unrelated.status is OrderStatus.READY
        assert unrelated.rider_id == rider.id


async def test_cancellation_releases_only_the_pending_reservation_for_that_order(
    scenario: DispatchScenario,
) -> None:
    async with scenario.sessions.begin() as db:
        rider = await db.get_one(Rider, scenario.first_rider)
        rider.capacity = 2

    async with scenario.sessions() as db:
        first = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
        second = await create_dispatch_offer(
            db, scenario.second_order, scenario.first_rider
        )
        first_id, second_id = first.id, second.id
        await change_scenario_status(db, scenario, OrderStatus.CANCELLED)
        with pytest.raises(APIError) as repeated:
            await change_scenario_status(db, scenario, OrderStatus.CANCELLED)
        assert repeated.value.code == "INVALID_STATUS_TRANSITION"

    saved, order, rider = await read_expiration_state(scenario, first_id)
    assert order.status is OrderStatus.CANCELLED
    assert order.rider_id is None
    assert saved.status is OfferStatus.CANCELLED
    assert saved.resolved_at is not None
    assert (rider.active_orders, rider.reserved_slots) == (0, 1)
    async with scenario.sessions() as db:
        assert (
            await db.get_one(DispatchOffer, second_id)
        ).status is OfferStatus.PENDING


async def test_concurrent_cancellation_and_acceptance_preserve_assignment_and_capacity(
    scenario: DispatchScenario,
) -> None:
    async with scenario.sessions() as db:
        offer = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
    ready = asyncio.Barrier(2)

    async def cancel() -> None:
        async with scenario.sessions() as db:
            await ready.wait()
            await change_scenario_status(db, scenario, OrderStatus.CANCELLED)

    async def accept() -> str | None:
        async with scenario.sessions() as db:
            user = await db.get_one(User, scenario.first_rider_user)
            await ready.wait()
            try:
                await accept_dispatch_offer(db, scenario.first_rider, offer.id, user)
            except APIError as error:
                assert error.status_code == 409
                return error.code
            return None

    async with asyncio.timeout(10):
        _, acceptance_error = await asyncio.gather(cancel(), accept())

    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert order.status is OrderStatus.CANCELLED
    assert saved.resolved_at is not None
    assert (rider.active_orders, rider.reserved_slots) == (0, 0)
    if acceptance_error is None:
        assert saved.status is OfferStatus.ACCEPTED
        assert order.rider_id == rider.id
    else:
        assert acceptance_error == "OFFER_NOT_PENDING"
        assert saved.status is OfferStatus.CANCELLED
        assert order.rider_id is None


async def test_concurrent_cancellation_and_expiration_release_only_one_slot(
    scenario: DispatchScenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with scenario.sessions.begin() as db:
        rider = await db.get_one(Rider, scenario.first_rider)
        rider.capacity = 2

    offer = await prepare_expiration(scenario, monkeypatch, due=True)
    async with scenario.sessions() as db:
        unrelated = await create_dispatch_offer(
            db, scenario.second_order, scenario.first_rider
        )
    ready = asyncio.Barrier(2)

    async def cancel() -> None:
        async with scenario.sessions() as db:
            await ready.wait()
            await change_scenario_status(db, scenario, OrderStatus.CANCELLED)

    async def expire() -> OfferExpirationResult:
        async with scenario.sessions() as db:
            await ready.wait()
            return await expire_dispatch_offer(db, offer.id)

    async with asyncio.timeout(10):
        _, expiry_result = await asyncio.gather(cancel(), expire())

    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert order.status is OrderStatus.CANCELLED
    assert order.rider_id is None
    assert saved.resolved_at is not None
    assert (rider.active_orders, rider.reserved_slots) == (0, 1)
    if saved.status is OfferStatus.EXPIRED:
        assert expiry_result == OfferExpirationResult(redispatch_order_id=order.id)
    else:
        assert saved.status is OfferStatus.CANCELLED
        assert expiry_result == OfferExpirationResult()
    async with scenario.sessions() as db:
        assert (
            await db.get_one(DispatchOffer, unrelated.id)
        ).status is OfferStatus.PENDING


@pytest.mark.parametrize(
    "assigned", [False, True], ids=["pending-reservation", "active-assignment"]
)
async def test_invalid_terminal_status_transition_does_not_release_capacity(
    scenario: DispatchScenario, assigned: bool
) -> None:
    async with scenario.sessions() as db:
        offer = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )
    if assigned:
        await accept_scenario_offer(scenario, offer)

    async with scenario.sessions() as db:
        with pytest.raises(APIError) as error:
            await change_scenario_status(db, scenario, OrderStatus.DELIVERED)
        assert error.value.code == "INVALID_STATUS_TRANSITION"

    saved, order, rider = await read_expiration_state(scenario, offer.id)
    assert order.status is OrderStatus.READY
    assert order.rider_id == (rider.id if assigned else None)
    assert saved.status is (OfferStatus.ACCEPTED if assigned else OfferStatus.PENDING)
    assert (rider.active_orders, rider.reserved_slots) == (
        (1, 0) if assigned else (0, 1)
    )


async def test_reconciliation_finds_due_offers_and_ready_orders_without_offers(
    scenario: DispatchScenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def fixture_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
        yield scenario.sessions

    monkeypatch.setattr(tasks, "worker_sessions", fixture_sessions)
    async with scenario.sessions() as db:
        offer = await create_dispatch_offer(
            db, scenario.first_order, scenario.first_rider
        )

    expired_offers, ready_orders = await tasks.collect_reconciliation_work()
    assert offer.id not in expired_offers
    assert scenario.first_order not in ready_orders
    assert scenario.second_order in ready_orders

    async with scenario.sessions.begin() as db:
        pending = await db.get_one(DispatchOffer, offer.id)
        second = await db.get_one(Order, scenario.second_order)
        now = datetime.now(UTC)
        pending.created_at = now - timedelta(seconds=31)
        pending.expires_at = now - timedelta(seconds=1)
        second.dispatch_retry_at = now + timedelta(seconds=30)

    expired_offers, ready_orders = await tasks.collect_reconciliation_work()
    assert offer.id in expired_offers
    assert scenario.first_order not in ready_orders
    assert scenario.second_order not in ready_orders

    async with scenario.sessions.begin() as db:
        second = await db.get_one(Order, scenario.second_order)
        second.dispatch_retry_at = datetime.now(UTC) - timedelta(seconds=1)

    _, ready_orders = await tasks.collect_reconciliation_work()
    assert scenario.second_order in ready_orders


async def test_geo_cleanup_removes_offline_rider_and_keeps_online_rider(
    scenario: DispatchScenario, dispatch_redis: Redis
) -> None:
    await dispatch_redis.delete(rider_heartbeat_key(scenario.first_rider))

    await cleanup_offline_riders(dispatch_redis)

    offline, online = await dispatch_redis.geopos(
        RIDERS_GEO_KEY, str(scenario.first_rider), str(scenario.second_rider)
    )
    assert offline is None
    assert online is not None


async def seed_expired_cycle(scenario: DispatchScenario, *rider_ids: UUID) -> None:
    now = datetime.now(UTC)
    async with scenario.sessions.begin() as db:
        db.add_all(
            [
                DispatchOffer(
                    order_id=scenario.first_order,
                    rider_id=rider_id,
                    dispatch_cycle=1,
                    status=OfferStatus.EXPIRED,
                    created_at=now - timedelta(seconds=31),
                    expires_at=now - timedelta(seconds=1),
                    resolved_at=now,
                )
                for rider_id in rider_ids
            ]
        )


async def read_dispatch_cycle(
    scenario: DispatchScenario,
) -> tuple[int, datetime | None]:
    async with scenario.sessions() as db:
        order = await db.get_one(Order, scenario.first_order)
        return order.dispatch_cycle, order.dispatch_retry_at


async def test_stale_candidate_cannot_reserve_capacity_in_locked_offer_creation(
    scenario: DispatchScenario,
) -> None:
    await seed_expired_cycle(scenario, scenario.first_rider)
    async with scenario.sessions() as db:
        with pytest.raises(APIError) as stale:
            await create_dispatch_offer(db, scenario.first_order, scenario.first_rider)
        assert stale.value.code == "RIDER_OFFER_EXPIRED_IN_CYCLE"

    offers, reservations = await persisted_state(scenario)
    assert [offer.status for offer in offers] == [OfferStatus.EXPIRED]
    assert reservations == {scenario.first_rider: 0, scenario.second_rider: 0}


async def test_dispatch_skips_expired_rider_in_current_cycle(
    scenario: DispatchScenario, dispatch_redis: Redis
) -> None:
    await seed_expired_cycle(scenario, scenario.first_rider)

    chosen_id = await dispatch_order(
        scenario.sessions, dispatch_redis, scenario.first_order
    )

    offers, reservations = await persisted_state(scenario)
    pending = [offer for offer in offers if offer.status is OfferStatus.PENDING]
    assert [(offer.id, offer.rider_id, offer.dispatch_cycle) for offer in pending] == [
        (chosen_id, scenario.second_rider, 1)
    ]
    assert await read_dispatch_cycle(scenario) == (1, None)
    assert reservations == {scenario.first_rider: 0, scenario.second_rider: 1}


async def test_stale_discovery_result_falls_back_to_next_eligible_rider(
    scenario: DispatchScenario, dispatch_redis: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[UUID] = []

    async def create_after_discovery(
        db: AsyncSession, order_id: UUID, rider_id: UUID
    ) -> DispatchOffer:
        attempts.append(rider_id)
        if rider_id == scenario.first_rider:
            async with scenario.sessions() as competing_db:
                competing = await create_dispatch_offer(
                    competing_db, order_id, rider_id
                )
                async with competing_db.begin():
                    now = datetime.now(UTC)
                    competing.created_at = now - timedelta(seconds=31)
                    competing.expires_at = now - timedelta(seconds=1)
                await expire_dispatch_offer(competing_db, competing.id)
        return await create_dispatch_offer(db, order_id, rider_id)

    monkeypatch.setattr(
        dispatch_services, "create_dispatch_offer", create_after_discovery
    )
    chosen_id = await dispatch_order(
        scenario.sessions, dispatch_redis, scenario.first_order
    )

    assert attempts == [scenario.first_rider, scenario.second_rider]
    offers, reservations = await persisted_state(scenario)
    pending = [offer for offer in offers if offer.status is OfferStatus.PENDING]
    assert [(offer.id, offer.rider_id) for offer in pending] == [
        (chosen_id, scenario.second_rider)
    ]
    assert reservations == {scenario.first_rider: 0, scenario.second_rider: 1}


@pytest.mark.parametrize("cooldown_seconds", [30, 12])
async def test_dispatch_persists_cooldown_across_worker_restarts_and_reuses_riders(
    scenario: DispatchScenario,
    dispatch_redis: Redis,
    monkeypatch: pytest.MonkeyPatch,
    cooldown_seconds: int,
) -> None:
    if cooldown_seconds != 30:
        monkeypatch.setattr(
            dispatch_services,
            "get_settings",
            lambda: Settings(dispatch_cycle_cooldown_seconds=cooldown_seconds),
        )
    await seed_expired_cycle(scenario, scenario.first_rider, scenario.second_rider)
    start = datetime.now(UTC)
    clock = Mock(wraps=datetime)
    clock.now.return_value = start
    monkeypatch.setattr(dispatch_services, "datetime", clock)

    assert (
        await dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order)
        is None
    )
    cycle, retry_at = await read_dispatch_cycle(scenario)
    assert cycle == 1
    assert retry_at is not None
    assert retry_at == start + timedelta(seconds=cooldown_seconds)

    # A fresh engine and session pool have no memory of the previous worker.
    restarted_engine = create_async_engine(os.environ["TEST_DISPATCH_DATABASE_URL"])
    restarted_sessions = async_sessionmaker(restarted_engine, expire_on_commit=False)
    try:
        clock.now.return_value = retry_at - timedelta(microseconds=1)
        assert (
            await dispatch_order(
                restarted_sessions, dispatch_redis, scenario.first_order
            )
            is None
        )
        assert await read_dispatch_cycle(scenario) == (1, retry_at)
        _, reservations = await persisted_state(scenario)
        assert reservations == {scenario.first_rider: 0, scenario.second_rider: 0}

        clock.now.return_value = retry_at
        chosen_id = await dispatch_order(
            restarted_sessions, dispatch_redis, scenario.first_order
        )
    finally:
        await restarted_engine.dispose()

    assert await read_dispatch_cycle(scenario) == (2, None)
    offers, reservations = await persisted_state(scenario)
    historical = [offer for offer in offers if offer.dispatch_cycle == 1]
    assert len(historical) == 2
    assert all(offer.status is OfferStatus.EXPIRED for offer in historical)
    current = [offer for offer in offers if offer.dispatch_cycle == 2]
    assert [(offer.id, offer.rider_id) for offer in current] == [
        (chosen_id, scenario.first_rider)
    ]
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 0}


async def test_concurrent_dispatch_workers_start_only_one_new_cycle(
    scenario: DispatchScenario, dispatch_redis: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_expired_cycle(scenario, scenario.first_rider, scenario.second_rider)
    assert (
        await dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order)
        is None
    )
    _, retry_at = await read_dispatch_cycle(scenario)
    assert retry_at is not None
    clock = Mock(wraps=datetime)
    clock.now.return_value = retry_at
    monkeypatch.setattr(dispatch_services, "datetime", clock)
    ready = asyncio.Barrier(2)
    prepare = dispatch_services.prepare_dispatch_candidates

    async def synchronize_cycle_lock(
        db: AsyncSession, order_id: UUID, rider_ids: list[UUID]
    ) -> tuple[UUID | None, list[UUID]]:
        await ready.wait()
        return await prepare(db, order_id, rider_ids)

    monkeypatch.setattr(
        dispatch_services, "prepare_dispatch_candidates", synchronize_cycle_lock
    )
    async with asyncio.timeout(10):
        first_id, second_id = await asyncio.gather(
            dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order),
            dispatch_order(scenario.sessions, dispatch_redis, scenario.first_order),
        )

    assert first_id is not None
    assert first_id == second_id
    assert await read_dispatch_cycle(scenario) == (2, None)
    offers, reservations = await persisted_state(scenario)
    assert len(offers) == 3
    assert [
        (offer.id, offer.dispatch_cycle)
        for offer in offers
        if offer.status is OfferStatus.PENDING
    ] == [(first_id, 2)]
    assert reservations == {scenario.first_rider: 1, scenario.second_rider: 0}

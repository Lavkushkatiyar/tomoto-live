import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.exceptions import APIError
from app.core.redis import get_redis
from app.db.session import get_db
from app.main import app
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token
from app.modules.evaluation.schemas import ActorGenerationRequest, Coordinates
from app.modules.evaluation.service import generate_actors
from app.modules.riders.models import Rider
from app.modules.riders.router import accept_offer
from app.modules.riders.schemas import RiderCoordinates
from app.modules.riders.service import (
    RIDERS_GEO_KEY,
    get_latest_rider_location,
    store_rider_locations,
)
from app.modules.tracking.enums import TrackingEventType

BODY = b'{"lat":12.9352,"lng":77.6245}'


@pytest.fixture
def redis_mock(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    redis = MagicMock(spec=Redis)
    pipeline = redis.pipeline.return_value
    pipeline.__aenter__.return_value = pipeline
    pipeline.execute = AsyncMock()
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis)
    return redis


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    session = AsyncMock()
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: session)
    return session


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


def rider_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


async def test_accept_offer_publishes_rider_assigned_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rider_id = uuid4()
    offer_id = uuid4()
    user = User(id=uuid4(), role=UserRole.RIDER, is_active=True)
    response = SimpleNamespace(id=uuid4())
    accept = AsyncMock(return_value=response)
    publish = AsyncMock()
    redis = AsyncMock()
    monkeypatch.setattr("app.modules.riders.router.accept_dispatch_offer", accept)
    monkeypatch.setattr("app.modules.riders.router.publish_tracking_event", publish)

    result = await accept_offer(rider_id, offer_id, user, AsyncMock(), redis)

    assert result is response
    accept.assert_awaited_once()
    publish.assert_awaited_once_with(
        redis,
        response.id,
        TrackingEventType.RIDER_ASSIGNED,
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("owner", 204),
        ("anonymous", 401),
        ("other_rider", 403),
        ("customer", 403),
        ("restaurant", 403),
        ("admin", 403),
        ("missing_profile", 404),
        ("redis_unavailable", 503),
    ],
)
async def test_location_endpoint_enforces_rider_ownership(
    case: str,
    expected: int,
    client: AsyncClient,
    db: AsyncMock,
    redis_mock: MagicMock,
) -> None:
    role = (
        UserRole(case)
        if case in {"customer", "restaurant", "admin"}
        else UserRole.RIDER
    )
    user = User(id=uuid4(), role=role, is_active=True)
    rider_id = uuid4()
    rider = Rider(id=rider_id, user_id=uuid4() if case == "other_rider" else user.id)
    db.get.side_effect = [user, None if case == "missing_profile" else rider]
    db.scalars.return_value = []
    pipeline = redis_mock.pipeline.return_value
    if case == "redis_unavailable":
        pipeline.execute.side_effect = RedisConnectionError("offline")
    headers = (
        {} if case == "anonymous" else rider_headers(create_access_token(user.id, role))
    )

    response = await client.post(
        f"/api/riders/{rider_id}/location", content=BODY, headers=headers
    )

    assert response.status_code == expected
    db.commit.assert_not_awaited()
    db.execute.assert_not_awaited()
    if case in {"owner", "redis_unavailable"}:
        redis_mock.pipeline.assert_called_once_with(transaction=True)
        pipeline.geoadd.assert_called_once_with(
            RIDERS_GEO_KEY, (77.6245, 12.9352, str(rider_id))
        )
        pipeline.execute.assert_awaited_once()
    else:
        redis_mock.pipeline.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(b'{"lat":86,"lng":0}', id="latitude-outside-redis-range"),
        pytest.param(b'{"lat":0,"lng":181}', id="longitude-outside-range"),
        pytest.param(b'{"lat":NaN,"lng":0}', id="nan"),
        pytest.param(b'{"lat":0,"lng":1e999}', id="infinity"),
        pytest.param(b'{"lat":0}', id="missing-longitude"),
    ],
)
async def test_location_endpoint_rejects_invalid_coordinates(
    payload: bytes, client: AsyncClient, db: AsyncMock, redis_mock: MagicMock
) -> None:
    user = User(id=uuid4(), role=UserRole.RIDER, is_active=True)
    db.get.return_value = user

    response = await client.post(
        f"/api/riders/{uuid4()}/location",
        content=payload,
        headers=rider_headers(create_access_token(user.id, user.role)),
    )

    assert response.status_code == 422
    redis_mock.pipeline.assert_not_called()


async def test_latest_location_returns_none_or_a_service_error(
    redis_mock: MagicMock,
) -> None:
    rider_id = uuid4()
    redis_mock.hgetall = AsyncMock(side_effect=[{}, RedisConnectionError("offline")])
    assert await get_latest_rider_location(redis_mock, rider_id) is None
    with pytest.raises(APIError) as error:
        await get_latest_rider_location(redis_mock, rider_id)
    assert error.value.status_code == 503


async def test_redis_geo_location_and_heartbeat_renewal_and_expiration() -> None:
    url = os.getenv("TEST_RIDER_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_RIDER_REDIS_URL to a disposable Redis instance")

    rider_id = uuid4()
    heartbeat = f"rider:{rider_id}:heartbeat"
    location = f"rider:{rider_id}:location"
    async with Redis.from_url(url, decode_responses=True) as redis:
        try:
            assert await get_latest_rider_location(redis, rider_id) is None
            coordinates = RiderCoordinates(lat=12.9352, lng=77.6245)
            before = datetime.now(UTC)
            await store_rider_locations(redis, [(rider_id, coordinates)])

            latest = await get_latest_rider_location(redis, rider_id)
            assert latest is not None
            assert latest.lat == coordinates.lat
            assert latest.lng == coordinates.lng
            assert before <= latest.updated_at <= datetime.now(UTC)
            geo = await redis.geopos(RIDERS_GEO_KEY, str(rider_id))
            assert geo[0] == pytest.approx((coordinates.lng, coordinates.lat), abs=1e-5)
            assert 58 <= await redis.ttl(heartbeat) <= 60

            await redis.expire(heartbeat, 2)
            updated = RiderCoordinates(lat=13, lng=78)
            await store_rider_locations(redis, [(rider_id, updated)])
            assert 58 <= await redis.ttl(heartbeat) <= 60
            latest_update = await get_latest_rider_location(redis, rider_id)
            assert latest_update is not None
            assert (latest_update.lat, latest_update.lng) == (13, 78)
            assert latest_update.updated_at >= latest.updated_at

            await redis.pexpire(heartbeat, 20)
            async with asyncio.timeout(2):
                while await redis.exists(heartbeat):
                    await asyncio.sleep(0.02)
            assert await get_latest_rider_location(redis, rider_id) == latest_update
        finally:
            await redis.delete(heartbeat, location)
            await redis.zrem(RIDERS_GEO_KEY, str(rider_id))


async def test_generated_riders_have_locations_near_the_evaluation_center() -> None:
    redis_url = os.getenv("TEST_RIDER_REDIS_URL")
    database_url = os.getenv("TEST_PAYMENT_DATABASE_URL")
    if not redis_url or not database_url:
        pytest.skip("Set the disposable PostgreSQL and Redis test URLs")

    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine)
    center = Coordinates(lat=12.9352, lng=77.6245)
    request = ActorGenerationRequest(
        riders=2, restaurants=0, customers=0, near=center, rider_capacity=2
    )

    try:
        async with (
            sessions() as db,
            Redis.from_url(redis_url, decode_responses=True) as redis,
        ):
            actors = await generate_actors(db, request, redis)
            try:
                assert len(actors.riders) == 2
                for rider in actors.riders:
                    latest = await get_latest_rider_location(redis, rider.id)
                    assert latest is not None
                    assert latest.lat == pytest.approx(center.lat, abs=0.005)
                    assert latest.lng == pytest.approx(center.lng, abs=0.005)
                    assert 58 <= await redis.ttl(f"rider:{rider.id}:heartbeat") <= 60
                    profile = await db.get(Rider, rider.id)
                    assert profile is not None
            finally:
                for rider in actors.riders:
                    await redis.delete(
                        f"rider:{rider.id}:heartbeat", f"rider:{rider.id}:location"
                    )
                    await redis.zrem(RIDERS_GEO_KEY, str(rider.id))
    finally:
        await engine.dispose()

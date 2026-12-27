import os
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.exceptions import APIError
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.riders.models import Rider
from app.modules.riders.schemas import RiderCoordinates
from app.modules.riders.service import (
    RIDERS_GEO_KEY,
    find_nearby_available_riders,
    rider_heartbeat_key,
    store_rider_locations,
)

CENTER = RiderCoordinates(lat=12.9352, lng=77.6245)


@pytest.fixture
def redis_mock() -> MagicMock:
    redis = MagicMock(spec=Redis)
    redis.geosearch = AsyncMock(return_value=[])
    pipeline = redis.pipeline.return_value
    pipeline.__aenter__.return_value = pipeline
    pipeline.execute = AsyncMock(return_value=[])
    return redis


def make_rider(*, available: bool = True, active: int = 0, reserved: int = 0) -> Rider:
    return Rider(
        id=uuid4(),
        user_id=uuid4(),
        is_available=available,
        capacity=2,
        active_orders=active,
        reserved_slots=reserved,
    )


async def test_discovery_returns_empty_when_geo_search_finds_no_candidates(
    redis_mock: MagicMock,
) -> None:
    db = AsyncMock(spec=AsyncSession)

    assert await find_nearby_available_riders(db, redis_mock, CENTER) == []

    redis_mock.pipeline.assert_not_called()
    db.scalars.assert_not_awaited()


async def test_discovery_batches_heartbeats_and_database_reads_in_distance_order(
    redis_mock: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.modules.riders.service.get_settings",
        lambda: Settings(rider_search_radius_km=3.25, rider_search_batch_size=3),
    )
    db = AsyncMock(spec=AsyncSession)
    offline, first, second, third = [make_rider() for _ in range(4)]
    redis_mock.geosearch.return_value = [
        str(rider.id) for rider in (offline, first, second, third)
    ]
    pipeline = redis_mock.pipeline.return_value
    pipeline.execute.side_effect = [[0, 1, 1], [1]]
    db.scalars.side_effect = [[second, first], [third]]

    result = await find_nearby_available_riders(db, redis_mock, CENTER)

    assert result == [first, second, third]
    redis_mock.geosearch.assert_awaited_once_with(
        RIDERS_GEO_KEY,
        longitude=CENTER.lng,
        latitude=CENTER.lat,
        radius=3.25,
        unit="km",
        sort="ASC",
    )
    assert pipeline.execute.await_count == 2
    queried_ids = [
        next(iter(call.args[0].compile().params.values()))
        for call in db.scalars.await_args_list
    ]
    assert queried_ids == [[first.id, second.id], [third.id]]


@pytest.mark.parametrize("stage", ["geo_search", "heartbeat_pipeline"])
async def test_discovery_returns_service_unavailable_on_redis_failure(
    redis_mock: MagicMock, stage: str
) -> None:
    db = AsyncMock(spec=AsyncSession)
    failure = RedisConnectionError("Redis unavailable")
    if stage == "geo_search":
        redis_mock.geosearch.side_effect = failure
    else:
        redis_mock.geosearch.return_value = [str(uuid4())]
        redis_mock.pipeline.return_value.execute.side_effect = failure

    with pytest.raises(APIError) as error:
        await find_nearby_available_riders(db, redis_mock, CENTER)

    assert error.value.status_code == 503
    assert error.value.code == "SERVICE_UNAVAILABLE"
    assert error.value.__cause__ is failure
    db.scalars.assert_not_awaited()


async def test_discovery_filters_all_candidates_with_real_redis_and_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis_url = os.getenv("TEST_RIDER_REDIS_URL")
    database_url = os.getenv("TEST_PAYMENT_DATABASE_URL")
    if not redis_url or not database_url:
        pytest.skip("Set the disposable PostgreSQL and Redis test URLs")

    monkeypatch.setattr(
        "app.modules.riders.service.get_settings",
        lambda: Settings(rider_search_radius_km=2, rider_search_batch_size=20),
    )
    unavailable = [make_rider(available=False) for _ in range(20)]
    offline = make_rider()
    full = make_rider(active=2)
    reserved = make_rider(active=1, reserved=1)
    nearest = make_rider(reserved=1)
    farther = make_rider()
    outside = make_rider()
    missing = make_rider()
    near_riders = [*unavailable, offline, full, reserved, missing, nearest, farther]
    locations = [
        (rider.id, RiderCoordinates(lat=CENTER.lat, lng=CENTER.lng + index * 0.0004))
        for index, rider in enumerate(near_riders, start=1)
    ]
    locations.append(
        (outside.id, RiderCoordinates(lat=CENTER.lat, lng=CENTER.lng + 0.1))
    )

    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine)
    try:
        async with (
            sessions() as db,
            Redis.from_url(redis_url, decode_responses=True) as redis,
        ):
            riders = [
                rider for rider in [*near_riders, outside] if rider is not missing
            ]
            db.add_all(
                [
                    User(
                        id=rider.user_id,
                        email=f"{rider.user_id}@example.test",
                        password_hash="unused",
                        role=UserRole.RIDER,
                    )
                    for rider in riders
                ]
            )
            await db.flush()
            db.add_all(riders)
            await db.flush()
            try:
                await store_rider_locations(redis, locations)
                await redis.delete(rider_heartbeat_key(offline.id))

                result = await find_nearby_available_riders(db, redis, CENTER)
                assert [rider.id for rider in result] == [nearest.id, farther.id]

                result = await find_nearby_available_riders(
                    db, redis, CENTER, required_capacity=2
                )
                assert [rider.id for rider in result] == [farther.id]
            finally:
                for rider_id, _ in locations:
                    await redis.delete(
                        rider_heartbeat_key(rider_id), f"rider:{rider_id}:location"
                    )
                    await redis.zrem(RIDERS_GEO_KEY, str(rider_id))
    finally:
        await engine.dispose()

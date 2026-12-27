from collections.abc import Sequence
from datetime import UTC, datetime
from itertools import batched
from typing import cast
from uuid import UUID

from fastapi import status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import APIError
from app.modules.auth.models import User
from app.modules.riders.models import Rider
from app.modules.riders.schemas import RiderCoordinates, RiderLocation

RIDERS_GEO_KEY = "riders:geo"
HEARTBEAT_TTL_SECONDS = 60
REMOVE_OFFLINE_RIDER_SCRIPT = """
if redis.call('EXISTS', KEYS[2]) == 0 then
    return redis.call('ZREM', KEYS[1], ARGV[1])
end
return 0
"""


def rider_heartbeat_key(rider_id: UUID | str) -> str:
    return f"rider:{rider_id}:heartbeat"


def location_unavailable() -> APIError:
    return APIError(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        code="SERVICE_UNAVAILABLE",
        message="Rider location storage is unavailable",
    )


async def store_rider_locations(
    redis: Redis, locations: Sequence[tuple[UUID, RiderCoordinates]]
) -> None:
    if not locations:
        return

    updated_at = datetime.now(UTC).isoformat()
    try:
        async with redis.pipeline(transaction=True) as pipeline:
            for rider_id, coordinates in locations:
                pipeline.geoadd(
                    RIDERS_GEO_KEY, (coordinates.lng, coordinates.lat, str(rider_id))
                )
                pipeline.hset(
                    f"rider:{rider_id}:location",
                    mapping={
                        "lat": coordinates.lat,
                        "lng": coordinates.lng,
                        "updated_at": updated_at,
                    },
                )
                pipeline.set(
                    rider_heartbeat_key(rider_id), "1", ex=HEARTBEAT_TTL_SECONDS
                )
            await pipeline.execute()
    except RedisError as exc:
        raise location_unavailable() from exc


async def get_latest_rider_location(
    redis: Redis, rider_id: UUID
) -> RiderLocation | None:
    try:
        fields = await redis.hgetall(f"rider:{rider_id}:location")
    except RedisError as exc:
        raise location_unavailable() from exc

    if not fields:
        return None
    return RiderLocation.model_validate(fields)


async def update_rider_location(
    db: AsyncSession,
    redis: Redis,
    rider_id: UUID,
    user: User,
    coordinates: RiderCoordinates,
) -> None:
    rider = await db.get(Rider, rider_id)
    if rider is None:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RIDER_NOT_FOUND",
            message="Rider not found",
        )
    if rider.user_id != user.id:
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="You cannot update this rider's location",
        )

    await store_rider_locations(redis, [(rider_id, coordinates)])


async def find_nearby_available_riders(
    db: AsyncSession,
    redis: Redis,
    coordinates: RiderCoordinates,
    *,
    required_capacity: int = 1,
) -> list[Rider]:
    """Return eligible riders in ascending distance order."""
    if required_capacity < 1:
        raise ValueError("Required capacity must be at least one")

    settings = get_settings()
    eligible: list[Rider] = []
    try:
        members = cast(
            list[str],
            await redis.geosearch(
                RIDERS_GEO_KEY,
                longitude=coordinates.lng,
                latitude=coordinates.lat,
                radius=settings.rider_search_radius_km,
                unit="km",
                sort="ASC",
            ),
        )
        for batch in batched(members, settings.rider_search_batch_size):
            async with redis.pipeline(transaction=False) as pipeline:
                for member in batch:
                    pipeline.exists(rider_heartbeat_key(member))
                heartbeats = await pipeline.execute()

            online_ids = [
                UUID(member)
                for member, online in zip(batch, heartbeats, strict=True)
                if online
            ]
            if not online_ids:
                continue

            riders = await db.scalars(select(Rider).where(Rider.id.in_(online_ids)))
            by_id = {
                rider.id: rider
                for rider in riders
                if rider.is_available and rider.available_capacity >= required_capacity
            }
            eligible.extend(
                by_id[rider_id] for rider_id in online_ids if rider_id in by_id
            )
    except RedisError as exc:
        raise location_unavailable() from exc

    return eligible


async def cleanup_offline_riders(redis: Redis) -> None:
    async for member, _ in redis.zscan_iter(RIDERS_GEO_KEY):
        await redis.eval(
            REMOVE_OFFLINE_RIDER_SCRIPT,
            2,
            RIDERS_GEO_KEY,
            rider_heartbeat_key(member),
            member,
        )

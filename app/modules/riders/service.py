from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from fastapi import status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.auth.models import User
from app.modules.riders.models import Rider
from app.modules.riders.schemas import RiderCoordinates, RiderLocation

RIDERS_GEO_KEY = "riders:geo"
HEARTBEAT_TTL_SECONDS = 60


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
                    f"rider:{rider_id}:heartbeat", "1", ex=HEARTBEAT_TTL_SECONDS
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

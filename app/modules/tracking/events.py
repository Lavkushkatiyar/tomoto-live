import logging
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.tracking.enums import TrackingEventType

logger = logging.getLogger(__name__)


def order_tracking_channel(order_id: UUID) -> str:
    return f"order:{order_id}:tracking"


async def publish_tracking_event(
    redis: Redis,
    order_id: UUID,
    event: TrackingEventType,
) -> None:
    try:
        await redis.publish(
            order_tracking_channel(order_id),
            event.value,
        )
    except RedisError:
        logger.exception(
            "Failed to publish tracking event %s for order %s",
            event,
            order_id,
        )


async def publish_rider_location_events(
    db: AsyncSession,
    redis: Redis,
    rider_id: UUID,
) -> None:
    order_ids = await db.scalars(
        select(Order.id).where(
            Order.rider_id == rider_id,
            Order.status.in_(
                (
                    OrderStatus.READY,
                    OrderStatus.PICKED_UP,
                )
            ),
        )
    )

    for order_id in order_ids:
        await publish_tracking_event(
            redis,
            order_id,
            TrackingEventType.LOCATION_UPDATED,
        )

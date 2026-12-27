from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.enums import OrderStatus
from app.modules.tracking.enums import TrackingEventType
from app.modules.tracking.events import (
    order_tracking_channel,
    publish_rider_location_events,
    publish_tracking_event,
)


def test_order_tracking_channel_is_order_scoped() -> None:
    order_id = uuid4()

    assert order_tracking_channel(order_id) == f"order:{order_id}:tracking"


@pytest.mark.asyncio
async def test_publish_tracking_event_publishes_event_value() -> None:
    redis = AsyncMock()
    order_id = uuid4()

    await publish_tracking_event(redis, order_id, TrackingEventType.RIDER_ASSIGNED)

    redis.publish.assert_awaited_once_with(
        f"order:{order_id}:tracking",
        "rider_assigned",
    )


@pytest.mark.asyncio
async def test_publish_tracking_event_swallows_redis_errors() -> None:
    redis = AsyncMock()
    redis.publish.side_effect = RedisError("offline")

    await publish_tracking_event(redis, uuid4(), TrackingEventType.STATUS_UPDATED)


@pytest.mark.asyncio
async def test_publish_rider_location_events_notifies_active_orders() -> None:
    db = AsyncMock(spec=AsyncSession)
    redis = AsyncMock()
    order_ids = [uuid4(), uuid4()]
    db.scalars.return_value = order_ids
    rider_id = uuid4()

    await publish_rider_location_events(db, redis, rider_id)

    statement = db.scalars.await_args.args[0]
    params = statement.compile().params
    assert params["rider_id_1"] == rider_id
    assert params["status_1"] == [OrderStatus.READY, OrderStatus.PICKED_UP]
    assert redis.publish.await_args_list == [
        ((f"order:{order_id}:tracking", "location_updated"), {})
        for order_id in order_ids
    ]


@pytest.mark.asyncio
async def test_publish_rider_location_events_skips_when_no_active_orders() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = []
    redis = AsyncMock()

    await publish_rider_location_events(db, redis, uuid4())

    redis.publish.assert_not_awaited()

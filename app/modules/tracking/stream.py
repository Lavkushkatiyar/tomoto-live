import asyncio
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import Request
from redis.asyncio import Redis

from app.modules.tracking.enums import TrackingEventType
from app.modules.tracking.events import order_tracking_channel
from app.modules.tracking.schemas import TrackingSnapshot
from app.modules.tracking.service import (
    TERMINAL_STATUSES,
    get_tracking_snapshot,
)

HEARTBEAT_INTERVAL_SECONDS = 10


def format_sse_event(
    event: TrackingEventType,
    snapshot: TrackingSnapshot,
) -> str:
    return f"event: {event.value}\ndata: {snapshot.model_dump_json()}\n\n"


def resolve_event_type(
    previous: TrackingSnapshot,
    current: TrackingSnapshot,
) -> TrackingEventType:
    if current.status in TERMINAL_STATUSES:
        return TrackingEventType.ORDER_COMPLETED

    if current.status != previous.status:
        return TrackingEventType.STATUS_UPDATED

    if current.rider_id != previous.rider_id:
        return TrackingEventType.RIDER_ASSIGNED

    if current.eta_seconds != previous.eta_seconds:
        return TrackingEventType.ETA_UPDATED

    return TrackingEventType.LOCATION_UPDATED


async def stream_order_tracking(
    request: Request,
    redis: Redis,
    order_id: UUID,
) -> AsyncIterator[str]:
    channel = order_tracking_channel(order_id)

    async with redis.pubsub() as pubsub:
        await pubsub.subscribe(channel)

        async with asyncio.timeout(5):
            while True:
                confirmation = await pubsub.get_message(
                    ignore_subscribe_messages=False,
                    timeout=1,
                )

                if confirmation is not None and confirmation["type"] == "subscribe":
                    break

        previous = await get_tracking_snapshot(
            redis,
            order_id,
        )

        yield format_sse_event(
            TrackingEventType.SNAPSHOT,
            previous,
        )

        if previous.status in TERMINAL_STATUSES:
            return

        while not await request.is_disconnected():
            await pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=HEARTBEAT_INTERVAL_SECONDS,
            )

            current = await get_tracking_snapshot(
                redis,
                order_id,
            )

            if current != previous:
                event = resolve_event_type(previous, current)

                yield format_sse_event(event, current)

                previous = current

            if current.status in TERMINAL_STATUSES:
                return

            yield "event: heartbeat\ndata: {}\n\n"

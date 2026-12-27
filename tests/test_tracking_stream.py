import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.modules.orders.enums import OrderStatus
from app.modules.tracking.schemas import TrackingSnapshot
from app.modules.tracking.stream import stream_order_tracking


async def test_tracking_stream_emits_changes_and_closes_after_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order_id = uuid4()
    initial = TrackingSnapshot(order_id=order_id, status=OrderStatus.READY)
    assigned = initial.model_copy(update={"rider_id": uuid4()})
    located = assigned.model_copy(update={"lat": 12.5, "lng": 77.5})
    eta_updated = located.model_copy(update={"eta_seconds": 240})
    picked_up = eta_updated.model_copy(update={"status": OrderStatus.PICKED_UP})
    delivered = picked_up.model_copy(update={"status": OrderStatus.DELIVERED})
    snapshots = [
        initial,
        initial,
        assigned,
        located,
        eta_updated,
        picked_up,
        delivered,
    ]
    get_snapshot = AsyncMock(side_effect=snapshots)
    monkeypatch.setattr(
        "app.modules.tracking.stream.get_tracking_snapshot", get_snapshot
    )
    request = MagicMock()
    request.is_disconnected = AsyncMock(return_value=False)
    redis = MagicMock()
    subscription = redis.pubsub.return_value
    pubsub = subscription.__aenter__.return_value
    pubsub.subscribe = AsyncMock()
    pubsub.get_message = AsyncMock(
        side_effect=[None, {"type": "subscribe"}, *([None] * 6)]
    )

    frames = [frame async for frame in stream_order_tracking(request, redis, order_id)]

    assert all(frame.endswith("\n\n") for frame in frames)
    assert [frame.splitlines()[0] for frame in frames] == [
        "event: snapshot",
        "event: heartbeat",
        "event: rider_assigned",
        "event: heartbeat",
        "event: location_updated",
        "event: heartbeat",
        "event: eta_updated",
        "event: heartbeat",
        "event: status_updated",
        "event: heartbeat",
        "event: order_completed",
    ]
    payloads = [
        json.loads(frame.splitlines()[1].removeprefix("data: ")) for frame in frames
    ]
    assert payloads[1::2] == [{}] * 5
    assert payloads[::2] == [
        snapshot.model_dump(mode="json")
        for snapshot in [initial, assigned, located, eta_updated, picked_up, delivered]
    ]
    pubsub.subscribe.assert_awaited_once_with(f"order:{order_id}:tracking")
    subscription.__aexit__.assert_awaited_once()

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, call
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.riders.schemas import RiderLocation
from app.modules.tracking.service import (
    EARTH_RADIUS_KM,
    calculate_order_eta,
    estimate_travel_seconds,
    get_tracking_snapshot,
    haversine_distance,
)


def make_order(
    status: OrderStatus = OrderStatus.ACCEPTED,
    rider_id: UUID | None = None,
) -> Order:
    return Order(
        id=uuid4(),
        customer_id=uuid4(),
        restaurant_id=uuid4(),
        rider_id=rider_id,
        status=status,
        payment_status=PaymentStatus.PENDING,
        total=10,
        delivery_latitude=12.0,
        delivery_longitude=77.0,
        idempotency_key="tracking-test",
        request_hash="a" * 64,
    )


def make_location(
    lat: float = 12.5,
    lng: float = 77.5,
    updated_at: datetime | None = None,
) -> RiderLocation:
    return RiderLocation(
        lat=lat,
        lng=lng,
        updated_at=updated_at or datetime.now(UTC),
    )


def set_eta_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.modules.tracking.service.get_settings",
        lambda: SimpleNamespace(
            eta_road_factor=1.3,
            eta_average_speed_kmh=20.0,
            eta_pickup_buffer_seconds=120,
        ),
    )


def mock_tracking_session(
    monkeypatch: pytest.MonkeyPatch,
    db: AsyncMock,
) -> Mock:
    session_context = MagicMock()
    session_context.__aenter__ = AsyncMock(return_value=db)
    session_context.__aexit__ = AsyncMock(return_value=None)
    session_factory = Mock(return_value=session_context)
    monkeypatch.setattr(
        "app.modules.tracking.service.SessionLocal",
        session_factory,
    )
    return session_factory


def test_haversine_distance_returns_zero_for_same_coordinates() -> None:
    assert haversine_distance(12.5, 77.5, 12.5, 77.5) == 0


def test_haversine_distance_calculates_equatorial_distance_symmetrically() -> None:
    distance = haversine_distance(0, 0, 0, 1)

    assert distance == pytest.approx(EARTH_RADIUS_KM * 3.141592653589793 / 180)
    assert haversine_distance(0, 1, 0, 0) == pytest.approx(distance)


@pytest.mark.parametrize(
    ("distance_km", "expected_seconds"),
    [(0, 0), (0.001, 1), (1, 234)],
)
def test_estimate_travel_seconds_uses_settings_and_rounds_up(
    monkeypatch: pytest.MonkeyPatch,
    distance_km: float,
    expected_seconds: int,
) -> None:
    set_eta_settings(monkeypatch)

    assert estimate_travel_seconds(distance_km) == expected_seconds


@pytest.mark.asyncio
async def test_calculate_order_eta_returns_zero_for_delivered_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    redis = AsyncMock()
    order = make_order(OrderStatus.DELIVERED, rider_id=uuid4())

    assert await calculate_order_eta(db, redis, order) == 0

    redis.exists.assert_not_awaited()
    db.get.assert_not_awaited()


@pytest.mark.parametrize(
    ("status", "rider_id"),
    [
        (OrderStatus.CANCELLED, uuid4()),
        (OrderStatus.ACCEPTED, None),
    ],
)
@pytest.mark.asyncio
async def test_calculate_order_eta_returns_none_for_cancelled_or_unassigned_order(
    status: OrderStatus,
    rider_id: UUID | None,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    redis = AsyncMock()
    order = make_order(status, rider_id=rider_id)

    assert await calculate_order_eta(db, redis, order) is None

    redis.exists.assert_not_awaited()
    db.get.assert_not_awaited()


@pytest.mark.parametrize(
    ("location", "heartbeat_exists"),
    [
        (None, True),
        (make_location(), False),
        (
            make_location(updated_at=datetime.now(UTC) - timedelta(seconds=61)),
            True,
        ),
    ],
    ids=["no-location", "no-heartbeat", "stale-location"],
)
@pytest.mark.asyncio
async def test_calculate_order_eta_returns_none_without_fresh_heartbeat_location(
    monkeypatch: pytest.MonkeyPatch,
    location: RiderLocation | None,
    heartbeat_exists: bool,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    redis = AsyncMock()
    redis.exists.return_value = heartbeat_exists
    latest_location = AsyncMock(return_value=location)
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        latest_location,
    )
    order = make_order(rider_id=uuid4())

    assert await calculate_order_eta(db, redis, order) is None

    latest_location.assert_awaited_once_with(redis, order.rider_id)
    if location is None:
        redis.exists.assert_not_awaited()
    else:
        redis.exists.assert_awaited_once()
    db.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_calculate_order_eta_for_picked_up_order_uses_delivery_distance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    redis = AsyncMock()
    redis.exists.return_value = True
    location = make_location()
    latest_location = AsyncMock(return_value=location)
    distance = Mock(return_value=2.5)
    travel_time = Mock(return_value=585)
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        latest_location,
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.haversine_distance",
        distance,
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.estimate_travel_seconds",
        travel_time,
    )
    order = make_order(OrderStatus.PICKED_UP, rider_id=uuid4())

    eta = await calculate_order_eta(db, redis, order)

    assert eta == 585
    distance.assert_called_once_with(
        location.lat,
        location.lng,
        order.delivery_latitude,
        order.delivery_longitude,
    )
    travel_time.assert_called_once_with(2.5)
    db.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_calculate_order_eta_includes_restaurant_pickup_route_and_buffer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    redis = AsyncMock()
    redis.exists.return_value = True
    location = make_location()
    restaurant = SimpleNamespace(latitude=13.0, longitude=78.0)
    db.get.return_value = restaurant
    distance = Mock(side_effect=[1.25, 2.75])
    travel_time = Mock(return_value=702)
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        AsyncMock(return_value=location),
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.haversine_distance",
        distance,
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.estimate_travel_seconds",
        travel_time,
    )
    set_eta_settings(monkeypatch)
    order = make_order(OrderStatus.ACCEPTED, rider_id=uuid4())

    eta = await calculate_order_eta(db, redis, order)

    assert eta == 822
    db.get.assert_awaited_once()
    distance.assert_has_calls(
        [
            call(
                location.lat,
                location.lng,
                restaurant.latitude,
                restaurant.longitude,
            ),
            call(
                restaurant.latitude,
                restaurant.longitude,
                order.delivery_latitude,
                order.delivery_longitude,
            ),
        ]
    )
    travel_time.assert_called_once_with(4.0)


@pytest.mark.asyncio
async def test_calculate_order_eta_raises_when_order_restaurant_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = None
    redis = AsyncMock()
    redis.exists.return_value = True
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        AsyncMock(return_value=make_location()),
    )
    order = make_order(rider_id=uuid4())

    with pytest.raises(RuntimeError, match="Order restaurant not found"):
        await calculate_order_eta(db, redis, order)

    db.get.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_tracking_snapshot_includes_rider_location_and_eta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    session_factory = mock_tracking_session(monkeypatch, db)
    redis = AsyncMock()
    order = make_order(rider_id=uuid4())
    location = make_location()
    db.get.return_value = order
    latest_location = AsyncMock(return_value=location)
    calculate_eta = AsyncMock(return_value=240)
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        latest_location,
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.calculate_order_eta",
        calculate_eta,
    )

    snapshot = await get_tracking_snapshot(redis, order.id)

    assert snapshot.order_id == order.id
    assert snapshot.status is order.status
    assert snapshot.rider_id == order.rider_id
    assert snapshot.lat == location.lat
    assert snapshot.lng == location.lng
    assert snapshot.location_updated_at == location.updated_at
    assert snapshot.eta_seconds == 240
    session_factory.assert_called_once_with()
    db.get.assert_awaited_once_with(Order, order.id)
    latest_location.assert_awaited_once_with(redis, order.rider_id)
    calculate_eta.assert_awaited_once_with(db, redis, order)


@pytest.mark.parametrize(
    ("status", "eta_seconds"),
    [
        (OrderStatus.DELIVERED, 0),
        (OrderStatus.CANCELLED, None),
    ],
)
@pytest.mark.asyncio
async def test_get_tracking_snapshot_omits_location_for_terminal_orders(
    monkeypatch: pytest.MonkeyPatch,
    status: OrderStatus,
    eta_seconds: int | None,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    mock_tracking_session(monkeypatch, db)
    redis = AsyncMock()
    order = make_order(status, rider_id=uuid4())
    db.get.return_value = order
    latest_location = AsyncMock()
    calculate_eta = AsyncMock(return_value=eta_seconds)
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        latest_location,
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.calculate_order_eta",
        calculate_eta,
    )

    snapshot = await get_tracking_snapshot(redis, order.id)

    assert snapshot.order_id == order.id
    assert snapshot.status is status
    assert snapshot.rider_id == order.rider_id
    assert snapshot.lat is None
    assert snapshot.lng is None
    assert snapshot.location_updated_at is None
    assert snapshot.eta_seconds == eta_seconds
    latest_location.assert_not_awaited()
    calculate_eta.assert_awaited_once_with(db, redis, order)


@pytest.mark.asyncio
async def test_get_tracking_snapshot_omits_location_for_unassigned_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    mock_tracking_session(monkeypatch, db)
    redis = AsyncMock()
    order = make_order()
    db.get.return_value = order
    latest_location = AsyncMock()
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        latest_location,
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.calculate_order_eta",
        AsyncMock(return_value=None),
    )

    snapshot = await get_tracking_snapshot(redis, order.id)

    assert snapshot.rider_id is None
    assert snapshot.lat is None
    assert snapshot.lng is None
    assert snapshot.location_updated_at is None
    assert snapshot.eta_seconds is None
    latest_location.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_tracking_snapshot_raises_when_order_does_not_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    mock_tracking_session(monkeypatch, db)
    redis = AsyncMock()
    db.get.return_value = None
    latest_location = AsyncMock()
    calculate_eta = AsyncMock()
    monkeypatch.setattr(
        "app.modules.tracking.service.get_latest_rider_location",
        latest_location,
    )
    monkeypatch.setattr(
        "app.modules.tracking.service.calculate_order_eta",
        calculate_eta,
    )

    with pytest.raises(RuntimeError, match="Tracking order not found"):
        await get_tracking_snapshot(redis, uuid4())

    latest_location.assert_not_awaited()
    calculate_eta.assert_not_awaited()

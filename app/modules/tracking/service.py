from datetime import UTC, datetime, timedelta
from math import asin, ceil, cos, radians, sin, sqrt
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.restaurants.models import Restaurant
from app.modules.riders.service import (
    HEARTBEAT_TTL_SECONDS,
    get_latest_rider_location,
    rider_heartbeat_key,
)
from app.modules.tracking.schemas import TrackingSnapshot

TERMINAL_STATUSES = {
    OrderStatus.DELIVERED,
    OrderStatus.CANCELLED,
}

EARTH_RADIUS_KM = 6371.0


def haversine_distance(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
) -> float:
    phi1 = radians(lat1)
    phi2 = radians(lat2)

    delta_lat = radians(lat2 - lat1)
    delta_lng = radians(lng2 - lng1)

    a = sin(delta_lat / 2) ** 2 + cos(phi1) * cos(phi2) * sin(delta_lng / 2) ** 2

    return 2 * EARTH_RADIUS_KM * asin(sqrt(min(1.0, a)))


def estimate_travel_seconds(distance_km: float) -> int:
    settings = get_settings()

    return ceil(
        distance_km * settings.eta_road_factor / settings.eta_average_speed_kmh * 3600
    )


async def calculate_order_eta(
    db: AsyncSession,
    redis: Redis,
    order: Order,
) -> int | None:
    if order.status == OrderStatus.DELIVERED:
        return 0

    if order.status == OrderStatus.CANCELLED or order.rider_id is None:
        return None

    location = await get_latest_rider_location(
        redis,
        order.rider_id,
    )

    if location is None:
        return None

    if not await redis.exists(rider_heartbeat_key(order.rider_id)):
        return None

    if datetime.now(UTC) - location.updated_at >= timedelta(
        seconds=HEARTBEAT_TTL_SECONDS
    ):
        return None

    if order.status == OrderStatus.PICKED_UP:
        distance = haversine_distance(
            location.lat,
            location.lng,
            order.delivery_latitude,
            order.delivery_longitude,
        )

        return estimate_travel_seconds(distance)

    restaurant = await db.get(
        Restaurant,
        order.restaurant_id,
    )

    if restaurant is None:
        raise RuntimeError("Order restaurant not found")

    pickup_distance = haversine_distance(
        location.lat,
        location.lng,
        restaurant.latitude,
        restaurant.longitude,
    )

    delivery_distance = haversine_distance(
        restaurant.latitude,
        restaurant.longitude,
        order.delivery_latitude,
        order.delivery_longitude,
    )

    return (
        estimate_travel_seconds(pickup_distance + delivery_distance)
        + get_settings().eta_pickup_buffer_seconds
    )


async def get_tracking_snapshot(
    redis: Redis,
    order_id: UUID,
) -> TrackingSnapshot:
    async with SessionLocal() as db:
        order = await db.get(Order, order_id)

        if order is None:
            raise RuntimeError("Tracking order not found")

        location = None

        if order.rider_id is not None and order.status not in TERMINAL_STATUSES:
            location = await get_latest_rider_location(
                redis,
                order.rider_id,
            )

        eta = await calculate_order_eta(
            db,
            redis,
            order,
        )

        return TrackingSnapshot(
            order_id=order.id,
            status=order.status,
            rider_id=order.rider_id,
            lat=location.lat if location else None,
            lng=location.lng if location else None,
            location_updated_at=(location.updated_at if location else None),
            eta_seconds=eta,
        )

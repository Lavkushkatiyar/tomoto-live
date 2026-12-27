from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.auth.models import User
from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.orders.service import get_order
from app.modules.payments.models import Payment
from app.modules.restaurants.models import Restaurant
from app.modules.riders.schemas import RiderCoordinates
from app.modules.riders.service import (
    find_nearby_available_riders,
    rider_heartbeat_key,
)
from app.modules.support.delay import SupportOrderContext, classify_delay_reason
from app.modules.support.schemas import (
    DelayReasonToolResult,
    DispatchHistoryToolResult,
    DispatchOfferToolItem,
    OrderStatusToolResult,
    OrderTrackingToolResult,
    PaymentStatusToolResult,
)
from app.modules.tracking.service import get_tracking_snapshot


async def get_support_order_context(
    db: AsyncSession,
    redis: Redis,
    order_id: UUID,
    customer: User,
) -> SupportOrderContext:
    await get_order(db, order_id, customer)
    order = await db.get(Order, order_id)
    if order is None:
        raise RuntimeError("Authorized order disappeared while loading support facts")
    return await load_order_context(db, redis, order)


async def load_order_context(
    db: AsyncSession,
    redis: Redis,
    order: Order,
) -> SupportOrderContext:
    offers_result = await db.scalars(
        select(DispatchOffer)
        .where(DispatchOffer.order_id == order.id)
        .order_by(DispatchOffer.created_at.desc(), DispatchOffer.id.desc())
    )
    offers = tuple(offers_result.all())
    payment = await db.scalar(select(Payment).where(Payment.order_id == order.id))
    payment_status = payment.status if payment is not None else order.payment_status

    location_updated_at = None
    rider_online: bool | None = None
    eta_seconds: int | None = None
    try:
        snapshot = await get_tracking_snapshot(redis, order.id)
        location_updated_at = snapshot.location_updated_at
        eta_seconds = snapshot.eta_seconds
        if order.rider_id is not None:
            rider_online = bool(await redis.exists(rider_heartbeat_key(order.rider_id)))
    except (RedisError, APIError) as exc:
        if isinstance(exc, APIError) and exc.status_code != 503:
            raise

    rider_available = await discover_rider_availability(
        db,
        redis,
        order,
        offers,
    )
    return SupportOrderContext(
        order=order,
        offers=offers,
        rider_online=rider_online,
        eta_seconds=eta_seconds,
        location_updated_at=location_updated_at,
        rider_available=rider_available,
        payment_status=payment_status,
    )


async def discover_rider_availability(
    db: AsyncSession,
    redis: Redis,
    order: Order,
    offers: tuple[DispatchOffer, ...],
) -> bool | None:
    if order.status != OrderStatus.READY or order.rider_id is not None:
        return None

    now = datetime.now(UTC)
    if any(
        offer.status == OfferStatus.PENDING and offer.expires_at > now
        for offer in offers
    ):
        return True

    restaurant = await db.get(Restaurant, order.restaurant_id)
    if restaurant is None:
        return None
    try:
        riders = await find_nearby_available_riders(
            db,
            redis,
            RiderCoordinates(lat=restaurant.latitude, lng=restaurant.longitude),
        )
    except (RedisError, APIError) as exc:
        if isinstance(exc, APIError) and exc.status_code != 503:
            raise
        return None

    expired_rider_ids = {
        offer.rider_id
        for offer in offers
        if offer.dispatch_cycle == order.dispatch_cycle
        and offer.status == OfferStatus.EXPIRED
    }
    return any(rider.id not in expired_rider_ids for rider in riders)


def support_tool_result(name: str, context: SupportOrderContext) -> dict[str, Any]:
    order = context.order
    if name == "get_order_status":
        result = OrderStatusToolResult(
            order_id=order.id,
            status=order.status,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )
    elif name == "get_order_tracking":
        result = OrderTrackingToolResult(
            order_id=order.id,
            rider_assigned=order.rider_id is not None,
            rider_online=context.rider_online,
            location_updated_at=context.location_updated_at,
            eta_seconds=context.eta_seconds,
        )
    elif name == "get_dispatch_history":
        result = DispatchHistoryToolResult(
            order_id=order.id,
            dispatch_cycle=order.dispatch_cycle,
            retry_at=order.dispatch_retry_at,
            offers=[
                DispatchOfferToolItem(
                    status=offer.status.value,
                    dispatch_cycle=offer.dispatch_cycle,
                    created_at=offer.created_at,
                    expires_at=offer.expires_at,
                    resolved_at=offer.resolved_at,
                )
                for offer in context.offers
            ],
        )
    elif name == "get_payment_status":
        result = PaymentStatusToolResult(
            order_id=order.id,
            payment_status=context.payment_status or order.payment_status,
        )
    elif name == "classify_delay_reason":
        result = DelayReasonToolResult(
            order_id=order.id,
            delay_reason=classify_delay_reason(context),
        )
    else:
        raise ValueError(f"Unknown support tool: {name}")
    return result.model_dump(mode="json")

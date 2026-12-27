from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.riders.models import Rider

OFFER_TTL_SECONDS = 30


async def create_dispatch_offer(
    db: AsyncSession,
    order_id: UUID,
    rider_id: UUID,
) -> DispatchOffer:
    """Create or reuse a pending offer in a transaction owned by this service."""
    async with db.begin():
        # Always lock the order before the rider, including competing requests.
        order = await db.get(
            Order,
            order_id,
            with_for_update=True,
            populate_existing=True,
        )

        if order is None:
            raise APIError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="ORDER_NOT_FOUND",
                message="Order not found",
            )

        if order.status != OrderStatus.READY or order.rider_id is not None:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                code="ORDER_NOT_DISPATCHABLE",
                message="Order cannot receive a dispatch offer",
            )

        existing_offer = await db.scalar(
            select(DispatchOffer).where(
                DispatchOffer.order_id == order_id,
                DispatchOffer.status == OfferStatus.PENDING,
            )
        )

        if existing_offer is not None:
            return existing_offer

        rider = await db.get(
            Rider,
            rider_id,
            with_for_update=True,
            populate_existing=True,
        )

        if rider is None:
            raise APIError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="RIDER_NOT_FOUND",
                message="Rider not found",
            )

        if not rider.is_available or rider.available_capacity < 1:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                code="RIDER_UNAVAILABLE",
                message="Rider has no available capacity",
            )

        now = datetime.now(UTC)

        offer = DispatchOffer(
            order_id=order.id,
            rider_id=rider.id,
            status=OfferStatus.PENDING,
            created_at=now,
            expires_at=now
            + timedelta(
                seconds=OFFER_TTL_SECONDS,
            ),
        )

        rider.reserved_slots += 1

        db.add(offer)
        await db.flush()

        return offer

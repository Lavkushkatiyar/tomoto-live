from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import APIError
from app.modules.auth.models import User
from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.dispatch.schemas import (
    DispatchOfferResponse,
    RiderOffersResponse,
)
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.orders.schemas import OrderDetailResponse
from app.modules.restaurants.models import Restaurant
from app.modules.riders.models import Rider
from app.modules.riders.schemas import RiderCoordinates
from app.modules.riders.service import find_nearby_available_riders

OFFER_TTL_SECONDS = 30


@dataclass(frozen=True, slots=True)
class OfferExpirationResult:
    redispatch_order_id: UUID | None = None
    retry_at: datetime | None = None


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


async def dispatch_order(
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    order_id: UUID,
) -> UUID | None:
    async with sessions() as db:
        order = await db.get(Order, order_id)

        if (
            order is None
            or order.status != OrderStatus.READY
            or order.rider_id is not None
        ):
            return None

        existing_offer_id = await db.scalar(
            select(DispatchOffer.id).where(
                DispatchOffer.order_id == order_id,
                DispatchOffer.status == OfferStatus.PENDING,
            )
        )

        if existing_offer_id is not None:
            return existing_offer_id

        restaurant = await db.get(
            Restaurant,
            order.restaurant_id,
        )

        if restaurant is None:
            raise RuntimeError("Order restaurant not found")

        coordinates = RiderCoordinates(
            lat=restaurant.latitude,
            lng=restaurant.longitude,
        )

        riders = await find_nearby_available_riders(
            db,
            redis,
            coordinates,
        )

        expired_rider_ids = set(
            await db.scalars(
                select(DispatchOffer.rider_id).where(
                    DispatchOffer.order_id == order_id,
                    DispatchOffer.status == OfferStatus.EXPIRED,
                )
            )
        )
        rider_ids = [rider.id for rider in riders if rider.id not in expired_rider_ids]

    for rider_id in rider_ids:
        try:
            async with sessions() as db:
                offer = await create_dispatch_offer(
                    db=db,
                    order_id=order_id,
                    rider_id=rider_id,
                )

                return offer.id

        except APIError as exc:
            if exc.code == "ORDER_NOT_DISPATCHABLE":
                return None

            if exc.code not in {
                "RIDER_UNAVAILABLE",
                "RIDER_NOT_FOUND",
            }:
                raise

    return None


async def get_rider_offers(
    db: AsyncSession,
    rider_id: UUID,
    user: User,
) -> RiderOffersResponse:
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
            message="You cannot access this rider's offers",
        )

    statement = (
        select(DispatchOffer)
        .join(Order, Order.id == DispatchOffer.order_id)
        .where(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == OfferStatus.PENDING,
            DispatchOffer.expires_at > datetime.now(UTC),
            Order.status == OrderStatus.READY,
            Order.rider_id.is_(None),
        )
        .order_by(DispatchOffer.created_at)
    )

    offers = await db.scalars(statement)

    return RiderOffersResponse(
        offers=[
            DispatchOfferResponse(
                offer_id=offer.id,
                order_id=offer.order_id,
            )
            for offer in offers
        ],
    )


async def accept_dispatch_offer(
    db: AsyncSession,
    rider_id: UUID,
    offer_id: UUID,
    user: User,
) -> OrderDetailResponse:
    try:
        offer = await db.get(DispatchOffer, offer_id)

        if offer is None:
            raise APIError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="OFFER_NOT_FOUND",
                message="Dispatch offer not found",
            )

        order = await db.get(
            Order,
            offer.order_id,
            with_for_update=True,
            populate_existing=True,
        )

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

        if rider.user_id != user.id or offer.rider_id != rider.id:
            raise APIError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="FORBIDDEN",
                message="You cannot accept this offer",
            )

        if order is None:
            raise RuntimeError("Offer order not found")

        offer = await db.get(
            DispatchOffer,
            offer_id,
            with_for_update=True,
            populate_existing=True,
        )

        if offer is None:
            raise RuntimeError("Dispatch offer disappeared")

        if offer.status == OfferStatus.ACCEPTED and order.rider_id == rider.id:
            response = OrderDetailResponse.model_validate(order)
            await db.commit()
            return response

        if offer.status != OfferStatus.PENDING:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                code="OFFER_NOT_PENDING",
                message="Offer is no longer pending",
            )

        now = datetime.now(UTC)

        if offer.expires_at <= now:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                code="OFFER_EXPIRED",
                message="Offer has expired",
            )

        if order.status != OrderStatus.READY or order.rider_id is not None:
            raise APIError(
                status_code=status.HTTP_409_CONFLICT,
                code="ORDER_NOT_DISPATCHABLE",
                message="Order cannot be assigned",
            )

        if rider.reserved_slots < 1:
            raise RuntimeError("Offer reservation is missing")

        rider.reserved_slots -= 1
        rider.active_orders += 1

        order.rider_id = rider.id

        offer.status = OfferStatus.ACCEPTED
        offer.resolved_at = now

        await db.flush()
        await db.refresh(order)

        response = OrderDetailResponse.model_validate(order)

        await db.commit()

        return response

    except Exception:
        await db.rollback()
        raise


async def expire_dispatch_offer(
    db: AsyncSession,
    offer_id: UUID,
) -> OfferExpirationResult:
    async with db.begin():
        offer = await db.get(DispatchOffer, offer_id)

        if offer is None:
            return OfferExpirationResult()

        order = await db.get(
            Order,
            offer.order_id,
            with_for_update=True,
            populate_existing=True,
        )

        rider = await db.get(
            Rider,
            offer.rider_id,
            with_for_update=True,
            populate_existing=True,
        )

        offer = await db.get(
            DispatchOffer,
            offer_id,
            with_for_update=True,
            populate_existing=True,
        )

        if offer is None or offer.status != OfferStatus.PENDING:
            return OfferExpirationResult()

        now = datetime.now(UTC)

        if offer.expires_at > now:
            return OfferExpirationResult(
                retry_at=offer.expires_at,
            )

        if rider is None or order is None:
            raise RuntimeError("Offer references missing resources")

        if rider.reserved_slots < 1:
            raise RuntimeError("Offer reservation is missing")

        offer.status = OfferStatus.EXPIRED
        offer.resolved_at = now

        rider.reserved_slots -= 1

        if order.status == OrderStatus.READY and order.rider_id is None:
            return OfferExpirationResult(
                redispatch_order_id=order.id,
            )

        return OfferExpirationResult()

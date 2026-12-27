import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.orders.schemas import (
    OrderCreateRequest,
    OrderDetailResponse,
    OrderResponse,
    OrderStatusUpdateRequest,
)
from app.modules.orders.state_machine import validate_transition
from app.modules.restaurants.models import Restaurant
from app.modules.riders.models import Rider


def generate_request_hash(request: OrderCreateRequest) -> str:
    payload = request.model_dump(mode="json")
    payload["total"] = format(request.total, ".2f")

    serialized_payload = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
    )

    return hashlib.sha256(serialized_payload.encode("utf-8")).hexdigest()


def validate_request_hash(
    order: Order,
    request_hash: str,
) -> None:
    if order.request_hash != request_hash:
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="IDEMPOTENCY_KEY_CONFLICT",
            message="Idempotency key already used with a different payload",
        )


async def create_order(
    db: AsyncSession,
    customer_id: UUID,
    request: OrderCreateRequest,
    idempotency_key: str,
) -> OrderResponse:
    request_hash = generate_request_hash(request)

    try:
        existing_order = await get_existing_order(
            db,
            customer_id,
            idempotency_key,
        )

        if existing_order:
            validate_request_hash(existing_order, request_hash)
            return OrderResponse.model_validate(existing_order)

        restaurant = await db.get(
            Restaurant,
            request.restaurant_id,
        )

        if restaurant is None:
            raise APIError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="RESTAURANT_NOT_FOUND",
                message="Restaurant not found",
            )
        statement = (
            insert(Order)
            .values(
                customer_id=customer_id,
                restaurant_id=restaurant.id,
                total=request.total,
                delivery_latitude=request.delivery_latitude,
                delivery_longitude=request.delivery_longitude,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            .on_conflict_do_nothing(
                constraint="uq_orders_customer_idempotency_key",
            )
            .returning(Order)
        )
        result = await db.execute(statement)
        order = result.scalar_one_or_none()

        if order is None:
            order = await get_existing_order(
                db,
                customer_id,
                idempotency_key,
            )

            if order is None:
                raise RuntimeError("Order missing after idempotency conflict")

            validate_request_hash(order, request_hash)

        response = OrderResponse.model_validate(order)

        await db.commit()

        return response

    except Exception:
        await db.rollback()
        raise


async def get_existing_order(
    db: AsyncSession,
    customer_id: UUID,
    idempotency_key: str,
) -> Order | None:
    statement = select(Order).where(
        Order.customer_id == customer_id,
        Order.idempotency_key == idempotency_key,
    )

    result = await db.execute(statement)
    return result.scalar_one_or_none()


async def can_access_order(
    db: AsyncSession,
    order: Order,
    user: User,
) -> bool:
    if user.role == UserRole.ADMIN:
        return True

    if user.role == UserRole.CUSTOMER:
        return order.customer_id == user.id

    if user.role == UserRole.RESTAURANT:
        restaurant = await db.get(
            Restaurant,
            order.restaurant_id,
        )
        return restaurant is not None and restaurant.user_id == user.id

    if user.role == UserRole.RIDER and order.rider_id is not None:
        rider = await db.get(
            Rider,
            order.rider_id,
        )
        return rider is not None and rider.user_id == user.id

    return False


async def get_order(
    db: AsyncSession,
    order_id: UUID,
    user: User,
) -> OrderDetailResponse:
    order = await db.get(Order, order_id)

    if order is None:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message="Order not found",
        )

    if not await can_access_order(db, order, user):
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="You do not have access to this order",
        )

    return OrderDetailResponse.model_validate(order)


async def update_order_status(
    db: AsyncSession,
    order_id: UUID,
    user: User,
    request: OrderStatusUpdateRequest,
) -> OrderDetailResponse:
    try:
        statement = (
            select(Order)
            .where(Order.id == order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        result = await db.execute(statement)
        order = result.scalar_one_or_none()

        if order is None:
            raise APIError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="ORDER_NOT_FOUND",
                message="Order not found",
            )

        if not await can_access_order(db, order, user):
            raise APIError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="FORBIDDEN",
                message="You do not have access to this order",
            )

        validate_transition(
            order=order,
            new_status=request.status,
            role=user.role,
        )

        await release_order_capacity(
            db,
            order,
            request.status,
        )

        order.status = request.status
        await db.flush()
        await db.refresh(order)

        response = OrderDetailResponse.model_validate(order)

        await db.commit()

        return response

    except Exception:
        await db.rollback()
        raise


async def release_order_capacity(
    db: AsyncSession,
    order: Order,
    new_status: OrderStatus,
) -> None:
    if new_status not in {
        OrderStatus.DELIVERED,
        OrderStatus.CANCELLED,
    }:
        return

    if order.rider_id is not None:
        rider = await db.get(
            Rider,
            order.rider_id,
            with_for_update=True,
            populate_existing=True,
        )

        if rider is None or rider.active_orders < 1:
            raise RuntimeError("Active rider assignment is missing")

        rider.active_orders -= 1
        return

    if new_status != OrderStatus.CANCELLED:
        return

    offer = await db.scalar(
        select(DispatchOffer).where(
            DispatchOffer.order_id == order.id,
            DispatchOffer.status == OfferStatus.PENDING,
        )
    )

    if offer is None:
        return

    rider = await db.get(
        Rider,
        offer.rider_id,
        with_for_update=True,
        populate_existing=True,
    )

    if rider is None or rider.reserved_slots < 1:
        raise RuntimeError("Offer reservation is missing")

    offer = await db.get(
        DispatchOffer,
        offer.id,
        with_for_update=True,
        populate_existing=True,
    )

    if offer is None or offer.status != OfferStatus.PENDING:
        raise RuntimeError("Pending offer changed unexpectedly")

    rider.reserved_slots -= 1

    offer.status = OfferStatus.CANCELLED
    offer.resolved_at = datetime.now(UTC)

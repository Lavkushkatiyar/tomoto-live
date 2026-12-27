import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, status
from fastapi.responses import StreamingResponse
from kombu.exceptions import OperationalError
from starlette.concurrency import run_in_threadpool

from app.core.redis import RedisClient
from app.modules.auth.dependencies import (
    CurrentUser,
    DatabaseSession,
    require_roles,
)
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.orders.enums import OrderStatus
from app.modules.orders.schemas import (
    OrderCreateRequest,
    OrderDetailResponse,
    OrderResponse,
    OrderStatusUpdateRequest,
)
from app.modules.orders.service import create_order, get_order, update_order_status
from app.modules.tracking.enums import TrackingEventType
from app.modules.tracking.events import publish_tracking_event
from app.modules.tracking.stream import stream_order_tracking
from app.workers.celery_app import DISPATCH_ORDER_TASK, celery_app

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/orders",
    tags=["Orders"],
)

CustomerUser = Annotated[
    User,
    Depends(require_roles(UserRole.CUSTOMER)),
]
TrackingUser = Annotated[
    User,
    Depends(require_roles(UserRole.CUSTOMER, UserRole.ADMIN)),
]
IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=r"\S",
    ),
]


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def place_order(
    request: OrderCreateRequest,
    customer: CustomerUser,
    db: DatabaseSession,
    idempotency_key: IdempotencyKey,
) -> OrderResponse:
    return await create_order(
        db=db,
        customer_id=customer.id,
        request=request,
        idempotency_key=idempotency_key,
    )


@router.get(
    "/{order_id}",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
)
async def retrieve_order(
    order_id: UUID,
    user: CurrentUser,
    db: DatabaseSession,
) -> OrderDetailResponse:
    return await get_order(
        db=db,
        order_id=order_id,
        user=user,
    )


@router.post(
    "/{order_id}/status",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
)
async def change_order_status(
    order_id: UUID,
    request: OrderStatusUpdateRequest,
    user: CurrentUser,
    db: DatabaseSession,
    redis: RedisClient,
) -> OrderDetailResponse:
    response = await update_order_status(
        db=db,
        order_id=order_id,
        user=user,
        request=request,
    )

    if response.status == OrderStatus.READY:
        try:
            await run_in_threadpool(
                celery_app.send_task,
                DISPATCH_ORDER_TASK,
                args=[str(order_id)],
                retry=False,
            )
        except OperationalError:
            logger.exception(
                "Failed to enqueue dispatch for order %s",
                order_id,
            )
    event = (
        TrackingEventType.ORDER_COMPLETED
        if response.status
        in {
            OrderStatus.DELIVERED,
            OrderStatus.CANCELLED,
        }
        else TrackingEventType.STATUS_UPDATED
    )

    await publish_tracking_event(
        redis,
        order_id,
        event,
    )
    return response


@router.get(
    "/{order_id}/track",
    response_class=StreamingResponse,
)
async def track_order(
    order_id: UUID,
    request: Request,
    customer: TrackingUser,
    db: DatabaseSession,
    redis: RedisClient,
) -> StreamingResponse:
    await get_order(
        db=db,
        order_id=order_id,
        user=customer,
    )

    await db.rollback()

    return StreamingResponse(
        stream_order_tracking(
            request,
            redis,
            order_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from app.modules.auth.dependencies import (
    CurrentUser,
    DatabaseSession,
    require_roles,
)
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.orders.schemas import (
    OrderCreateRequest,
    OrderDetailResponse,
    OrderResponse,
)
from app.modules.orders.service import create_order, get_order

router = APIRouter(
    prefix="/api/orders",
    tags=["Orders"],
)

CustomerUser = Annotated[
    User,
    Depends(require_roles(UserRole.CUSTOMER)),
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

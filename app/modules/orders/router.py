from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.modules.auth.dependencies import (
    DatabaseSession,
    require_roles,
)
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.orders.schemas import (
    OrderCreateRequest,
    OrderResponse,
)
from app.modules.orders.service import create_order

router = APIRouter(
    prefix="/api/orders",
    tags=["Orders"],
)

CustomerUser = Annotated[
    User,
    Depends(require_roles(UserRole.CUSTOMER)),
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
) -> OrderResponse:
    return await create_order(db, customer.id, request)

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.core.config import Settings, get_settings
from app.core.redis import RedisClient
from app.modules.auth.dependencies import (
    DatabaseSession,
    require_roles,
)
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.support.enums import DelayReason
from app.modules.support.schemas import (
    AdminOrdersResponse,
    SupportAnswerResponse,
    SupportAskRequest,
)
from app.modules.support.service import (
    answer_customer_question,
    list_admin_orders,
)

CustomerUser = Annotated[
    User,
    Depends(require_roles(UserRole.CUSTOMER)),
]
AdminUser = Annotated[
    User,
    Depends(require_roles(UserRole.ADMIN)),
]
AppSettings = Annotated[Settings, Depends(get_settings)]

router = APIRouter(
    prefix="/api/support",
    tags=["Customer Support"],
)
admin_router = APIRouter(
    prefix="/api/admin",
    tags=["Admin"],
)


@router.post(
    "/ask",
    response_model=SupportAnswerResponse,
    status_code=status.HTTP_200_OK,
)
async def ask_support(
    request: SupportAskRequest,
    customer: CustomerUser,
    db: DatabaseSession,
    redis: RedisClient,
    settings: AppSettings,
) -> SupportAnswerResponse:
    return await answer_customer_question(
        db=db,
        redis=redis,
        customer=customer,
        request=request,
        settings=settings,
    )


@admin_router.get(
    "/orders",
    response_model=AdminOrdersResponse,
    status_code=status.HTTP_200_OK,
)
async def retrieve_admin_orders(
    user: AdminUser,
    db: DatabaseSession,
    redis: RedisClient,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
    delay_reason: DelayReason | None = None,
) -> AdminOrdersResponse:
    return await list_admin_orders(
        db=db,
        redis=redis,
        limit=limit,
        offset=offset,
        delay_reason=delay_reason,
    )

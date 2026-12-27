import logging
from datetime import UTC, datetime

import httpx
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.modules.auth.models import User
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.support.delay import classify_delay_reason, deterministic_answer
from app.modules.support.enums import DelayReason
from app.modules.support.openrouter import answer_is_consistent, generate_ai_answer
from app.modules.support.schemas import (
    AdminOrderItem,
    AdminOrdersResponse,
    SupportAnswerResponse,
    SupportAskRequest,
)
from app.modules.support.tools import (
    get_support_order_context,
    load_order_context,
)

logger = logging.getLogger(__name__)


async def answer_customer_question(
    db: AsyncSession,
    redis: Redis,
    customer: User,
    request: SupportAskRequest,
    settings: Settings,
) -> SupportAnswerResponse:
    context = await get_support_order_context(
        db=db,
        redis=redis,
        order_id=request.order_id,
        customer=customer,
    )
    fallback = deterministic_answer(context)
    await db.commit()

    try:
        ai_answer = await generate_ai_answer(
            question=request.question,
            context=context,
            settings=settings,
        )
    except (
        TimeoutError,
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
    ) as exc:
        logger.warning("OpenRouter support answer failed: %s", exc)
        ai_answer = None

    if ai_answer is None or not answer_is_consistent(ai_answer, context):
        return fallback
    return fallback.model_copy(update={"answer": ai_answer})


async def list_admin_orders(
    db: AsyncSession,
    redis: Redis,
    *,
    limit: int,
    offset: int,
    delay_reason: DelayReason | None = None,
) -> AdminOrdersResponse:
    orders = await db.scalars(
        select(Order)
        .where(
            Order.status.not_in(
                {OrderStatus.DELIVERED, OrderStatus.CANCELLED},
            )
        )
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
        .offset(offset)
    )
    now = datetime.now(UTC)
    items: list[AdminOrderItem] = []
    for order in orders:
        context = await load_order_context(db, redis, order)
        reason = classify_delay_reason(context)
        if reason is None or (delay_reason is not None and reason != delay_reason):
            continue
        updated_at = order.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        waiting_seconds = max(0, int((now - updated_at).total_seconds()))
        items.append(
            AdminOrderItem(
                id=order.id,
                status=order.status,
                delay_reason=reason,
                waiting_seconds=waiting_seconds,
            )
        )
    return AdminOrdersResponse(orders=items)

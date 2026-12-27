import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.dispatch.services import (
    OfferExpirationResult,
    dispatch_order,
    expire_dispatch_offer,
)
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.riders.service import cleanup_offline_riders
from app.workers.celery_app import (
    DISPATCH_ORDER_TASK,
    EXPIRE_OFFER_TASK,
    RECONCILE_DISPATCH_TASK,
    celery_app,
)


@asynccontextmanager
async def worker_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    settings = get_settings()

    engine = create_async_engine(
        settings.database_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": 5},
    )

    try:
        yield async_sessionmaker(
            engine,
            expire_on_commit=False,
        )
    finally:
        await engine.dispose()


async def run_dispatch(
    order_id: UUID,
) -> tuple[UUID, datetime] | None:
    settings = get_settings()

    async with (
        worker_sessions() as sessions,
        Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        ) as redis,
    ):
        offer_id = await dispatch_order(
            sessions,
            redis,
            order_id,
        )

        if offer_id is None:
            return None

        async with sessions() as db:
            offer = await db.get(DispatchOffer, offer_id)

            if offer is None or offer.status != OfferStatus.PENDING:
                return None

            return offer.id, offer.expires_at


async def run_expiration(
    offer_id: UUID,
) -> OfferExpirationResult:
    async with worker_sessions() as sessions, sessions() as db:
        return await expire_dispatch_offer(db, offer_id)


@celery_app.task(name=DISPATCH_ORDER_TASK, acks_late=True)
def dispatch_order_task(order_id: str) -> str | None:
    result = asyncio.run(run_dispatch(UUID(order_id)))
    if result is None:
        return None

    offer_id, expires_at = result
    celery_app.send_task(
        EXPIRE_OFFER_TASK,
        args=[str(offer_id)],
        eta=expires_at,
    )
    return str(offer_id)


@celery_app.task(
    name=EXPIRE_OFFER_TASK,
    acks_late=True,
)
def expire_offer_task(offer_id: str) -> None:
    result = asyncio.run(run_expiration(UUID(offer_id)))

    if result.retry_at is not None:
        celery_app.send_task(
            EXPIRE_OFFER_TASK,
            args=[offer_id],
            eta=result.retry_at,
        )
        return

    if result.redispatch_order_id is not None:
        celery_app.send_task(
            DISPATCH_ORDER_TASK,
            args=[str(result.redispatch_order_id)],
        )


async def collect_reconciliation_work() -> tuple[
    list[UUID],
    list[UUID],
]:
    now = datetime.now(UTC)
    async with worker_sessions() as sessions, sessions() as db:
        expired_offer_ids = await db.scalars(
            select(DispatchOffer.id).where(
                DispatchOffer.status == OfferStatus.PENDING,
                DispatchOffer.expires_at <= now,
            )
        )

        pending_offer_exists = (
            select(DispatchOffer.id)
            .where(
                DispatchOffer.order_id == Order.id,
                DispatchOffer.status == OfferStatus.PENDING,
            )
            .exists()
        )

        ready_order_ids = await db.scalars(
            select(Order.id).where(
                Order.status == OrderStatus.READY,
                Order.rider_id.is_(None),
                or_(Order.dispatch_retry_at.is_(None), Order.dispatch_retry_at <= now),
                ~pending_offer_exists,
            )
        )

        return list(expired_offer_ids), list(ready_order_ids)


@celery_app.task(name=RECONCILE_DISPATCH_TASK)
def reconcile_dispatch_task() -> None:
    expired_offers, ready_orders = asyncio.run(collect_reconciliation_work())

    for offer_id in expired_offers:
        celery_app.send_task(
            EXPIRE_OFFER_TASK,
            args=[str(offer_id)],
        )

    for order_id in ready_orders:
        celery_app.send_task(
            DISPATCH_ORDER_TASK,
            args=[str(order_id)],
        )


async def run_rider_cleanup() -> None:
    async with Redis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    ) as redis:
        await cleanup_offline_riders(redis)


@celery_app.task(name="tomato.riders.cleanup")
def cleanup_riders_task() -> None:
    asyncio.run(run_rider_cleanup())

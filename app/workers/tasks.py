import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID

from redis.asyncio import Redis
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
from app.workers.celery_app import DISPATCH_ORDER_TASK, EXPIRE_OFFER_TASK, celery_app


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


@celery_app.task(
    name=DISPATCH_ORDER_TASK,
    acks_late=True,
)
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

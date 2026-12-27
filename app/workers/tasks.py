import asyncio
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import (
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.modules.dispatch.services import dispatch_order
from app.workers.celery_app import DISPATCH_ORDER_TASK, celery_app


async def run_dispatch(order_id: UUID) -> UUID | None:
    settings = get_settings()

    engine = create_async_engine(
        settings.database_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": 5},
    )

    sessions = async_sessionmaker(
        engine,
        expire_on_commit=False,
    )

    try:
        async with Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        ) as redis:
            return await dispatch_order(
                sessions,
                redis,
                order_id,
            )
    finally:
        await engine.dispose()


@celery_app.task(
    name=DISPATCH_ORDER_TASK,
    acks_late=True,
)
def dispatch_order_task(order_id: str) -> str | None:
    offer_id = asyncio.run(run_dispatch(UUID(order_id)))

    return str(offer_id) if offer_id is not None else None

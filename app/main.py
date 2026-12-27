import logging

from fastapi import FastAPI, HTTPException, status
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.redis import RedisClient, redis_lifespan
from app.db.session import SessionLocal
from app.modules.auth.router import router as auth_router
from app.modules.evaluation.router import router as evaluation_router
from app.modules.orders.router import router as orders_router
from app.modules.payments.router import router as payments_router
from app.modules.riders.router import router as riders_router
from app.modules.support.router import admin_router
from app.modules.support.router import router as support_router

logger = logging.getLogger(__name__)
settings = get_settings()


app = FastAPI(
    title=settings.app_name,
    lifespan=redis_lifespan,
)
register_exception_handlers(app)

app.include_router(auth_router)
app.include_router(evaluation_router)
app.include_router(orders_router)
app.include_router(payments_router)
app.include_router(riders_router)
app.include_router(support_router)
app.include_router(admin_router)


@app.get("/health", tags=["Health"])
async def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready", tags=["Health"])
async def readiness_check(redis: RedisClient) -> dict[str, str]:
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.exception("Database readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc

    try:
        if not await redis.ping():
            raise RedisError("Redis did not acknowledge PING")
    except RedisError as exc:
        logger.exception("Redis readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis unavailable",
        ) from exc

    return {"status": "ready"}

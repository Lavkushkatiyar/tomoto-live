from celery import Celery

from app.core.config import get_settings

settings = get_settings()

DISPATCH_ORDER_TASK = "tomato.dispatch.order"
EXPIRE_OFFER_TASK = "tomato.dispatch.expire_offer"
RECONCILE_DISPATCH_TASK = "tomato.dispatch.reconcile"

celery_app = Celery(
    "tomato_live",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.workers.tasks"],
)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
    result_expires=300,
)
celery_app.conf.beat_schedule = {
    "reconcile-dispatch": {
        "task": RECONCILE_DISPATCH_TASK,
        "schedule": float(settings.dispatch_retry_interval_seconds),
    },
    "cleanup-offline-riders": {
        "task": "tomato.riders.cleanup",
        "schedule": 60.0,
    },
}


@celery_app.task(name="tomato.worker.ping")
def worker_ping() -> str:
    return "pong"

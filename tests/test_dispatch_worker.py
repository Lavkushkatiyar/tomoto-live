from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

import pytest

from app.modules.dispatch.services import OfferExpirationResult
from app.workers import tasks
from app.workers.celery_app import (
    DISPATCH_ORDER_TASK,
    EXPIRE_OFFER_TASK,
    RECONCILE_DISPATCH_TASK,
    celery_app,
)


def test_celery_registers_dispatch_expiration_and_ping_tasks() -> None:
    assert celery_app.tasks[DISPATCH_ORDER_TASK].name == DISPATCH_ORDER_TASK
    assert celery_app.tasks[DISPATCH_ORDER_TASK].acks_late
    assert celery_app.tasks[EXPIRE_OFFER_TASK].name == EXPIRE_OFFER_TASK
    assert celery_app.tasks[EXPIRE_OFFER_TASK].acks_late
    assert celery_app.tasks["tomato.worker.ping"].apply().get() == "pong"
    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.include == ["app.workers.tasks"]


def test_reconciliation_routes_ready_orders_and_expired_offers_to_their_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offer_id, order_id = uuid4(), uuid4()
    collect = AsyncMock(return_value=([offer_id], [order_id]))
    publish = Mock()
    monkeypatch.setattr(tasks, "collect_reconciliation_work", collect)
    monkeypatch.setattr(celery_app, "send_task", publish)

    celery_app.tasks[RECONCILE_DISPATCH_TASK].apply(throw=True)

    assert (
        celery_app.conf.beat_schedule["reconcile-dispatch"]["task"]
        == RECONCILE_DISPATCH_TASK
    )
    collect.assert_awaited_once_with()
    assert publish.call_args_list == [
        call(EXPIRE_OFFER_TASK, args=[str(offer_id)]),
        call(DISPATCH_ORDER_TASK, args=[str(order_id)]),
    ]


@pytest.mark.parametrize("offer_found", [True, False])
def test_dispatch_task_schedules_expiration_only_for_a_pending_offer(
    monkeypatch: pytest.MonkeyPatch, offer_found: bool
) -> None:
    order_id = uuid4()
    offer_id = uuid4() if offer_found else None
    expires_at = datetime.now(UTC) + timedelta(seconds=30)
    run_dispatch = AsyncMock(return_value=(offer_id, expires_at) if offer_id else None)
    publish = Mock()
    monkeypatch.setattr(tasks, "run_dispatch", run_dispatch)
    monkeypatch.setattr(celery_app, "send_task", publish)

    result = celery_app.tasks[DISPATCH_ORDER_TASK].apply(
        args=[str(order_id)], throw=True
    )

    assert result.get() == (str(offer_id) if offer_id is not None else None)
    run_dispatch.assert_awaited_once_with(order_id)
    if offer_id is None:
        publish.assert_not_called()
    else:
        publish.assert_called_once_with(
            EXPIRE_OFFER_TASK, args=[str(offer_id)], eta=expires_at
        )


@pytest.mark.parametrize("outcome", ["retry", "redispatch", "resolved"])
def test_expiration_task_publishes_only_the_required_followup(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    offer_id, order_id = uuid4(), uuid4()
    retry_at = datetime.now(UTC) + timedelta(seconds=10)
    expiration = {
        "retry": OfferExpirationResult(retry_at=retry_at),
        "redispatch": OfferExpirationResult(redispatch_order_id=order_id),
        "resolved": OfferExpirationResult(),
    }[outcome]
    run_expiration = AsyncMock(return_value=expiration)
    publish = Mock()
    monkeypatch.setattr(tasks, "run_expiration", run_expiration)
    monkeypatch.setattr(celery_app, "send_task", publish)

    result = celery_app.tasks[EXPIRE_OFFER_TASK].apply(args=[str(offer_id)], throw=True)

    assert result.get() is None
    run_expiration.assert_awaited_once_with(offer_id)
    if outcome == "retry":
        publish.assert_called_once_with(
            EXPIRE_OFFER_TASK, args=[str(offer_id)], eta=retry_at
        )
    elif outcome == "redispatch":
        publish.assert_called_once_with(DISPATCH_ORDER_TASK, args=[str(order_id)])
    else:
        publish.assert_not_called()


def test_dispatch_task_rejects_malformed_order_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_dispatch = AsyncMock()
    monkeypatch.setattr(tasks, "run_dispatch", run_dispatch)

    with pytest.raises(ValueError):
        celery_app.tasks[DISPATCH_ORDER_TASK].apply(args=["invalid"], throw=True)

    run_dispatch.assert_not_awaited()

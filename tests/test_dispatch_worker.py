from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.workers import tasks
from app.workers.celery_app import DISPATCH_ORDER_TASK, celery_app


def test_celery_registers_dispatch_and_ping_tasks() -> None:
    assert celery_app.tasks[DISPATCH_ORDER_TASK].name == DISPATCH_ORDER_TASK
    assert celery_app.tasks[DISPATCH_ORDER_TASK].acks_late
    assert celery_app.tasks["tomato.worker.ping"].apply().get() == "pong"
    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.include == ["app.workers.tasks"]


@pytest.mark.parametrize("offer_found", [True, False])
def test_dispatch_task_parses_order_id_and_serializes_result(
    monkeypatch: pytest.MonkeyPatch, offer_found: bool
) -> None:
    order_id = uuid4()
    offer_id = uuid4() if offer_found else None
    run_dispatch = AsyncMock(return_value=offer_id)
    monkeypatch.setattr(tasks, "run_dispatch", run_dispatch)

    result = celery_app.tasks[DISPATCH_ORDER_TASK].apply(
        args=[str(order_id)], throw=True
    )

    assert result.get() == (str(offer_id) if offer_id is not None else None)
    run_dispatch.assert_awaited_once_with(order_id)


def test_dispatch_task_rejects_malformed_order_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_dispatch = AsyncMock()
    monkeypatch.setattr(tasks, "run_dispatch", run_dispatch)

    with pytest.raises(ValueError):
        celery_app.tasks[DISPATCH_ORDER_TASK].apply(args=["invalid"], throw=True)

    run_dispatch.assert_not_awaited()

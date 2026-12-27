from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.redis import get_redis
from app.db.session import get_db
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.support import openrouter, service
from app.modules.support.delay import SupportOrderContext, classify_delay_reason
from app.modules.support.openrouter import _parse_tool_calls
from app.modules.support.router import admin_router, router
from app.modules.support.schemas import (
    DelayReason,
    SupportAnswerResponse,
    SupportAskRequest,
)


@pytest.fixture
def support_app() -> Iterator[FastAPI]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)
    app.include_router(admin_router)
    app.state.db = AsyncMock(spec=AsyncSession)
    app.state.redis = AsyncMock(spec=Redis)
    app.dependency_overrides[get_db] = lambda: app.state.db
    app.dependency_overrides[get_redis] = lambda: app.state.redis
    app.dependency_overrides[get_settings] = lambda: Settings()

    yield app

    app.dependency_overrides.clear()


def _order(
    *,
    status: OrderStatus = OrderStatus.READY,
    payment_status: PaymentStatus = PaymentStatus.SUCCEEDED,
    rider_id: UUID | None = None,
    dispatch_retry_at: datetime | None = None,
) -> Order:
    now = datetime.now(UTC)
    return Order(
        id=uuid4(),
        customer_id=uuid4(),
        restaurant_id=uuid4(),
        rider_id=rider_id,
        status=status,
        payment_status=payment_status,
        total=25,
        delivery_latitude=12.9,
        delivery_longitude=77.6,
        idempotency_key="test",
        request_hash="hash",
        dispatch_cycle=1,
        dispatch_retry_at=dispatch_retry_at,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.parametrize(
    (
        "order_status",
        "payment_status",
        "rider_id",
        "rider_online",
        "retry_at",
        "reason",
    ),
    [
        (
            OrderStatus.PLACED,
            PaymentStatus.SUCCEEDED,
            None,
            None,
            None,
            DelayReason.RESTAURANT_ACCEPTANCE_PENDING,
        ),
        (
            OrderStatus.ACCEPTED,
            PaymentStatus.SUCCEEDED,
            None,
            None,
            None,
            DelayReason.RESTAURANT_PREPARATION,
        ),
        (
            OrderStatus.READY,
            PaymentStatus.SUCCEEDED,
            None,
            None,
            None,
            DelayReason.UNKNOWN,
        ),
        (
            OrderStatus.READY,
            PaymentStatus.SUCCEEDED,
            None,
            None,
            datetime.now(UTC),
            DelayReason.UNKNOWN,
        ),
        (
            OrderStatus.READY,
            PaymentStatus.SUCCEEDED,
            uuid4(),
            False,
            None,
            DelayReason.RIDER_OFFLINE,
        ),
        (
            OrderStatus.PICKED_UP,
            PaymentStatus.SUCCEEDED,
            uuid4(),
            True,
            None,
            DelayReason.IN_TRANSIT,
        ),
        (
            OrderStatus.READY,
            PaymentStatus.PENDING,
            None,
            None,
            None,
            DelayReason.PAYMENT_PENDING,
        ),
    ],
)
def test_classify_delay_reason_uses_observed_order_facts(
    order_status: OrderStatus,
    payment_status: PaymentStatus,
    rider_id: UUID | None,
    rider_online: bool | None,
    retry_at: datetime | None,
    reason: DelayReason,
) -> None:
    order = _order(
        status=order_status,
        payment_status=payment_status,
        rider_id=rider_id,
        dispatch_retry_at=retry_at,
    )
    context = SupportOrderContext(
        order=order,
        offers=(),
        rider_online=rider_online,
        eta_seconds=None,
    )

    assert classify_delay_reason(context) == reason


def test_customer_support_requires_customer_and_returns_validated_facts(
    support_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customer = User(
        id=uuid4(),
        email="customer@example.com",
        password_hash="unused",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    response = SupportAnswerResponse(
        answer="Your order is being prepared.",
        order_id=uuid4(),
        status=OrderStatus.ACCEPTED,
        delay_reason=DelayReason.RESTAURANT_PREPARATION,
        eta_seconds=None,
    )
    support_app.state.db.get.return_value = customer
    answer_question = AsyncMock(return_value=response)
    monkeypatch.setattr(
        "app.modules.support.router.answer_customer_question",
        answer_question,
    )

    token = create_access_token(customer.id, customer.role)
    with TestClient(support_app) as client:
        result = client.post(
            "/api/support/ask",
            json={"order_id": str(response.order_id), "question": "Any update?"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert result.status_code == 200
    assert result.json()["delay_reason"] == "RESTAURANT_PREPARATION"
    answer_question.assert_awaited_once()
    assert answer_question.await_args is not None
    assert answer_question.await_args.kwargs["customer"].id == customer.id


def test_customer_support_rejects_non_customer(
    support_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rider = User(
        id=uuid4(),
        email="rider@example.com",
        password_hash="unused",
        role=UserRole.RIDER,
        is_active=True,
    )
    support_app.state.db.get.return_value = rider
    answer_question = AsyncMock()
    monkeypatch.setattr(
        "app.modules.support.router.answer_customer_question",
        answer_question,
    )

    token = create_access_token(rider.id, rider.role)
    with TestClient(support_app) as client:
        result = client.post(
            "/api/support/ask",
            json={"order_id": str(uuid4()), "question": "Any update?"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert result.status_code == 403
    answer_question.assert_not_awaited()


def test_admin_orders_is_admin_only(
    support_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customer = User(
        id=uuid4(),
        email="customer@example.com",
        password_hash="unused",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    support_app.state.db.get.return_value = customer
    list_orders = AsyncMock()
    monkeypatch.setattr(
        "app.modules.support.router.list_admin_orders",
        list_orders,
    )

    token = create_access_token(customer.id, customer.role)
    with TestClient(support_app) as client:
        result = client.get(
            "/api/admin/orders",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert result.status_code == 403
    list_orders.assert_not_awaited()


@pytest.mark.asyncio
async def test_openrouter_function_call_results_are_scoped_and_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = _order()
    context = SupportOrderContext(
        order=order,
        offers=(),
        rider_online=None,
        eta_seconds=None,
    )
    responses = [
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "call_payment",
                                "type": "function",
                                "function": {
                                    "name": "get_payment_status",
                                    "arguments": '{"order_id":"{}"}',
                                },
                            }
                        ],
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Payment has succeeded.",
                    }
                }
            ]
        },
    ]
    post_openrouter = AsyncMock(side_effect=responses)
    monkeypatch.setattr(
        "app.modules.support.openrouter._post_openrouter",
        post_openrouter,
    )

    answer = await openrouter.generate_ai_answer(
        question="Did my payment go through?",
        context=context,
        settings=Settings(
            openrouter_api_key=SecretStr("test-key"),
            openrouter_model="test/model",
        ),
    )

    assert answer == "Payment has succeeded."
    assert post_openrouter.await_count == 2
    followup_payload = post_openrouter.await_args_list[1].args[1]
    tool_message = followup_payload["messages"][-1]
    assert tool_message["name"] == "get_payment_status"
    assert str(order.id) in tool_message["content"]
    assert followup_payload["tool_choice"] == "none"


def test_openrouter_accepts_only_the_empty_tool_argument_placeholder() -> None:
    tool_call = {
        "id": "call_status",
        "type": "function",
        "function": {
            "name": "get_order_status",
            "arguments": '{"order_id":"{}"}',
        },
    }

    assert _parse_tool_calls({"tool_calls": [tool_call]}) == [
        {"id": "call_status", "name": "get_order_status"}
    ]

    tool_call["function"]["arguments"] = '{"order_id":"arbitrary-order-id"}'
    with pytest.raises(ValueError, match="caller-supplied arguments"):
        _parse_tool_calls({"tool_calls": [tool_call]})


@pytest.mark.asyncio
async def test_openrouter_failure_has_deterministic_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order = _order(status=OrderStatus.ACCEPTED)
    context = SupportOrderContext(
        order=order,
        offers=(),
        rider_online=None,
        eta_seconds=900,
    )
    monkeypatch.setattr(
        service,
        "get_support_order_context",
        AsyncMock(return_value=context),
    )
    post_openrouter = AsyncMock(side_effect=httpx_error())
    monkeypatch.setattr(
        "app.modules.support.openrouter._post_openrouter",
        post_openrouter,
    )

    answer = await service.answer_customer_question(
        db=AsyncMock(),
        redis=AsyncMock(),
        customer=User(
            id=order.customer_id,
            email="customer@example.com",
            password_hash="unused",
            role=UserRole.CUSTOMER,
            is_active=True,
        ),
        request=SupportAskRequest(
            order_id=order.id,
            question="Why is it taking so long?",
        ),
        settings=Settings(
            openrouter_api_key=SecretStr("test-key"),
            openrouter_model="test/model",
        ),
    )

    assert answer.delay_reason == DelayReason.RESTAURANT_PREPARATION
    assert "preparing" in answer.answer


def httpx_error() -> Exception:
    import httpx

    return httpx.ConnectError("provider unavailable")

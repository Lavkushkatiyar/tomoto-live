from collections.abc import Iterator
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import register_exception_handlers
from app.db.session import get_db
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.router import change_order_status, router
from app.modules.orders.schemas import OrderResponse, OrderStatusUpdateRequest
from app.modules.tracking.enums import TrackingEventType


@pytest.fixture
def orders_app() -> Iterator[FastAPI]:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)

    db = AsyncMock()
    app.state.db = db
    app.dependency_overrides[get_db] = lambda: db

    yield app

    app.dependency_overrides.clear()


def test_create_order_endpoint_returns_created_order(
    orders_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customer = User(
        id=uuid4(),
        email="customer@example.com",
        password_hash="unused",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    orders_app.state.db.get.return_value = customer
    order_response = OrderResponse(
        id=uuid4(),
        status=OrderStatus.PLACED,
        total=Decimal("24.50"),
        payment_status=PaymentStatus.PENDING,
    )
    create_order = AsyncMock(return_value=order_response)
    monkeypatch.setattr("app.modules.orders.router.create_order", create_order)
    payload = {
        "restaurant_id": str(uuid4()),
        "total": "24.50",
        "delivery_latitude": 12.9352,
        "delivery_longitude": 77.6245,
    }
    token = create_access_token(customer.id, customer.role)
    idempotency_key = "order-create-test-key"

    with TestClient(orders_app) as client:
        response = client.post(
            "/api/orders",
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": idempotency_key,
            },
        )

    assert response.status_code == 201
    assert response.json() == {
        "id": str(order_response.id),
        "status": "PLACED",
        "total": 24.5,
        "payment_status": "PENDING",
    }
    create_order.assert_awaited_once()
    assert create_order.await_args is not None
    assert create_order.await_args.kwargs["db"] is orders_app.state.db
    assert create_order.await_args.kwargs["customer_id"] == customer.id
    assert create_order.await_args.kwargs["request"].restaurant_id == UUID(
        payload["restaurant_id"]
    )
    assert create_order.await_args.kwargs["idempotency_key"] == idempotency_key


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        (None, 401),
        (UserRole.RIDER, 403),
    ],
)
def test_create_order_endpoint_requires_customer_role(
    orders_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    role: UserRole | None,
    expected_status: int,
) -> None:
    create_order = AsyncMock()
    monkeypatch.setattr("app.modules.orders.router.create_order", create_order)
    headers: dict[str, str] = {}

    if role is not None:
        user = User(
            id=uuid4(),
            email="rider@example.com",
            password_hash="unused",
            role=role,
            is_active=True,
        )
        orders_app.state.db.get.return_value = user
        headers["Authorization"] = f"Bearer {create_access_token(user.id, role)}"

    with TestClient(orders_app) as client:
        response = client.post(
            "/api/orders",
            json={
                "restaurant_id": str(uuid4()),
                "total": "24.50",
                "delivery_latitude": 12.9352,
                "delivery_longitude": 77.6245,
            },
            headers={**headers, "Idempotency-Key": "order-role-test-key"},
        )

    assert response.status_code == expected_status
    create_order.assert_not_awaited()


def test_create_order_endpoint_validates_order_payload(
    orders_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    customer = User(
        id=uuid4(),
        email="customer@example.com",
        password_hash="unused",
        role=UserRole.CUSTOMER,
        is_active=True,
    )
    orders_app.state.db.get.return_value = customer
    create_order = AsyncMock()
    monkeypatch.setattr("app.modules.orders.router.create_order", create_order)
    token = create_access_token(customer.id, customer.role)

    with TestClient(orders_app) as client:
        response = client.post(
            "/api/orders",
            json={
                "restaurant_id": str(uuid4()),
                "total": "0",
                "delivery_latitude": 95,
                "delivery_longitude": 200,
            },
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": "invalid-order-test-key",
            },
        )

    assert response.status_code == 422
    assert create_order.await_count == 0


@pytest.mark.parametrize(
    ("status", "expected_event"),
    [
        (OrderStatus.ACCEPTED, TrackingEventType.STATUS_UPDATED),
        (OrderStatus.DELIVERED, TrackingEventType.ORDER_COMPLETED),
        (OrderStatus.CANCELLED, TrackingEventType.ORDER_COMPLETED),
    ],
)
@pytest.mark.asyncio
async def test_change_order_status_publishes_matching_tracking_event(
    monkeypatch: pytest.MonkeyPatch,
    status: OrderStatus,
    expected_event: TrackingEventType,
) -> None:
    order_id = uuid4()
    user = User(
        id=uuid4(),
        email="operator@example.com",
        password_hash="unused",
        role=UserRole.ADMIN,
        is_active=True,
    )
    response = OrderResponse(
        id=order_id,
        status=status,
        total=Decimal("24.50"),
        payment_status=PaymentStatus.PENDING,
    )
    update_status = AsyncMock(return_value=response)
    publish_event = AsyncMock()
    redis = AsyncMock()
    monkeypatch.setattr("app.modules.orders.router.update_order_status", update_status)
    monkeypatch.setattr(
        "app.modules.orders.router.publish_tracking_event", publish_event
    )

    result = await change_order_status(
        order_id,
        OrderStatusUpdateRequest(status=status),
        user,
        AsyncMock(),
        redis,
    )

    assert result is response
    publish_event.assert_awaited_once_with(redis, order_id, expected_event)

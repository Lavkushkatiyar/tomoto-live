from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import status

from app.core.exceptions import APIError
from app.modules.auth.enums import UserRole
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.orders.state_machine import (
    ALLOWED_TRANSITIONS,
    validate_transition,
)


def build_order(
    current_status: OrderStatus,
    payment_status: PaymentStatus = PaymentStatus.SUCCEEDED,
    rider_id: UUID | None = None,
) -> Order:
    return Order(
        id=uuid4(),
        customer_id=uuid4(),
        restaurant_id=uuid4(),
        rider_id=rider_id,
        status=current_status,
        payment_status=payment_status,
        total=Decimal("12.50"),
        delivery_latitude=12.5,
        delivery_longitude=77.5,
        idempotency_key="test-idempotency-key",
        request_hash="a" * 64,
    )


@pytest.mark.parametrize(
    ("current_status", "new_status", "role"),
    [
        (current_status, new_status, role)
        for (current_status, new_status), roles in ALLOWED_TRANSITIONS.items()
        for role in roles
    ],
)
def test_validate_transition_allows_permitted_transitions(
    current_status: OrderStatus,
    new_status: OrderStatus,
    role: UserRole,
) -> None:
    order = build_order(
        current_status,
        payment_status=PaymentStatus.SUCCEEDED,
        rider_id=uuid4(),
    )

    assert validate_transition(order, new_status, role) is None


@pytest.mark.parametrize(
    ("current_status", "new_status"),
    [
        (OrderStatus.PLACED, OrderStatus.READY),
        (OrderStatus.PLACED, OrderStatus.DELIVERED),
        (OrderStatus.ACCEPTED, OrderStatus.PICKED_UP),
        (OrderStatus.READY, OrderStatus.ACCEPTED),
        (OrderStatus.PICKED_UP, OrderStatus.CANCELLED),
        (OrderStatus.DELIVERED, OrderStatus.CANCELLED),
        (OrderStatus.CANCELLED, OrderStatus.PLACED),
        (OrderStatus.PLACED, OrderStatus.PLACED),
    ],
)
def test_validate_transition_rejects_invalid_status_changes(
    current_status: OrderStatus,
    new_status: OrderStatus,
) -> None:
    order = build_order(current_status, rider_id=uuid4())

    with pytest.raises(APIError) as error:
        validate_transition(order, new_status, UserRole.ADMIN)

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "INVALID_STATUS_TRANSITION"


@pytest.mark.parametrize(
    ("current_status", "new_status", "role"),
    [
        (OrderStatus.PLACED, OrderStatus.ACCEPTED, UserRole.CUSTOMER),
        (OrderStatus.ACCEPTED, OrderStatus.READY, UserRole.RIDER),
        (OrderStatus.READY, OrderStatus.PICKED_UP, UserRole.RESTAURANT),
        (OrderStatus.PICKED_UP, OrderStatus.DELIVERED, UserRole.CUSTOMER),
        (OrderStatus.PLACED, OrderStatus.CANCELLED, UserRole.RESTAURANT),
        (OrderStatus.ACCEPTED, OrderStatus.CANCELLED, UserRole.CUSTOMER),
    ],
)
def test_validate_transition_rejects_disallowed_roles(
    current_status: OrderStatus,
    new_status: OrderStatus,
    role: UserRole,
) -> None:
    order = build_order(current_status, rider_id=uuid4())

    with pytest.raises(APIError) as error:
        validate_transition(order, new_status, role)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN
    assert error.value.code == "FORBIDDEN"


def test_accept_transition_requires_succeeded_payment() -> None:
    order = build_order(
        OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
    )

    with pytest.raises(APIError) as error:
        validate_transition(order, OrderStatus.ACCEPTED, UserRole.RESTAURANT)

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "PAYMENT_REQUIRED"


@pytest.mark.parametrize(
    ("current_status", "new_status"),
    [
        (OrderStatus.READY, OrderStatus.PICKED_UP),
        (OrderStatus.PICKED_UP, OrderStatus.DELIVERED),
    ],
)
def test_rider_transitions_require_assigned_rider(
    current_status: OrderStatus,
    new_status: OrderStatus,
) -> None:
    order = build_order(current_status, rider_id=None)

    with pytest.raises(APIError) as error:
        validate_transition(order, new_status, UserRole.RIDER)

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "RIDER_NOT_ASSIGNED"

from fastapi import status

from app.core.exceptions import APIError
from app.modules.auth.enums import UserRole
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order

ALLOWED_TRANSITIONS: dict[
    tuple[OrderStatus, OrderStatus],
    frozenset[UserRole],
] = {
    (OrderStatus.PLACED, OrderStatus.ACCEPTED): frozenset(
        {
            UserRole.RESTAURANT,
        }
    ),
    (OrderStatus.ACCEPTED, OrderStatus.READY): frozenset(
        {
            UserRole.RESTAURANT,
        }
    ),
    (OrderStatus.READY, OrderStatus.PICKED_UP): frozenset(
        {
            UserRole.RIDER,
        }
    ),
    (OrderStatus.PICKED_UP, OrderStatus.DELIVERED): frozenset(
        {
            UserRole.RIDER,
        }
    ),
    (OrderStatus.PLACED, OrderStatus.CANCELLED): frozenset(
        {
            UserRole.CUSTOMER,
            UserRole.ADMIN,
        }
    ),
    (OrderStatus.ACCEPTED, OrderStatus.CANCELLED): frozenset(
        {
            UserRole.RESTAURANT,
            UserRole.ADMIN,
        }
    ),
    (OrderStatus.READY, OrderStatus.CANCELLED): frozenset(
        {
            UserRole.RESTAURANT,
            UserRole.ADMIN,
        }
    ),
}


def validate_transition(
    order: Order,
    new_status: OrderStatus,
    role: UserRole,
) -> None:
    allowed_roles = ALLOWED_TRANSITIONS.get((order.status, new_status))

    if allowed_roles is None:
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="INVALID_STATUS_TRANSITION",
            message=(f"Cannot transition from {order.status} to {new_status}"),
        )

    if role not in allowed_roles:
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="Role cannot perform this transition",
        )

    if (
        new_status == OrderStatus.ACCEPTED
        and order.payment_status != PaymentStatus.SUCCEEDED
    ):
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="PAYMENT_REQUIRED",
            message="Payment must succeed before order acceptance",
        )

    if (
        new_status
        in (
            OrderStatus.PICKED_UP,
            OrderStatus.DELIVERED,
        )
        and order.rider_id is None
    ):
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="RIDER_NOT_ASSIGNED",
            message="Order must have an assigned rider",
        )

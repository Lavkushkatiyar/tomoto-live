from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.orders.schemas import (
    OrderCreateRequest,
    OrderDetailResponse,
    OrderStatusUpdateRequest,
)
from app.modules.orders.service import (
    create_order,
    generate_request_hash,
    get_order,
    update_order_status,
)
from app.modules.restaurants.models import Restaurant
from app.modules.riders.models import Rider


def create_order_request(restaurant_id: UUID) -> OrderCreateRequest:
    return OrderCreateRequest(
        restaurant_id=restaurant_id,
        total=Decimal("24.50"),
        delivery_latitude=12.9352,
        delivery_longitude=77.6245,
    )


def create_order_result(order: Order | None) -> MagicMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = order
    return result


def build_order(
    customer_id: UUID,
    request: OrderCreateRequest,
    rider_id: UUID | None = None,
) -> Order:
    now = datetime.now(UTC)
    return Order(
        id=uuid4(),
        customer_id=customer_id,
        restaurant_id=request.restaurant_id,
        rider_id=rider_id,
        total=request.total,
        delivery_latitude=request.delivery_latitude,
        delivery_longitude=request.delivery_longitude,
        status=OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
        idempotency_key="test-key",
        request_hash=generate_request_hash(request),
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
async def test_create_order_persists_order_and_returns_response() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer_id = uuid4()
    request = create_order_request(uuid4())
    order = build_order(customer_id, request)

    db.get.return_value = Restaurant(id=request.restaurant_id)
    db.execute.side_effect = [
        create_order_result(None),
        create_order_result(order),
    ]

    response = await create_order(db, customer_id, request, "test-key")

    assert response.id == order.id
    assert response.status is OrderStatus.PLACED
    assert response.payment_status is PaymentStatus.PENDING
    assert response.total == Decimal("24.50")

    db.commit.assert_awaited_once()
    db.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_order_rejects_unknown_restaurant() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = create_order_result(None)
    db.get.return_value = None

    with pytest.raises(APIError) as error:
        await create_order(db, uuid4(), create_order_request(uuid4()), "test-key")

    assert error.value.status_code == status.HTTP_404_NOT_FOUND
    assert error.value.code == "RESTAURANT_NOT_FOUND"

    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_order_rolls_back_on_database_error() -> None:
    db = AsyncMock(spec=AsyncSession)
    request = create_order_request(uuid4())

    db.get.return_value = Restaurant(id=request.restaurant_id)
    db.execute.side_effect = [
        create_order_result(None),
        RuntimeError("insert failed"),
    ]

    with pytest.raises(RuntimeError, match="insert failed"):
        await create_order(db, uuid4(), request, "test-key")

    db.rollback.assert_awaited_once()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_same_key_and_payload_returns_existing_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer_id = uuid4()
    request = create_order_request(uuid4())
    order = build_order(customer_id, request)

    db.execute.return_value = create_order_result(order)

    response = await create_order(db, customer_id, request, "test-key")

    assert response.id == order.id

    db.execute.assert_awaited_once()
    db.get.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_same_key_with_different_payload_returns_conflict() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer_id = uuid4()
    request = create_order_request(uuid4())
    order = build_order(customer_id, request)

    db.execute.return_value = create_order_result(order)

    modified_request = request.model_copy(update={"total": Decimal("99.00")})

    with pytest.raises(APIError) as error:
        await create_order(db, customer_id, modified_request, "test-key")

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "IDEMPOTENCY_KEY_CONFLICT"

    db.get.assert_not_awaited()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_insert_conflict_returns_existing_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer_id = uuid4()
    request = create_order_request(uuid4())
    order = build_order(customer_id, request)

    db.get.return_value = Restaurant(id=request.restaurant_id)
    db.execute.side_effect = [
        create_order_result(None),
        create_order_result(None),
        create_order_result(order),
    ]

    response = await create_order(db, customer_id, request, "test-key")

    assert response.id == order.id
    assert db.execute.await_count == 3

    db.commit.assert_awaited_once()
    db.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_insert_conflict_with_different_payload_returns_409() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer_id = uuid4()
    request = create_order_request(uuid4())
    order = build_order(customer_id, request)

    modified_request = request.model_copy(update={"total": Decimal("99.00")})

    db.get.return_value = Restaurant(id=request.restaurant_id)
    db.execute.side_effect = [
        create_order_result(None),
        create_order_result(None),
        create_order_result(order),
    ]

    with pytest.raises(APIError) as error:
        await create_order(db, customer_id, modified_request, "test-key")

    assert error.value.status_code == status.HTTP_409_CONFLICT

    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


def test_equivalent_monetary_values_generate_same_hash() -> None:
    request = create_order_request(uuid4())

    equivalent_request = request.model_copy(update={"total": Decimal("24.5")})

    assert generate_request_hash(request) == generate_request_hash(equivalent_request)


def make_user(role: UserRole) -> User:
    return User(
        id=uuid4(),
        email=f"{role.value}-{uuid4()}@example.com",
        password_hash="unused",
        role=role,
        is_active=True,
    )


@pytest.mark.asyncio
async def test_customer_can_read_their_own_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer = make_user(UserRole.CUSTOMER)
    order = build_order(customer.id, create_order_request(uuid4()))
    db.get.return_value = order

    response = await get_order(db, order.id, customer)

    assert isinstance(response, OrderDetailResponse)
    assert response.id == order.id
    assert response.customer_id == customer.id
    db.get.assert_awaited_once_with(Order, order.id)


@pytest.mark.asyncio
async def test_customer_cannot_read_another_customers_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    order = build_order(uuid4(), create_order_request(uuid4()))
    customer = make_user(UserRole.CUSTOMER)
    db.get.return_value = order

    with pytest.raises(APIError) as error:
        await get_order(db, order.id, customer)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN
    assert error.value.code == "FORBIDDEN"
    db.get.assert_awaited_once_with(Order, order.id)


@pytest.mark.asyncio
async def test_restaurant_owner_can_read_orders_for_their_restaurant() -> None:
    db = AsyncMock(spec=AsyncSession)
    restaurant_owner = make_user(UserRole.RESTAURANT)
    order = build_order(uuid4(), create_order_request(uuid4()))
    restaurant = Restaurant(id=order.restaurant_id, user_id=restaurant_owner.id)
    db.get.side_effect = [order, restaurant]

    response = await get_order(db, order.id, restaurant_owner)

    assert response.id == order.id
    db.get.assert_any_await(Order, order.id)
    db.get.assert_any_await(Restaurant, order.restaurant_id)
    assert db.get.await_count == 2


@pytest.mark.asyncio
async def test_other_restaurant_owner_cannot_read_the_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    order = build_order(uuid4(), create_order_request(uuid4()))
    restaurant_owner = make_user(UserRole.RESTAURANT)
    restaurant = Restaurant(id=order.restaurant_id, user_id=uuid4())
    db.get.side_effect = [order, restaurant]

    with pytest.raises(APIError) as error:
        await get_order(db, order.id, restaurant_owner)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN
    assert error.value.code == "FORBIDDEN"
    assert db.get.await_count == 2


@pytest.mark.asyncio
async def test_restaurant_owner_cannot_read_order_when_profile_is_missing() -> None:
    db = AsyncMock(spec=AsyncSession)
    order = build_order(uuid4(), create_order_request(uuid4()))
    restaurant_owner = make_user(UserRole.RESTAURANT)
    db.get.side_effect = [order, None]

    with pytest.raises(APIError) as error:
        await get_order(db, order.id, restaurant_owner)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_assigned_rider_can_read_their_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    rider_user = make_user(UserRole.RIDER)
    rider_id = uuid4()
    order = build_order(uuid4(), create_order_request(uuid4()), rider_id)
    rider = Rider(id=rider_id, user_id=rider_user.id, capacity=2)
    db.get.side_effect = [order, rider]

    response = await get_order(db, order.id, rider_user)

    assert response.id == order.id
    db.get.assert_any_await(Order, order.id)
    db.get.assert_any_await(Rider, rider_id)
    assert db.get.await_count == 2


@pytest.mark.asyncio
async def test_different_rider_cannot_read_assigned_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    rider_user = make_user(UserRole.RIDER)
    rider_id = uuid4()
    order = build_order(uuid4(), create_order_request(uuid4()), rider_id)
    rider = Rider(id=rider_id, user_id=uuid4(), capacity=2)
    db.get.side_effect = [order, rider]

    with pytest.raises(APIError) as error:
        await get_order(db, order.id, rider_user)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN
    assert error.value.code == "FORBIDDEN"
    db.get.assert_any_await(Rider, rider_id)


@pytest.mark.asyncio
async def test_unassigned_rider_cannot_read_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    rider_user = make_user(UserRole.RIDER)
    order = build_order(uuid4(), create_order_request(uuid4()))
    db.get.return_value = order

    with pytest.raises(APIError) as error:
        await get_order(db, order.id, rider_user)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN
    db.get.assert_awaited_once_with(Order, order.id)


@pytest.mark.asyncio
async def test_rider_cannot_read_order_when_rider_profile_is_missing() -> None:
    db = AsyncMock(spec=AsyncSession)
    rider_user = make_user(UserRole.RIDER)
    rider_id = uuid4()
    order = build_order(uuid4(), create_order_request(uuid4()), rider_id)
    db.get.side_effect = [order, None]

    with pytest.raises(APIError) as error:
        await get_order(db, order.id, rider_user)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_admin_can_read_any_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    admin = make_user(UserRole.ADMIN)
    order = build_order(uuid4(), create_order_request(uuid4()))
    db.get.return_value = order

    response = await get_order(db, order.id, admin)

    assert response.id == order.id
    db.get.assert_awaited_once_with(Order, order.id)


@pytest.mark.asyncio
async def test_read_order_returns_not_found_for_unknown_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    user = make_user(UserRole.CUSTOMER)
    db.get.return_value = None
    order_id = uuid4()

    with pytest.raises(APIError) as error:
        await get_order(db, order_id, user)

    assert error.value.status_code == status.HTTP_404_NOT_FOUND
    assert error.value.code == "ORDER_NOT_FOUND"


@pytest.mark.asyncio
async def test_update_order_status_updates_order_and_commits() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer = make_user(UserRole.CUSTOMER)
    request = create_order_request(uuid4())
    order = build_order(customer.id, request)
    db.execute.return_value = create_order_result(order)
    db.scalar.return_value = None

    response = await update_order_status(
        db,
        order.id,
        customer,
        OrderStatusUpdateRequest(status=OrderStatus.CANCELLED),
    )

    assert order.status is OrderStatus.CANCELLED
    assert isinstance(response, OrderDetailResponse)
    assert response.id == order.id
    assert response.status is OrderStatus.CANCELLED
    db.execute.assert_awaited_once()
    db.flush.assert_awaited_once()
    db.refresh.assert_awaited_once_with(order)
    db.commit.assert_awaited_once()
    db.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_order_status_rejects_unknown_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = create_order_result(None)
    customer = make_user(UserRole.CUSTOMER)

    with pytest.raises(APIError) as error:
        await update_order_status(
            db,
            uuid4(),
            customer,
            OrderStatusUpdateRequest(status=OrderStatus.CANCELLED),
        )

    assert error.value.status_code == status.HTTP_404_NOT_FOUND
    assert error.value.code == "ORDER_NOT_FOUND"
    db.flush.assert_not_awaited()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_order_status_rejects_user_without_order_access() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer = make_user(UserRole.CUSTOMER)
    order = build_order(uuid4(), create_order_request(uuid4()))
    db.execute.return_value = create_order_result(order)

    with pytest.raises(APIError) as error:
        await update_order_status(
            db,
            order.id,
            customer,
            OrderStatusUpdateRequest(status=OrderStatus.CANCELLED),
        )

    assert error.value.status_code == status.HTTP_403_FORBIDDEN
    assert error.value.code == "FORBIDDEN"
    assert order.status is OrderStatus.PLACED
    db.flush.assert_not_awaited()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_order_status_rejects_invalid_transition() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer = make_user(UserRole.CUSTOMER)
    order = build_order(customer.id, create_order_request(uuid4()))
    order.status = OrderStatus.CANCELLED
    db.execute.return_value = create_order_result(order)

    with pytest.raises(APIError) as error:
        await update_order_status(
            db,
            order.id,
            customer,
            OrderStatusUpdateRequest(status=OrderStatus.PLACED),
        )

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "INVALID_STATUS_TRANSITION"
    assert order.status is OrderStatus.CANCELLED
    db.flush.assert_not_awaited()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_order_status_rolls_back_and_reraises_database_errors() -> None:
    db = AsyncMock(spec=AsyncSession)
    customer = make_user(UserRole.CUSTOMER)
    order = build_order(customer.id, create_order_request(uuid4()))
    db.execute.return_value = create_order_result(order)
    db.scalar.return_value = None
    flush_error = RuntimeError("flush failed")
    db.flush.side_effect = flush_error

    with pytest.raises(RuntimeError, match="flush failed") as error:
        await update_order_status(
            db,
            order.id,
            customer,
            OrderStatusUpdateRequest(status=OrderStatus.CANCELLED),
        )

    assert error.value is flush_error
    assert order.status is OrderStatus.CANCELLED
    db.rollback.assert_awaited_once()
    db.refresh.assert_not_awaited()
    db.commit.assert_not_awaited()

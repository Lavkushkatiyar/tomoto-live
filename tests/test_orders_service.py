from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.orders.schemas import OrderCreateRequest
from app.modules.orders.service import create_order, generate_request_hash
from app.modules.restaurants.models import Restaurant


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
) -> Order:
    return Order(
        id=uuid4(),
        customer_id=customer_id,
        restaurant_id=request.restaurant_id,
        total=request.total,
        delivery_latitude=request.delivery_latitude,
        delivery_longitude=request.delivery_longitude,
        status=OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
        idempotency_key="test-key",
        request_hash=generate_request_hash(request),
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

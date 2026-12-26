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
from app.modules.orders.service import create_order
from app.modules.restaurants.models import Restaurant


def create_order_request(restaurant_id: UUID) -> OrderCreateRequest:
    return OrderCreateRequest(
        restaurant_id=restaurant_id,
        total=Decimal("24.50"),
        delivery_latitude=12.9352,
        delivery_longitude=77.6245,
    )


@pytest.mark.asyncio
async def test_create_order_persists_order_and_returns_response() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.add = MagicMock()
    restaurant = Restaurant(id=uuid4())
    db.get.return_value = restaurant

    async def populate_database_defaults() -> None:
        order = db.add.call_args.args[0]
        order.id = uuid4()
        order.status = OrderStatus.PLACED
        order.payment_status = PaymentStatus.PENDING

    db.flush.side_effect = populate_database_defaults

    customer_id = uuid4()
    response = await create_order(
        db,
        customer_id,
        create_order_request(restaurant.id),
    )

    persisted_order = db.add.call_args.args[0]
    assert isinstance(persisted_order, Order)
    assert persisted_order.customer_id == customer_id
    assert persisted_order.restaurant_id == restaurant.id
    assert persisted_order.total == Decimal("24.50")
    assert persisted_order.delivery_latitude == pytest.approx(12.9352)
    assert persisted_order.delivery_longitude == pytest.approx(77.6245)
    assert response.id == persisted_order.id
    assert response.status is OrderStatus.PLACED
    assert response.payment_status is PaymentStatus.PENDING
    assert response.total == Decimal("24.50")
    db.get.assert_awaited_once_with(Restaurant, restaurant.id)
    db.flush.assert_awaited_once()
    db.refresh.assert_awaited_once_with(persisted_order)
    db.commit.assert_awaited_once()
    db.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_order_rejects_unknown_restaurant() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.add = MagicMock()
    db.get.return_value = None

    with pytest.raises(APIError) as error:
        await create_order(
            db,
            uuid4(),
            create_order_request(uuid4()),
        )

    assert error.value.status_code == status.HTTP_404_NOT_FOUND
    assert error.value.code == "RESTAURANT_NOT_FOUND"
    assert error.value.message == "Restaurant not found"
    db.add.assert_not_called()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_order_rolls_back_and_reraises_database_errors() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.add = MagicMock()
    db.get.return_value = Restaurant(id=uuid4())
    flush_error = RuntimeError("flush failed")
    db.flush.side_effect = flush_error

    with pytest.raises(RuntimeError, match="flush failed") as error:
        await create_order(
            db,
            uuid4(),
            create_order_request(db.get.return_value.id),
        )

    assert error.value is flush_error
    db.rollback.assert_awaited_once()
    db.refresh.assert_not_awaited()
    db.commit.assert_not_awaited()

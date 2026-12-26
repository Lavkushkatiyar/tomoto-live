from uuid import UUID

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.orders.models import Order
from app.modules.orders.schemas import (
    OrderCreateRequest,
    OrderResponse,
)
from app.modules.restaurants.models import Restaurant


async def create_order(
    db: AsyncSession,
    customer_id: UUID,
    request: OrderCreateRequest,
) -> OrderResponse:
    try:
        restaurant = await db.get(
            Restaurant,
            request.restaurant_id,
        )

        if restaurant is None:
            raise APIError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="RESTAURANT_NOT_FOUND",
                message="Restaurant not found",
            )

        order = Order(
            customer_id=customer_id,
            restaurant_id=restaurant.id,
            total=request.total,
            delivery_latitude=request.delivery_latitude,
            delivery_longitude=request.delivery_longitude,
        )

        db.add(order)

        await db.flush()
        await db.refresh(order)

        response = OrderResponse.model_validate(order)

        await db.commit()

        return response

    except Exception:
        await db.rollback()
        raise

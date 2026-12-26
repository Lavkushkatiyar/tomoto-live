from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from app.modules.orders.enums import OrderStatus, PaymentStatus


class OrderCreateRequest(BaseModel):
    restaurant_id: UUID

    total: Decimal = Field(
        gt=0,
        max_digits=12,
        decimal_places=2,
    )

    delivery_latitude: float = Field(ge=-90, le=90)
    delivery_longitude: float = Field(ge=-180, le=180)


class OrderResponse(BaseModel):
    id: UUID
    status: OrderStatus
    total: Decimal
    payment_status: PaymentStatus

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("total", when_used="json")
    def serialize_total(self, value: Decimal) -> float:
        return float(value)


class OrderDetailResponse(OrderResponse):
    customer_id: UUID
    restaurant_id: UUID
    rider_id: UUID | None
    delivery_latitude: float
    delivery_longitude: float
    created_at: datetime
    updated_at: datetime


class OrderStatusUpdateRequest(BaseModel):
    status: OrderStatus

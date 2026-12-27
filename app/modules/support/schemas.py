from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.support.enums import DelayReason


class SupportAskRequest(BaseModel):
    order_id: UUID
    question: str = Field(min_length=1, max_length=2000)

    model_config = ConfigDict(str_strip_whitespace=True)


class SupportAnswerResponse(BaseModel):
    answer: str
    order_id: UUID
    status: OrderStatus
    delay_reason: DelayReason | None
    eta_seconds: int | None


class OrderStatusToolResult(BaseModel):
    order_id: UUID
    status: OrderStatus
    created_at: datetime
    updated_at: datetime


class OrderTrackingToolResult(BaseModel):
    order_id: UUID
    rider_assigned: bool
    rider_online: bool | None
    location_updated_at: datetime | None
    eta_seconds: int | None


class DispatchOfferToolItem(BaseModel):
    status: str
    dispatch_cycle: int
    created_at: datetime
    expires_at: datetime
    resolved_at: datetime | None


class DispatchHistoryToolResult(BaseModel):
    order_id: UUID
    dispatch_cycle: int
    retry_at: datetime | None
    offers: list[DispatchOfferToolItem]


class PaymentStatusToolResult(BaseModel):
    order_id: UUID
    payment_status: PaymentStatus


class DelayReasonToolResult(BaseModel):
    order_id: UUID
    delay_reason: DelayReason | None


class AdminOrderItem(BaseModel):
    id: UUID
    status: OrderStatus
    delay_reason: DelayReason
    waiting_seconds: int = Field(
        ge=0,
        description=(
            "Approximate time in the current operational state, derived from "
            "orders.updated_at; an exact state-entry timestamp is not stored."
        ),
    )


class AdminOrdersResponse(BaseModel):
    orders: list[AdminOrderItem]

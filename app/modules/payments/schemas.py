from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.payments.enums import PaymentEventType


class PaymentEventData(BaseModel):
    order_id: UUID
    amount: Decimal = Field(
        gt=0,
        max_digits=12,
        decimal_places=2,
    )


class PaymentWebhookRequest(BaseModel):
    id: str = Field(min_length=1, max_length=255)
    type: PaymentEventType
    data: PaymentEventData

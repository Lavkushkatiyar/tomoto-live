from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.modules.orders.enums import OrderStatus


class TrackingSnapshot(BaseModel):
    order_id: UUID
    status: OrderStatus
    rider_id: UUID | None = None
    lat: float | None = None
    lng: float | None = None
    location_updated_at: datetime | None = None
    eta_seconds: int | None = None

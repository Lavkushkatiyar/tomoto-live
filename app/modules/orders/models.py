from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Double,
    Enum,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.modules.orders.enums import OrderStatus, PaymentStatus


class Order(Base):
    __tablename__ = "orders"

    __table_args__ = (
        CheckConstraint(
            "total > 0",
            name="ck_orders_positive_total",
        ),
        CheckConstraint(
            "delivery_latitude BETWEEN -90 AND 90",
            name="ck_orders_valid_latitude",
        ),
        CheckConstraint(
            "delivery_longitude BETWEEN -180 AND 180",
            name="ck_orders_valid_longitude",
        ),
        UniqueConstraint(
            "idempotency_key",
            "request_hash",
            name="uq_orders_idempotency_request_hash",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )

    customer_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        index=True,
        nullable=False,
    )

    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("restaurants.id"),
        index=True,
        nullable=False,
    )

    rider_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("riders.id"),
        index=True,
        nullable=True,
    )

    status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus, name="order_status"),
        server_default=OrderStatus.PLACED.value,
        nullable=False,
    )

    payment_status: Mapped[PaymentStatus] = mapped_column(
        Enum(PaymentStatus, name="payment_status"),
        server_default=PaymentStatus.PENDING.value,
        nullable=False,
    )

    total: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
    )

    delivery_latitude: Mapped[float] = mapped_column(
        Double,
        nullable=False,
    )

    delivery_longitude: Mapped[float] = mapped_column(
        Double,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    request_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

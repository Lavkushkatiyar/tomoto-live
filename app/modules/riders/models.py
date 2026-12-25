from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Uuid,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class Rider(Base):
    __tablename__ = "riders"

    __table_args__ = (
        CheckConstraint(
            "capacity > 0",
            name="ck_riders_positive_capacity",
        ),
        CheckConstraint(
            "active_orders >= 0",
            name="ck_riders_non_negative_active_orders",
        ),
        CheckConstraint(
            "reserved_slots >= 0",
            name="ck_riders_non_negative_reserved_slots",
        ),
        CheckConstraint(
            "active_orders + reserved_slots <= capacity",
            name="ck_riders_capacity_limit",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        unique=True,
        nullable=False,
    )

    capacity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    active_orders: Mapped[int] = mapped_column(
        Integer,
        server_default=text("0"),
        nullable=False,
    )

    reserved_slots: Mapped[int] = mapped_column(
        Integer,
        server_default=text("0"),
        nullable=False,
    )

    is_available: Mapped[bool] = mapped_column(
        Boolean,
        server_default=true(),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    @property
    def available_capacity(self) -> int:
        return self.capacity - self.active_orders - self.reserved_slots

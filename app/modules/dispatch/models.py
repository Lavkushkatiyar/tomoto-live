from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.modules.dispatch.enums import OfferStatus


class DispatchOffer(Base):
    __tablename__ = "dispatch_offers"

    __table_args__ = (
        Index(
            "uq_dispatch_offers_pending_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_dispatch_offers_rider_status",
            "rider_id",
            "status",
        ),
        Index(
            "ix_dispatch_offers_expired_cycle",
            "order_id",
            "dispatch_cycle",
            "rider_id",
            postgresql_where=text("status = 'EXPIRED'"),
        ),
        CheckConstraint(
            "dispatch_cycle > 0", name="ck_dispatch_offers_positive_dispatch_cycle"
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_dispatch_offers_valid_expiration",
        ),
        Index(
            "uq_dispatch_offers_accepted_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'ACCEPTED'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid4,
    )

    order_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        index=True,
        nullable=False,
    )

    rider_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("riders.id"),
        nullable=False,
    )

    status: Mapped[OfferStatus] = mapped_column(
        Enum(OfferStatus, name="offer_status"),
        server_default=OfferStatus.PENDING.value,
        nullable=False,
    )

    dispatch_cycle: Mapped[int] = mapped_column(
        server_default=text("1"), nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

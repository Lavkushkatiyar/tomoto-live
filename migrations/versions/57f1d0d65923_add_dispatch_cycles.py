"""Persist order dispatch cycles and cooldowns.

Revision ID: 57f1d0d65923
Revises: 3d8c109ff030
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "57f1d0d65923"
down_revision: str | Sequence[str] | None = "3d8c109ff030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("orders", "dispatch_offers"):
        op.add_column(
            table,
            sa.Column(
                "dispatch_cycle", sa.Integer(), server_default="1", nullable=False
            ),
        )
        op.create_check_constraint(
            f"ck_{table}_positive_dispatch_cycle", table, "dispatch_cycle > 0"
        )
    op.add_column(
        "orders",
        sa.Column("dispatch_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_dispatch_offers_expired_cycle",
        "dispatch_offers",
        ["order_id", "dispatch_cycle", "rider_id"],
        postgresql_where=sa.text("status = 'EXPIRED'"),
    )


def downgrade() -> None:
    op.drop_index("ix_dispatch_offers_expired_cycle", table_name="dispatch_offers")
    op.drop_column("orders", "dispatch_retry_at")
    for table in ("dispatch_offers", "orders"):
        op.drop_constraint(f"ck_{table}_positive_dispatch_cycle", table, type_="check")
        op.drop_column(table, "dispatch_cycle")

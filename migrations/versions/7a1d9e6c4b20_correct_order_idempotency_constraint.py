"""correct order idempotency constraint

Revision ID: 7a1d9e6c4b20
Revises: 99d3f3c9d93b
Create Date: 2026-12-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7a1d9e6c4b20"
down_revision: str | Sequence[str] | None = "99d3f3c9d93b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_CONSTRAINT = "uq_orders_idempotency_request_hash"
NEW_CONSTRAINT = "uq_orders_customer_idempotency_key"


def upgrade() -> None:
    """Replace the global key/hash uniqueness rule with customer/key uniqueness."""
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM orders
                    GROUP BY customer_id, idempotency_key
                    HAVING count(*) > 1
                ) THEN
                    RAISE EXCEPTION
                        'Cannot add uq_orders_customer_idempotency_key: '
                        'duplicate (customer_id, idempotency_key) pairs exist';
                END IF;
            END;
            $$
            """
        )
    )
    op.drop_constraint(OLD_CONSTRAINT, "orders", type_="unique")
    op.create_unique_constraint(
        NEW_CONSTRAINT,
        "orders",
        ["customer_id", "idempotency_key"],
    )


def downgrade() -> None:
    """Restore the prior key/hash uniqueness rule without changing row data."""
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM orders
                    GROUP BY idempotency_key, request_hash
                    HAVING count(*) > 1
                ) THEN
                    RAISE EXCEPTION
                        'Cannot restore uq_orders_idempotency_request_hash: '
                        'duplicate (idempotency_key, request_hash) pairs exist';
                END IF;
            END;
            $$
            """
        )
    )
    op.drop_constraint(NEW_CONSTRAINT, "orders", type_="unique")
    op.create_unique_constraint(
        OLD_CONSTRAINT,
        "orders",
        ["idempotency_key", "request_hash"],
    )

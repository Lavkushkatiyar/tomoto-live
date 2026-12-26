"""correct order idempotency constraint

Revision ID: 7a1d9e6c4b20
Revises: 99d3f3c9d93b
Create Date: 2026-12-27

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

# revision identifiers, used by Alembic.
revision: str = "7a1d9e6c4b20"
down_revision: str | Sequence[str] | None = "99d3f3c9d93b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_CONSTRAINT = "uq_orders_idempotency_request_hash"
NEW_CONSTRAINT = "uq_orders_customer_idempotency_key"


def _unique_constraint_names() -> set[str]:
    return {
        constraint["name"]
        for constraint in inspect(op.get_bind()).get_unique_constraints("orders")
        if constraint["name"] is not None
    }


def upgrade() -> None:
    """Replace the global key/hash uniqueness rule with customer/key uniqueness."""
    connection = op.get_bind()
    duplicate = connection.execute(
        sa.text(
            """
            SELECT 1
            FROM orders
            GROUP BY customer_id, idempotency_key
            HAVING count(*) > 1
            LIMIT 1
            """
        )
    ).first()
    if duplicate is not None:
        raise RuntimeError(
            "Cannot add uq_orders_customer_idempotency_key: duplicate "
            "(customer_id, idempotency_key) pairs already exist in orders"
        )

    constraint_names = _unique_constraint_names()
    if OLD_CONSTRAINT in constraint_names:
        op.drop_constraint(OLD_CONSTRAINT, "orders", type_="unique")
    if NEW_CONSTRAINT not in constraint_names:
        op.create_unique_constraint(
            NEW_CONSTRAINT,
            "orders",
            ["customer_id", "idempotency_key"],
        )


def downgrade() -> None:
    """Restore the prior key/hash uniqueness rule without changing row data."""
    connection = op.get_bind()
    duplicate = connection.execute(
        sa.text(
            """
            SELECT 1
            FROM orders
            GROUP BY idempotency_key, request_hash
            HAVING count(*) > 1
            LIMIT 1
            """
        )
    ).first()
    if duplicate is not None:
        raise RuntimeError(
            "Cannot restore uq_orders_idempotency_request_hash: duplicate "
            "(idempotency_key, request_hash) pairs now exist in orders"
        )

    constraint_names = _unique_constraint_names()
    if NEW_CONSTRAINT in constraint_names:
        op.drop_constraint(NEW_CONSTRAINT, "orders", type_="unique")
    if OLD_CONSTRAINT not in constraint_names:
        op.create_unique_constraint(
            OLD_CONSTRAINT,
            "orders",
            ["idempotency_key", "request_hash"],
        )

import asyncio
import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.exceptions import APIError
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.orders.enums import OrderStatus
from app.modules.orders.models import Order
from app.modules.orders.schemas import OrderStatusUpdateRequest
from app.modules.orders.service import update_order_status
from app.modules.payments.enums import PaymentEventType
from app.modules.payments.models import Payment, PaymentEvent
from app.modules.payments.schemas import PaymentEventData, PaymentWebhookRequest
from app.modules.payments.services import process_payment_event
from app.modules.restaurants.models import Restaurant


async def test_concurrent_webhooks_preserve_payment_and_order_invariants() -> None:
    url = os.getenv("TEST_PAYMENT_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_PAYMENT_DATABASE_URL to a migrated disposable database")

    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions.begin() as db:
            customer = User(
                email=f"{uuid4()}@example.test",
                role=UserRole.CUSTOMER,
                password_hash="unused",
            )
            owner = User(
                email=f"{uuid4()}@example.test",
                role=UserRole.RESTAURANT,
                password_hash="unused",
            )
            db.add_all([customer, owner])
            await db.flush()
            restaurant = Restaurant(
                user_id=owner.id, name="Test", latitude=12, longitude=77
            )
            db.add(restaurant)
            await db.flush()
            orders = [
                Order(
                    customer_id=customer.id,
                    restaurant_id=restaurant.id,
                    total=Decimal("24.50"),
                    delivery_latitude=12,
                    delivery_longitude=77,
                    idempotency_key=str(uuid4()),
                    request_hash="a" * 64,
                )
                for _ in range(2)
            ]
            db.add_all(orders)
        first, second = orders
        accept = OrderStatusUpdateRequest(status=OrderStatus.ACCEPTED)

        async with sessions() as db:
            with pytest.raises(APIError) as unpaid:
                await update_order_status(db, first.id, owner, accept)
            assert unpaid.value.code == "PAYMENT_REQUIRED"

        event_id = str(uuid4())

        async def deliver(order: Order, identifier: str) -> None:
            event = PaymentWebhookRequest(
                id=identifier,
                type=PaymentEventType.SUCCEEDED,
                data=PaymentEventData(order_id=order.id, amount=order.total),
            )
            async with sessions() as db:
                await process_payment_event(db, event, event.model_dump_json().encode())

        results = await asyncio.gather(
            deliver(first, event_id),
            deliver(first, event_id),
            deliver(second, event_id),
            return_exceptions=True,
        )
        conflicts = [result for result in results if isinstance(result, APIError)]
        assert conflicts
        assert all(error.code == "PAYMENT_EVENT_CONFLICT" for error in conflicts)
        assert all(result is None or isinstance(result, APIError) for result in results)

        async with sessions() as db:
            payments = list(
                await db.scalars(
                    select(Payment).where(Payment.order_id.in_([first.id, second.id]))
                )
            )
            assert len(payments) == 1
            winner = payments[0].order_id
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(PaymentEvent)
                    .where(PaymentEvent.payment_id == payments[0].id)
                )
                == 1
            )
            result = await update_order_status(db, winner, owner, accept)
            assert result.status == OrderStatus.ACCEPTED

        winning_order = first if winner == first.id else second
        await asyncio.gather(
            deliver(winning_order, str(uuid4())),
            deliver(winning_order, str(uuid4())),
        )
        async with sessions() as db:
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(Payment)
                    .where(Payment.order_id == winner)
                )
                == 1
            )
    finally:
        await engine.dispose()

import hashlib
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.payments.enums import PaymentEventType
from app.modules.payments.models import Payment, PaymentEvent
from app.modules.payments.schemas import PaymentEventData, PaymentWebhookRequest
from app.modules.payments.services import process_payment_event

RAW_BODY = b'{"id":"evt-1","type":"payment.succeeded"}'


def make_event(
    order_id: UUID | None = None,
    amount: Decimal = Decimal("24.50"),
) -> PaymentWebhookRequest:
    return PaymentWebhookRequest(
        id="evt-1",
        type=PaymentEventType.SUCCEEDED,
        data=PaymentEventData(
            order_id=order_id or uuid4(),
            amount=amount,
        ),
    )


def make_order(total: Decimal = Decimal("24.50")) -> Order:
    return Order(
        id=uuid4(),
        customer_id=uuid4(),
        restaurant_id=uuid4(),
        status=OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
        total=total,
        delivery_latitude=12.5,
        delivery_longitude=77.5,
        idempotency_key="test-idempotency-key",
        request_hash="a" * 64,
    )


def make_result(value: Order | Payment | str | None) -> MagicMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


@pytest.mark.asyncio
async def test_process_payment_event_creates_payment_and_marks_order_paid() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.add = MagicMock()
    order = make_order()
    event = make_event(order.id)
    db.get.side_effect = [None, order]
    db.scalar.return_value = None
    db.execute.return_value = make_result(event.id)

    async def assign_payment_id() -> None:
        payment = db.add.call_args.args[0]
        assert isinstance(payment, Payment)
        payment.id = uuid4()

    db.flush.side_effect = assign_payment_id

    await process_payment_event(db, event, RAW_BODY)

    payment = db.add.call_args.args[0]
    assert isinstance(payment, Payment)
    assert payment.order_id == order.id
    assert payment.amount == event.data.amount
    assert payment.status is PaymentStatus.SUCCEEDED
    assert payment.paid_at is not None
    assert order.payment_status is PaymentStatus.SUCCEEDED
    db.get.assert_has_awaits(
        [
            ((PaymentEvent, event.id), {}),
            ((Order, order.id), {"with_for_update": True}),
        ]
    )
    db.flush.assert_awaited_once()
    db.execute.assert_awaited_once()
    db.commit.assert_awaited_once()
    db.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_payment_event_ignores_replay_with_same_payload_hash() -> None:
    db = AsyncMock(spec=AsyncSession)
    event = make_event()
    existing_event = PaymentEvent(
        event_id=event.id,
        payment_id=uuid4(),
        event_type=event.type,
        payload_hash=hashlib.sha256(RAW_BODY).hexdigest(),
    )
    db.get.return_value = existing_event

    await process_payment_event(db, event, RAW_BODY)

    db.get.assert_awaited_once_with(PaymentEvent, event.id)
    db.scalar.assert_not_awaited()
    db.add.assert_not_called()
    db.commit.assert_not_awaited()
    db.rollback.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_payment_event_rejects_reused_event_id_with_new_payload() -> None:
    db = AsyncMock(spec=AsyncSession)
    event = make_event()
    existing_event = PaymentEvent(
        event_id=event.id,
        payment_id=uuid4(),
        event_type=event.type,
        payload_hash="0" * 64,
    )
    db.get.return_value = existing_event

    with pytest.raises(APIError) as error:
        await process_payment_event(db, event, RAW_BODY)

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "PAYMENT_EVENT_CONFLICT"
    db.rollback.assert_awaited_once()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_payment_event_returns_not_found_for_unknown_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    event = make_event()
    db.get.side_effect = [None, None]

    with pytest.raises(APIError) as error:
        await process_payment_event(db, event, RAW_BODY)

    assert error.value.status_code == status.HTTP_404_NOT_FOUND
    assert error.value.code == "ORDER_NOT_FOUND"
    db.scalar.assert_not_awaited()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_payment_event_rejects_amount_not_matching_order() -> None:
    db = AsyncMock(spec=AsyncSession)
    order = make_order(total=Decimal("24.50"))
    event = make_event(order.id, amount=Decimal("25.00"))
    db.get.side_effect = [None, order]

    with pytest.raises(APIError) as error:
        await process_payment_event(db, event, RAW_BODY)

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "PAYMENT_AMOUNT_MISMATCH"
    db.scalar.assert_not_awaited()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_payment_event_rejects_amount_conflicting_with_payment() -> None:
    db = AsyncMock(spec=AsyncSession)
    order = make_order()
    event = make_event(order.id)
    payment = Payment(
        id=uuid4(),
        order_id=order.id,
        amount=Decimal("25.00"),
        status=PaymentStatus.PENDING,
    )
    db.get.side_effect = [None, order]
    db.scalar.return_value = payment

    with pytest.raises(APIError) as error:
        await process_payment_event(db, event, RAW_BODY)

    assert error.value.status_code == status.HTTP_409_CONFLICT
    assert error.value.code == "PAYMENT_AMOUNT_MISMATCH"
    db.add.assert_not_called()
    db.commit.assert_not_awaited()
    db.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_payment_event_rolls_back_and_reraises_database_errors() -> None:
    db = AsyncMock(spec=AsyncSession)
    database_error = RuntimeError("database unavailable")
    db.get.side_effect = database_error
    event = make_event()

    with pytest.raises(RuntimeError, match="database unavailable") as error:
        await process_payment_event(db, event, RAW_BODY)

    assert error.value is database_error
    db.rollback.assert_awaited_once()
    db.commit.assert_not_awaited()

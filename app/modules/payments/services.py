import hashlib
from datetime import UTC, datetime

from fastapi import status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.modules.orders.enums import PaymentStatus
from app.modules.orders.models import Order
from app.modules.payments.models import Payment, PaymentEvent
from app.modules.payments.schemas import PaymentWebhookRequest


def validate_event_hash(
    existing_event: PaymentEvent,
    payload_hash: str,
) -> None:
    if existing_event.payload_hash != payload_hash:
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="PAYMENT_EVENT_CONFLICT",
            message="Payment event ID reused with a different payload",
        )


async def get_existing_event(
    db: AsyncSession,
    event: PaymentWebhookRequest,
    payload_hash: str,
) -> PaymentEvent | None:
    existing_event = await db.get(
        PaymentEvent,
        event.id,
    )

    if existing_event is not None:
        validate_event_hash(existing_event, payload_hash)

    return existing_event


async def get_validated_order(
    db: AsyncSession,
    event: PaymentWebhookRequest,
) -> Order:
    order = await db.get(
        Order,
        event.data.order_id,
        with_for_update=True,
    )

    if order is None:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message="Order not found",
        )

    if order.total != event.data.amount:
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="PAYMENT_AMOUNT_MISMATCH",
            message="Payment amount does not match order total",
        )

    return order


async def get_or_create_payment(
    db: AsyncSession,
    order: Order,
    event: PaymentWebhookRequest,
) -> Payment:
    payment = await db.scalar(
        select(Payment).where(
            Payment.order_id == order.id,
        )
    )

    if payment is None:
        payment = Payment(
            order_id=order.id,
            amount=event.data.amount,
            status=PaymentStatus.SUCCEEDED,
            paid_at=datetime.now(UTC),
        )
        db.add(payment)
        await db.flush()

    if payment.amount != event.data.amount:
        raise APIError(
            status_code=status.HTTP_409_CONFLICT,
            code="PAYMENT_AMOUNT_MISMATCH",
            message="Payment amount conflicts with existing payment",
        )

    return payment


async def record_payment_event(
    db: AsyncSession,
    event: PaymentWebhookRequest,
    payment: Payment,
    payload_hash: str,
) -> bool:
    statement = (
        insert(PaymentEvent)
        .values(
            event_id=event.id,
            payment_id=payment.id,
            event_type=event.type,
            payload_hash=payload_hash,
        )
        .on_conflict_do_nothing(
            index_elements=[PaymentEvent.event_id],
        )
        .returning(PaymentEvent.event_id)
    )

    result = await db.execute(statement)

    if result.scalar_one_or_none() is not None:
        return True

    existing_event = await db.get(PaymentEvent, event.id)

    if existing_event is None:
        raise RuntimeError("Payment event missing after uniqueness conflict")

    validate_event_hash(existing_event, payload_hash)
    return False


async def process_payment_event(
    db: AsyncSession,
    event: PaymentWebhookRequest,
    raw_body: bytes,
) -> None:
    payload_hash = hashlib.sha256(raw_body).hexdigest()

    try:
        existing_event = await get_existing_event(db, event, payload_hash)
        if existing_event is not None:
            return

        order = await get_validated_order(db, event)
        payment = await get_or_create_payment(db, order, event)

        recorded = await record_payment_event(
            db,
            event,
            payment,
            payload_hash,
        )

        if not recorded:
            await db.rollback()
            return

        if payment.status != PaymentStatus.SUCCEEDED:
            payment.status = PaymentStatus.SUCCEEDED
            payment.paid_at = datetime.now(UTC)

        order.payment_status = PaymentStatus.SUCCEEDED

        await db.commit()

    except Exception:
        await db.rollback()
        raise

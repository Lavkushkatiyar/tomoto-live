from dataclasses import dataclass
from datetime import UTC, datetime

from app.modules.dispatch.enums import OfferStatus
from app.modules.dispatch.models import DispatchOffer
from app.modules.orders.enums import OrderStatus, PaymentStatus
from app.modules.orders.models import Order
from app.modules.support.enums import DelayReason
from app.modules.support.schemas import SupportAnswerResponse


@dataclass(frozen=True, slots=True)
class SupportOrderContext:
    order: Order
    offers: tuple[DispatchOffer, ...]
    rider_online: bool | None
    eta_seconds: int | None
    location_updated_at: datetime | None = None
    rider_available: bool | None = None
    payment_status: PaymentStatus | None = None


def classify_delay_reason(
    context: SupportOrderContext,
) -> DelayReason | None:
    order = context.order
    if order.status in {OrderStatus.DELIVERED, OrderStatus.CANCELLED}:
        return None

    if (context.payment_status or order.payment_status) == PaymentStatus.PENDING:
        return DelayReason.PAYMENT_PENDING
    if order.status == OrderStatus.PLACED:
        return DelayReason.RESTAURANT_ACCEPTANCE_PENDING
    if order.status == OrderStatus.ACCEPTED:
        return DelayReason.RESTAURANT_PREPARATION
    if order.status == OrderStatus.READY:
        if order.rider_id is not None:
            if context.rider_online is False:
                return DelayReason.RIDER_OFFLINE
            return DelayReason.PICKUP_PENDING
        now = datetime.now(UTC)
        if any(
            offer.status == OfferStatus.PENDING and offer.expires_at > now
            for offer in context.offers
        ):
            return DelayReason.RIDER_ASSIGNMENT_PENDING
        if context.rider_available is False:
            return DelayReason.RIDER_UNAVAILABLE
        if context.rider_available is True:
            return DelayReason.RIDER_ASSIGNMENT_PENDING
        return DelayReason.UNKNOWN
    if order.status == OrderStatus.PICKED_UP and order.rider_id is not None:
        if context.rider_online is False:
            return DelayReason.RIDER_OFFLINE
        return DelayReason.IN_TRANSIT
    return DelayReason.UNKNOWN


_DELAY_EXPLANATIONS: dict[DelayReason | None, str] = {
    None: "This order is complete.",
    DelayReason.PAYMENT_PENDING: "Payment is still pending.",
    DelayReason.RESTAURANT_ACCEPTANCE_PENDING: (
        "The restaurant has not accepted the order yet."
    ),
    DelayReason.RESTAURANT_PREPARATION: (
        "The restaurant has accepted the order and is preparing it."
    ),
    DelayReason.RIDER_UNAVAILABLE: (
        "No eligible delivery partner is currently available."
    ),
    DelayReason.RIDER_ASSIGNMENT_PENDING: (
        "The order is waiting for a delivery partner to be assigned."
    ),
    DelayReason.PICKUP_PENDING: (
        "A delivery partner has been assigned and has not collected the order yet."
    ),
    DelayReason.RIDER_OFFLINE: (
        "The assigned delivery partner's connection appears to be offline."
    ),
    DelayReason.IN_TRANSIT: "The order has been picked up and is on its way.",
    DelayReason.UNKNOWN: "There is not enough information to determine the reason.",
}

_ORDER_STATUS_LABELS: dict[OrderStatus, str] = {
    OrderStatus.PLACED: "waiting for the restaurant to accept it",
    OrderStatus.ACCEPTED: "being prepared by the restaurant",
    OrderStatus.READY: "ready for pickup",
    OrderStatus.PICKED_UP: "on its way",
    OrderStatus.DELIVERED: "delivered",
    OrderStatus.CANCELLED: "cancelled",
}


def deterministic_answer(context: SupportOrderContext) -> SupportAnswerResponse:
    order = context.order
    delay_reason = classify_delay_reason(context)
    answer = (
        f"Your order is currently {_ORDER_STATUS_LABELS[order.status]}. "
        f"{_DELAY_EXPLANATIONS[delay_reason]}"
    )
    payment_status = context.payment_status or order.payment_status
    if payment_status == PaymentStatus.PENDING:
        answer += " Payment is pending."
    elif payment_status == PaymentStatus.SUCCEEDED:
        answer += " Payment has succeeded."
    if context.eta_seconds is not None:
        answer += (
            f" The current estimated delivery time is {context.eta_seconds} seconds."
        )

    return SupportAnswerResponse(
        answer=answer,
        order_id=order.id,
        status=order.status,
        delay_reason=delay_reason,
        eta_seconds=context.eta_seconds,
    )

from typing import Annotated

from fastapi import Depends, Header, Request, status
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.exceptions import APIError
from app.modules.payments.schemas import PaymentWebhookRequest
from app.modules.payments.security import verify_webhook_signature

AppSettings = Annotated[Settings, Depends(get_settings)]

WebhookSignature = Annotated[
    str | None,
    Header(alias="X-Signature"),
]


async def get_verified_payment_event(
    request: Request,
    settings: AppSettings,
    signature: WebhookSignature = None,
) -> PaymentWebhookRequest:
    if settings.payment_webhook_secret is None:
        raise APIError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="WEBHOOK_NOT_CONFIGURED",
            message="Payment webhook is not configured",
        )

    raw_body = await request.body()

    verify_webhook_signature(
        raw_body=raw_body,
        signature=signature,
        secret=settings.payment_webhook_secret.get_secret_value(),
    )

    try:
        return PaymentWebhookRequest.model_validate_json(raw_body)

    except ValidationError as exc:
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="INVALID_PAYMENT_EVENT",
            message="Invalid payment event payload",
        ) from exc


VerifiedPaymentEvent = Annotated[
    PaymentWebhookRequest,
    Depends(get_verified_payment_event),
]

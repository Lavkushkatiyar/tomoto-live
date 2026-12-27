from fastapi import APIRouter, Request, status

from app.modules.auth.dependencies import DatabaseSession
from app.modules.payments.dependencies import VerifiedPaymentEvent
from app.modules.payments.enums import PaymentEventType
from app.modules.payments.schemas import PaymentEventData
from app.modules.payments.services import process_payment_event

router = APIRouter(
    prefix="/api/payments",
    tags=["Payments"],
)


@router.post(
    "/webhook",
    status_code=status.HTTP_200_OK,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["id", "type", "data"],
                        "properties": {
                            "id": {"type": "string", "minLength": 1, "maxLength": 255},
                            "type": {"type": "string", "enum": list(PaymentEventType)},
                            "data": PaymentEventData.model_json_schema(),
                        },
                    },
                },
            },
        },
    },
)
async def payment_webhook(
    request: Request,
    event: VerifiedPaymentEvent,
    db: DatabaseSession,
) -> dict[str, str]:
    await process_payment_event(
        db=db,
        event=event,
        raw_body=await request.body(),
    )

    return {"status": "ok"}

import hmac
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.main import app

SECRET = "payment-test-secret"
PATH = "/api/payments/webhook"


def test_payment_webhook_openapi_describes_the_json_request_body() -> None:
    body = app.openapi()["paths"][PATH]["post"]["requestBody"]
    assert body["required"]
    schema = body["content"]["application/json"]["schema"]
    assert schema["required"] == ["id", "type", "data"]
    assert schema["properties"]["data"]["required"] == ["order_id", "amount"]


@pytest.mark.parametrize(
    ("case", "expected_status"),
    [("valid", 200), ("tampered", 400), ("invalid_json", 422)],
)
async def test_webhook_verifies_original_bytes_before_processing(
    monkeypatch: pytest.MonkeyPatch, case: str, expected_status: int
) -> None:
    body = (
        b"invalid"
        if case == "invalid_json"
        else (
            f'{{ "data": {{"amount": "24.50", "order_id": "{uuid4()}"}},'
            ' "type": "payment.succeeded", "id": "evt-api" }\n'
        ).encode()
    )
    timestamp = str(int(time.time()))
    signature = hmac.digest(SECRET.encode(), timestamp.encode() + b"." + body, "sha256")
    sent_body = body.rstrip() if case == "tampered" else body
    process = AsyncMock()
    db = AsyncMock()
    monkeypatch.setattr("app.modules.payments.router.process_payment_event", process)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(
        app.dependency_overrides,
        get_settings,
        lambda: Settings(payment_webhook_secret=SecretStr(SECRET)),
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            PATH,
            content=sent_body,
            headers={
                "Content-Type": "application/json",
                "X-Signature": f"t={timestamp},v1={signature.hex()}",
            },
        )

    assert response.status_code == expected_status
    if case == "valid":
        process.assert_awaited_once()
        assert process.await_args is not None
        assert process.await_args.kwargs["raw_body"] == body
        assert process.await_args.kwargs["event"].id == "evt-api"
    else:
        process.assert_not_awaited()

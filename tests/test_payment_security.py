import hashlib
import hmac

import pytest
from fastapi import status

from app.core.exceptions import APIError
from app.modules.payments.security import (
    SIGNATURE_TOLERANCE_SECONDS,
    verify_webhook_signature,
)

FIXED_TIMESTAMP = 1_700_000_000
WEBHOOK_SECRET = "test-webhook-secret"
RAW_BODY = b'{"event":"payment.succeeded"}'


def create_signature(
    raw_body: bytes = RAW_BODY,
    secret: str = WEBHOOK_SECRET,
    timestamp: int = FIXED_TIMESTAMP,
) -> str:
    signed_payload = str(timestamp).encode("utf-8") + b"." + raw_body
    digest = hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return f"t={timestamp},v1={digest}"


def freeze_time(monkeypatch: pytest.MonkeyPatch, timestamp: int) -> None:
    monkeypatch.setattr(
        "app.modules.payments.security.time.time",
        lambda: timestamp,
    )


def test_verify_webhook_signature_accepts_valid_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze_time(monkeypatch, FIXED_TIMESTAMP)

    assert (
        verify_webhook_signature(
            RAW_BODY,
            create_signature(),
            WEBHOOK_SECRET,
        )
        is None
    )


def test_verify_webhook_signature_accepts_uppercase_hex_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze_time(monkeypatch, FIXED_TIMESTAMP)
    signature = create_signature()
    timestamp, digest = signature.split(",v1=")

    verify_webhook_signature(
        RAW_BODY,
        f"{timestamp},v1={digest.upper()}",
        WEBHOOK_SECRET,
    )


@pytest.mark.parametrize(
    "signature",
    [
        None,
        "",
        "malformed",
        f"t={FIXED_TIMESTAMP},v1=not-a-digest",
        f"t={FIXED_TIMESTAMP},v1={'a' * 63}",
        f"t={FIXED_TIMESTAMP},v1={'a' * 65}",
    ],
)
def test_verify_webhook_signature_rejects_missing_or_malformed_header(
    signature: str | None,
) -> None:
    with pytest.raises(APIError) as error:
        verify_webhook_signature(RAW_BODY, signature, WEBHOOK_SECRET)

    assert error.value.status_code == status.HTTP_400_BAD_REQUEST
    assert error.value.code == "INVALID_SIGNATURE"


@pytest.mark.parametrize(
    "timestamp_offset",
    [
        -SIGNATURE_TOLERANCE_SECONDS - 1,
        SIGNATURE_TOLERANCE_SECONDS + 1,
    ],
)
def test_verify_webhook_signature_rejects_timestamp_outside_tolerance(
    monkeypatch: pytest.MonkeyPatch,
    timestamp_offset: int,
) -> None:
    freeze_time(monkeypatch, FIXED_TIMESTAMP)
    signature = create_signature(timestamp=FIXED_TIMESTAMP + timestamp_offset)

    with pytest.raises(APIError) as error:
        verify_webhook_signature(RAW_BODY, signature, WEBHOOK_SECRET)

    assert error.value.status_code == status.HTTP_400_BAD_REQUEST
    assert error.value.code == "INVALID_TIMESTAMP"


def test_verify_webhook_signature_accepts_timestamp_at_tolerance_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze_time(monkeypatch, FIXED_TIMESTAMP)
    signature = create_signature(
        timestamp=FIXED_TIMESTAMP + SIGNATURE_TOLERANCE_SECONDS
    )

    verify_webhook_signature(RAW_BODY, signature, WEBHOOK_SECRET)


@pytest.mark.parametrize(
    ("raw_body", "secret"),
    [
        (b'{"event":"payment.failed"}', WEBHOOK_SECRET),
        (RAW_BODY, "different-webhook-secret"),
    ],
)
def test_verify_webhook_signature_rejects_wrong_body_or_secret(
    monkeypatch: pytest.MonkeyPatch,
    raw_body: bytes,
    secret: str,
) -> None:
    freeze_time(monkeypatch, FIXED_TIMESTAMP)

    with pytest.raises(APIError) as error:
        verify_webhook_signature(
            raw_body,
            create_signature(),
            secret,
        )

    assert error.value.status_code == status.HTTP_400_BAD_REQUEST
    assert error.value.code == "INVALID_SIGNATURE"

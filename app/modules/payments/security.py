import hashlib
import hmac
import re
import time

from fastapi import status

from app.core.exceptions import APIError

SIGNATURE_TOLERANCE_SECONDS = 300

SIGNATURE_PATTERN = re.compile(r"t=([0-9]{1,12}),v1=([0-9a-fA-F]{64})")


def verify_webhook_signature(
    raw_body: bytes,
    signature: str | None,
    secret: str,
) -> None:
    match = SIGNATURE_PATTERN.fullmatch(signature or "")

    if match is None:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_SIGNATURE",
            message="Missing or malformed webhook signature",
        )

    timestamp, provided_signature = match.groups()

    if abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS:
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_TIMESTAMP",
            message="Webhook timestamp outside allowed tolerance",
        )

    signed_payload = timestamp.encode("utf-8") + b"." + raw_body

    expected_signature = hmac.new(
        key=secret.encode("utf-8"),
        msg=signed_payload,
        digestmod=hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(
        expected_signature,
        provided_signature.lower(),
    ):
        raise APIError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_SIGNATURE",
            message="Webhook signature verification failed",
        )

from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from pwdlib import PasswordHash
from pydantic import ValidationError

from app.core.config import get_settings
from app.modules.auth.enums import UserRole
from app.modules.auth.schemas import TokenPayload

settings = get_settings()

password_hasher = PasswordHash.recommended()


class InvalidTokenError(Exception):
    pass


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return password_hasher.verify(password, password_hash)


def create_access_token(
    user_id: UUID,
    role: UserRole,
) -> str:
    now = datetime.now(UTC)

    payload = TokenPayload(
        sub=user_id,
        role=role,
        iat=int(now.timestamp()),
        exp=int((now + timedelta(minutes=settings.jwt_expiration_minutes)).timestamp()),
    )
    print(payload.model_dump(mode="json"))
    return jwt.encode(
        payload.model_dump(mode="json"),
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def decode_access_token(token: str) -> TokenPayload:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={
                "require": ["sub", "role", "iat", "exp"],
            },
        )

        return TokenPayload.model_validate(payload)

    except (jwt.InvalidTokenError, ValidationError) as exc:
        raise InvalidTokenError("Invalid or expired token") from exc

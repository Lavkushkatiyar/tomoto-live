from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db.session import get_db
from app.modules.auth.dependencies import CurrentUser
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.router import router
from app.modules.auth.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

settings = get_settings()


def test_password_hashing() -> None:
    password = "test-password"

    hashed = hash_password(password)

    assert hashed != password
    assert verify_password(password, hashed)


def test_invalid_password() -> None:
    hashed = hash_password("correct-password")

    assert not verify_password("wrong-password", hashed)


def test_password_hashes_use_unique_salts() -> None:
    password = "test-password"

    assert hash_password(password) != hash_password(password)


def test_access_token_round_trip() -> None:
    user_id = uuid4()

    token = create_access_token(user_id, UserRole.CUSTOMER)
    payload = decode_access_token(token)

    assert payload.sub == user_id
    assert payload.role == UserRole.CUSTOMER
    assert payload.exp > payload.iat


def test_invalid_token() -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token("invalid-token")


def test_expired_token() -> None:
    now = datetime.now(UTC)

    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "role": UserRole.CUSTOMER.value,
            "iat": now - timedelta(minutes=10),
            "exp": now - timedelta(minutes=5),
        },
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )

    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


def test_token_signed_with_wrong_secret() -> None:
    now = datetime.now(UTC)

    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "role": UserRole.RIDER.value,
            "iat": now,
            "exp": now + timedelta(minutes=10),
        },
        "different-secret-key-for-testing-only",
        algorithm=settings.jwt_algorithm,
    )

    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


def test_token_missing_required_claims() -> None:
    token = jwt.encode(
        {"sub": str(uuid4())},
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )

    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


@pytest.fixture
def test_user() -> User:
    return User(
        id=uuid4(),
        email="customer@example.com",
        password_hash=hash_password("test-password"),
        role=UserRole.CUSTOMER,
        is_active=True,
    )


@pytest.fixture
def test_app(test_user: User) -> Iterator[FastAPI]:
    app = FastAPI()
    app.include_router(router)

    db = AsyncMock()
    db.scalar.return_value = test_user
    db.get.return_value = test_user
    app.state.db = db

    app.dependency_overrides[get_db] = lambda: db

    @app.get("/protected")
    async def protected(user: CurrentUser) -> dict[str, str]:
        return {"id": str(user.id)}

    yield app
    app.dependency_overrides.clear()


def test_login_returns_bearer_token(test_app: FastAPI) -> None:
    with TestClient(test_app) as client:
        response = client.post(
            "/api/auth/login",
            json={
                "email": "CUSTOMER@example.com",
                "password": "test-password",
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    payload = decode_access_token(body["access_token"])
    assert payload.sub == test_app.state.db.scalar.return_value.id
    assert payload.role == UserRole.CUSTOMER


def test_login_rejects_invalid_password(test_app: FastAPI) -> None:
    with TestClient(test_app) as client:
        response = client.post(
            "/api/auth/login",
            json={
                "email": "customer@example.com",
                "password": "wrong-password",
            },
        )

    assert response.status_code == 401


def test_login_validates_request(test_app: FastAPI) -> None:
    with TestClient(test_app) as client:
        response = client.post(
            "/api/auth/login",
            json={"email": "not-an-email", "password": ""},
        )

    assert response.status_code == 422


def test_protected_route_accepts_valid_token(
    test_app: FastAPI,
    test_user: User,
) -> None:
    token = create_access_token(test_user.id, test_user.role)

    with TestClient(test_app) as client:
        response = client.get(
            "/protected",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    assert response.json() == {"id": str(test_user.id)}


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer invalid-token"],
)
def test_protected_route_rejects_missing_or_invalid_token(
    test_app: FastAPI,
    authorization: str | None,
) -> None:
    headers = {"Authorization": authorization} if authorization is not None else {}

    with TestClient(test_app) as client:
        response = client.get("/protected", headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("is_active", "token_role"),
    [
        (False, UserRole.CUSTOMER),
        (True, UserRole.RIDER),
    ],
)
def test_protected_route_rejects_inactive_user_or_role_mismatch(
    test_app: FastAPI,
    test_user: User,
    is_active: bool,
    token_role: UserRole,
) -> None:
    test_user.is_active = is_active
    token = create_access_token(test_user.id, token_role)

    with TestClient(test_app) as client:
        response = client.get(
            "/protected",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 401

from typing import Annotated
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, status
from fastapi.testclient import TestClient

from app.core.exceptions import APIError, register_exception_handlers
from app.db.session import get_db
from app.modules.auth.dependencies import require_roles
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token


@pytest.fixture
def test_user() -> User:
    return User(
        id=uuid4(),
        email="customer@example.com",
        password_hash="hashed-password",
        role=UserRole.CUSTOMER,
        is_active=True,
    )


@pytest.mark.asyncio
async def test_require_roles_returns_user_with_allowed_role(test_user: User) -> None:
    authorize = require_roles(UserRole.CUSTOMER, UserRole.RESTAURANT)

    result = await authorize(test_user)

    assert result is test_user


@pytest.mark.asyncio
async def test_require_roles_rejects_user_without_allowed_role(
    test_user: User,
) -> None:
    authorize = require_roles(UserRole.RIDER, UserRole.ADMIN)

    with pytest.raises(APIError) as error:
        await authorize(test_user)

    assert error.value.status_code == status.HTTP_403_FORBIDDEN
    assert error.value.code == "FORBIDDEN"
    assert error.value.message == "Insufficient permissions"


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        (None, 401),
        (UserRole.CUSTOMER, 200),
        (UserRole.RIDER, 403),
        (UserRole.RESTAURANT, 403),
        (UserRole.ADMIN, 403),
    ],
)
def test_role_authorization(
    role: UserRole | None,
    expected_status: int,
) -> None:
    app = FastAPI()
    register_exception_handlers(app)

    db = AsyncMock()
    headers: dict[str, str] = {}
    app.dependency_overrides[get_db] = lambda: db

    if role is not None:
        user = User(
            id=uuid4(),
            email="test@example.com",
            password_hash="unused",
            role=role,
            is_active=True,
        )
        db.get.return_value = user
        token = create_access_token(user.id, role)
        headers["Authorization"] = f"Bearer {token}"

    @app.get("/protected")
    async def protected(
        user: Annotated[
            User,
            Depends(require_roles(UserRole.CUSTOMER)),
        ],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    try:
        with TestClient(app) as client:
            response = client.get("/protected", headers=headers)
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == expected_status

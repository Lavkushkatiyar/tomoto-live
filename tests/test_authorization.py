from uuid import uuid4

import pytest
from fastapi import status

from app.core.exceptions import APIError
from app.modules.auth.dependencies import require_roles
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User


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

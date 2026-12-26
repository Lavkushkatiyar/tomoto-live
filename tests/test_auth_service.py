from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import hash_password
from app.modules.auth.service import authenticate_user


@pytest.fixture
def active_user() -> User:
    return User(
        id=uuid4(),
        email="customer@example.com",
        password_hash=hash_password("correct-password"),
        role=UserRole.CUSTOMER,
        is_active=True,
    )


@pytest.mark.asyncio
async def test_authenticate_user_normalizes_email_and_returns_user(
    active_user: User,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = active_user

    result = await authenticate_user(
        db,
        "  CUSTOMER@EXAMPLE.COM ",
        "correct-password",
    )

    assert result is active_user
    db.scalar.assert_awaited_once()
    statement = db.scalar.await_args.args[0]
    assert statement.compile().params["email_1"] == "customer@example.com"


@pytest.mark.asyncio
async def test_authenticate_user_rejects_incorrect_password(
    active_user: User,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = active_user

    result = await authenticate_user(db, active_user.email, "wrong-password")

    assert result is None


@pytest.mark.asyncio
async def test_authenticate_user_rejects_inactive_user(
    active_user: User,
) -> None:
    active_user.is_active = False
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = active_user

    result = await authenticate_user(db, active_user.email, "correct-password")

    assert result is None


@pytest.mark.asyncio
async def test_authenticate_user_returns_none_for_unknown_email() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None

    result = await authenticate_user(db, "missing@example.com", "password")

    assert result is None
    db.scalar.assert_awaited_once()

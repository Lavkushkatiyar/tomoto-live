from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.modules.auth.models import User
from app.modules.auth.security import hash_password, verify_password

DUMMY_PASSWORD_HASH = hash_password("dummy-password")


async def authenticate_user(
    db: AsyncSession,
    email: str,
    password: str,
) -> User | None:
    statement = select(User).where(
        User.email == email.strip().lower(),
    )

    user = await db.scalar(statement)

    password_hash = user.password_hash if user is not None else DUMMY_PASSWORD_HASH

    password_valid = await run_in_threadpool(
        verify_password,
        password,
        password_hash,
    )

    if user is None or not password_valid or not user.is_active:
        return None

    return user

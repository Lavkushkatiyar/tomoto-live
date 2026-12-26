from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import APIError
from app.db.session import get_db
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.auth.security import InvalidTokenError, decode_access_token

bearer_scheme = HTTPBearer(auto_error=False)

DatabaseSession = Annotated[AsyncSession, Depends(get_db)]

BearerCredentials = Annotated[
    HTTPAuthorizationCredentials | None,
    Depends(bearer_scheme),
]


def authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: BearerCredentials,
    db: DatabaseSession,
) -> User:
    if credentials is None:
        raise authentication_error()

    try:
        payload = decode_access_token(credentials.credentials)
    except InvalidTokenError as exc:
        raise authentication_error() from exc

    user = await db.get(User, payload.sub)

    if user is None or not user.is_active:
        raise authentication_error()

    if user.role != payload.role:
        raise authentication_error()

    return user


def require_roles(
    *allowed_roles: UserRole,
) -> Callable[[User], Awaitable[User]]:
    async def authorize(user: CurrentUser) -> User:
        if user.role not in allowed_roles:
            raise APIError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="FORBIDDEN",
                message="Insufficient permissions",
            )

        return user

    return authorize


CurrentUser = Annotated[User, Depends(get_current_user)]

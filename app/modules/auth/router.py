from fastapi import APIRouter

from app.modules.auth.dependencies import (
    DatabaseSession,
    authentication_error,
)
from app.modules.auth.schemas import LoginRequest, TokenResponse
from app.modules.auth.security import create_access_token
from app.modules.auth.service import authenticate_user

router = APIRouter(
    prefix="/api/auth",
    tags=["Authentication"],
)


@router.post("/login", response_model=TokenResponse)
async def login(
    request: LoginRequest,
    db: DatabaseSession,
) -> TokenResponse:
    user = await authenticate_user(
        db,
        request.email,
        request.password,
    )

    if user is None:
        raise authentication_error()

    return TokenResponse(
        access_token=create_access_token(user.id, user.role),
    )

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.modules.auth.enums import UserRole


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class TokenPayload(BaseModel):
    sub: UUID
    role: UserRole
    iat: int
    exp: int

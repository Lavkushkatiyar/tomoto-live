from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core.config import Settings, get_settings
from app.core.exceptions import APIError
from app.core.redis import RedisClient
from app.modules.auth.dependencies import DatabaseSession
from app.modules.evaluation.schemas import (
    ActorGenerationRequest,
    ActorGenerationResponse,
)
from app.modules.evaluation.service import generate_actors

router = APIRouter(
    prefix="/api/eval",
    tags=["Evaluation"],
)

AppSettings = Annotated[Settings, Depends(get_settings)]


@router.post(
    "/actors",
    response_model=ActorGenerationResponse,
)
async def create_actors(
    request: ActorGenerationRequest,
    db: DatabaseSession,
    settings: AppSettings,
    redis: RedisClient,
) -> ActorGenerationResponse:
    if not settings.enable_eval_hooks:
        raise APIError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="NOT_FOUND",
            message="Resource not found",
        )

    return await generate_actors(db, request, redis)

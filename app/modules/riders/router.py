from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.core.redis import RedisClient
from app.modules.auth.dependencies import DatabaseSession, require_roles
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.riders.schemas import RiderCoordinates
from app.modules.riders.service import update_rider_location

router = APIRouter(prefix="/api/riders", tags=["Riders"])
RiderUser = Annotated[User, Depends(require_roles(UserRole.RIDER))]


@router.post("/{rider_id}/location", status_code=status.HTTP_204_NO_CONTENT)
async def report_location(
    rider_id: UUID,
    coordinates: RiderCoordinates,
    user: RiderUser,
    db: DatabaseSession,
    redis: RedisClient,
) -> None:
    await update_rider_location(db, redis, rider_id, user, coordinates)

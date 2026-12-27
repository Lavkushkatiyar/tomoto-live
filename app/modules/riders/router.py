from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.core.redis import RedisClient
from app.modules.auth.dependencies import DatabaseSession, require_roles
from app.modules.auth.enums import UserRole
from app.modules.auth.models import User
from app.modules.dispatch.schemas import RiderOffersResponse
from app.modules.dispatch.services import accept_dispatch_offer, get_rider_offers
from app.modules.orders.schemas import OrderDetailResponse
from app.modules.riders.schemas import RiderCoordinates
from app.modules.riders.service import update_rider_location
from app.modules.tracking.enums import TrackingEventType
from app.modules.tracking.events import (
    publish_rider_location_events,
    publish_tracking_event,
)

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
    await update_rider_location(
        db,
        redis,
        rider_id,
        user,
        coordinates,
    )

    await publish_rider_location_events(
        db,
        redis,
        rider_id,
    )


@router.get(
    "/{rider_id}/offers",
    response_model=RiderOffersResponse,
    status_code=status.HTTP_200_OK,
)
async def retrieve_rider_offers(
    rider_id: UUID,
    user: RiderUser,
    db: DatabaseSession,
) -> RiderOffersResponse:
    return await get_rider_offers(
        db=db,
        rider_id=rider_id,
        user=user,
    )


@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
)
async def accept_offer(
    rider_id: UUID,
    offer_id: UUID,
    user: RiderUser,
    db: DatabaseSession,
    redis: RedisClient,
) -> OrderDetailResponse:
    response = await accept_dispatch_offer(
        db=db,
        rider_id=rider_id,
        offer_id=offer_id,
        user=user,
    )

    await publish_tracking_event(
        redis,
        response.id,
        TrackingEventType.RIDER_ASSIGNED,
    )

    return response

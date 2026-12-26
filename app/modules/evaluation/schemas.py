from uuid import UUID

from pydantic import BaseModel, Field


class Coordinates(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ActorGenerationRequest(BaseModel):
    riders: int = Field(ge=0, le=1000)
    restaurants: int = Field(ge=0, le=1000)
    customers: int = Field(ge=0, le=1000)
    near: Coordinates
    rider_capacity: int = Field(gt=0)


class ActorResponse(BaseModel):
    id: UUID
    token: str


class RiderActorResponse(ActorResponse):
    capacity: int


class ActorGenerationResponse(BaseModel):
    riders: list[RiderActorResponse]
    restaurants: list[ActorResponse]
    customers: list[ActorResponse]

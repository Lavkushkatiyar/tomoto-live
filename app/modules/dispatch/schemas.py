from uuid import UUID

from pydantic import BaseModel


class DispatchOfferResponse(BaseModel):
    offer_id: UUID
    order_id: UUID


class RiderOffersResponse(BaseModel):
    offers: list[DispatchOfferResponse]

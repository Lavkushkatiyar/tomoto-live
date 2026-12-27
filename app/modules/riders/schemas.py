from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

GEO_MAX_LATITUDE = 85.05112878


class RiderCoordinates(BaseModel):
    lat: Annotated[
        float, Field(ge=-GEO_MAX_LATITUDE, le=GEO_MAX_LATITUDE, allow_inf_nan=False)
    ]
    lng: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]


class RiderLocation(RiderCoordinates):
    updated_at: datetime

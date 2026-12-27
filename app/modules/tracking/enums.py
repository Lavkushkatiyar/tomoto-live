from enum import StrEnum


class TrackingEventType(StrEnum):
    SNAPSHOT = "snapshot"
    STATUS_UPDATED = "status_updated"
    RIDER_ASSIGNED = "rider_assigned"
    LOCATION_UPDATED = "location_updated"
    ETA_UPDATED = "eta_updated"
    ORDER_COMPLETED = "order_completed"

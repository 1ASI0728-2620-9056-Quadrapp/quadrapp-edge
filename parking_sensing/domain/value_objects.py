"""Value objects of the Parking Sensing bounded context of the edge.

The names and values are those of the Quadrapp backend (Parking Sensing
``ReadingKind``, ``SensorState`` and ``PassDirection``), so a reading keeps the
same meaning on both sides.
"""
from enum import Enum


class ReadingKind(str, Enum):
    SPACE = "SPACE"
    PASS = "PASS"
    HEARTBEAT = "HEARTBEAT"


class SensorState(str, Enum):
    FREE = "FREE"
    OCCUPIED = "OCCUPIED"


class PassDirection(str, Enum):
    IN = "IN"
    OUT = "OUT"


class OutboxStatus(str, Enum):
    """Delivery state of a reading in the store-and-forward outbox."""

    PENDING = "PENDING"
    PUBLISHED = "PUBLISHED"
    #: The backend answered that it will never accept the reading.
    REJECTED = "REJECTED"


class ForwardReason(str, Enum):
    """Why the edge forwarded a reading to the backend, or why it did not."""

    STATE_CHANGE = "STATE_CHANGE"
    CONFIRMATION = "CONFIRMATION"
    REFRESH = "REFRESH"
    PASSAGE = "PASSAGE"
    HEARTBEAT = "HEARTBEAT"
    UNCHANGED = "UNCHANGED"

    @property
    def forwarded(self) -> bool:
        return self is not ForwardReason.UNCHANGED

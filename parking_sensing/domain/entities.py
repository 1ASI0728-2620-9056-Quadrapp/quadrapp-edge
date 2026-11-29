"""Entities and aggregates of the Parking Sensing bounded context of the edge.

* :class:`SensorReading` is one reading accepted by the edge, held in the
  outbox until the backend acknowledges it. Its invariants are the ones the
  backend enforces on ``SensorReading``, so a reading the edge accepts is never
  rejected upstream as malformed.
* :class:`SensorFeed` is the memory the edge keeps of each sensor: the last
  state it forwarded and when. It decides which space readings are worth
  sending and guarantees strictly increasing reading times per sensor, which
  the backend requires (an older or equal time is dropped as out of order).
"""
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from parking_sensing.domain.errors import InvalidReadingError
from parking_sensing.domain.value_objects import (
    ForwardReason,
    OutboxStatus,
    PassDirection,
    ReadingKind,
    SensorState,
)

MAX_SENSOR_ID_LENGTH = 80
_ONE_MILLISECOND = timedelta(milliseconds=1)


@dataclass
class SensorReading:
    """A reading of one sensor (or of the gateway itself), ready to publish."""

    sensor_id: str
    kind: ReadingKind
    reading_at: datetime
    state: SensorState | None = None
    direction: PassDirection | None = None
    battery: int | None = None
    rssi: int | None = None
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: OutboxStatus = OutboxStatus.PENDING
    attempts: int = 0
    last_error: str | None = None
    id: int | None = None

    def __post_init__(self):
        if not self.sensor_id or not self.sensor_id.strip():
            raise InvalidReadingError("sensorId is required.")
        self.sensor_id = self.sensor_id.strip()
        if len(self.sensor_id) > MAX_SENSOR_ID_LENGTH:
            raise InvalidReadingError(f"sensorId must not exceed {MAX_SENSOR_ID_LENGTH} characters.")
        if self.reading_at.tzinfo is None:
            raise InvalidReadingError("readingAt must be timezone-aware.")
        if self.kind is ReadingKind.SPACE and (self.state is None or self.direction is not None):
            raise InvalidReadingError("SPACE requires state FREE or OCCUPIED and no direction.")
        if self.kind is ReadingKind.PASS and (self.direction is None or self.state is not None):
            raise InvalidReadingError("PASS requires direction IN or OUT and no state.")
        if self.kind is ReadingKind.HEARTBEAT and (self.state is not None or self.direction is not None):
            raise InvalidReadingError("HEARTBEAT cannot carry state or direction.")
        if self.battery is not None and not 0 <= self.battery <= 100:
            raise InvalidReadingError("battery must be between 0 and 100.")
        uuid.UUID(self.event_id)


@dataclass
class SensorFeed:
    """Per-sensor memory of the edge.

    Attributes:
        sensor_id: Hardware id of the sensor (or of the gateway).
        last_reading_at: Time of the last reading stamped for this sensor.
        forwarded_state: Last space state sent to the backend.
        state_since: When ``forwarded_state`` was first sent (start of the change).
        last_forwarded_at: When a space reading of this sensor was last sent.
        confirmed: Whether the confirmation of ``forwarded_state`` was already sent.
    """

    sensor_id: str
    last_reading_at: datetime | None = None
    forwarded_state: SensorState | None = None
    state_since: datetime | None = None
    last_forwarded_at: datetime | None = None
    confirmed: bool = False

    def stamp(self, now: datetime) -> datetime:
        """Return the reading time for a reading taken ``now``: strictly after the previous one."""
        reading_at = now
        if self.last_reading_at is not None and reading_at <= self.last_reading_at:
            reading_at = self.last_reading_at + _ONE_MILLISECOND
        self.last_reading_at = reading_at
        return reading_at

    def evaluate_space(self, state: SensorState, reading_at: datetime,
                       confirmation_delay: timedelta, refresh_interval: timedelta) -> ForwardReason:
        """Decide whether a space reading must reach the backend.

        The backend confirms a change only when a *further* reading with the
        same state arrives after the parking lot's minimum detection time, and
        never confirms from silence. So the edge forwards:

        1. every change of state (the backend starts its detection window);
        2. the first equal reading once ``confirmation_delay`` has passed
           since the change (the backend confirms it);
        3. an equal reading every ``refresh_interval`` (keeps the sensor alive).

        Every other equal reading is suppressed: a sensor node can sample every
        second without flooding the backend.
        """
        if state != self.forwarded_state:
            self.forwarded_state = state
            self.state_since = reading_at
            self.confirmed = False
            reason = ForwardReason.STATE_CHANGE
        elif not self.confirmed and reading_at - self.state_since >= confirmation_delay:
            self.confirmed = True
            reason = ForwardReason.CONFIRMATION
        elif reading_at - self.last_forwarded_at >= refresh_interval:
            reason = ForwardReason.REFRESH
        else:
            return ForwardReason.UNCHANGED
        self.last_forwarded_at = reading_at
        return reason

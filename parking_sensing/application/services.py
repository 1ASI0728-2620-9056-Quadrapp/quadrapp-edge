"""Application services of the Parking Sensing bounded context.

* :class:`SensorReadingApplicationService`: *record a reading* of a sensor
  node. The reading is validated, filtered by the edge rules and written to the
  outbox **before** any network call, so nothing is lost while the backend
  or the Internet link is down.
* :class:`GatewayHeartbeatService`: *report the gateway alive*.
* :class:`OutboxPublicationService`: *drain the outbox* to the backend, in
  order, stopping at the first failure so readings of a sensor never overtake
  each other (the backend drops a reading older than the last one it saw).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import timedelta

from parking_sensing.domain.entities import SensorReading
from parking_sensing.domain.errors import InvalidReadingError
from parking_sensing.domain.services import SpaceDetectionPolicy
from parking_sensing.domain.value_objects import ForwardReason, PassDirection, ReadingKind, SensorState
from parking_sensing.infrastructure.repositories import OutboxRepository, SensorFeedRepository
from shared.infrastructure.clock import SystemClock
from shared.infrastructure.database import db

logger = logging.getLogger(__name__)

#: Which registry device type may send which reading kind (HEARTBEAT: any).
_KIND_BY_DEVICE_TYPE = {"SPACE_SENSOR": ReadingKind.SPACE, "PASS_SENSOR": ReadingKind.PASS}


@dataclass(frozen=True)
class RecordReadingCommand:
    """A reading as reported by a sensor node, before the edge rules are applied.

    A space sensor reports either ``state`` directly (for example an IR or
    magnetic sensor) or ``distance_cm`` (an ultrasonic sensor), which the edge
    classifies.
    """

    sensor_id: str
    device_type: str
    kind: str
    state: str | None = None
    direction: str | None = None
    distance_cm: float | None = None
    battery: int | None = None
    rssi: int | None = None


@dataclass(frozen=True)
class RecordReadingResult:
    sensor_id: str
    kind: ReadingKind
    reason: ForwardReason
    state: SensorState | None
    event_id: str | None

    @property
    def forwarded(self) -> bool:
        return self.reason.forwarded


def _parse_enum(enum_type, value, field_name: str):
    if value is None:
        return None
    try:
        return enum_type(value)
    except ValueError as error:
        allowed = ", ".join(item.value for item in enum_type)
        raise InvalidReadingError(f"{field_name} must be one of {allowed}.") from error


def _optional_int(value, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidReadingError(f"{field_name} must be an integer.")
    return value


class SensorReadingApplicationService:

    def __init__(self, detection_policy: SpaceDetectionPolicy, confirmation_delay_s: float,
                 refresh_interval_s: float, feeds: SensorFeedRepository | None = None,
                 outbox: OutboxRepository | None = None, clock=SystemClock):
        self.detection_policy = detection_policy
        self.confirmation_delay = timedelta(seconds=confirmation_delay_s)
        self.refresh_interval = timedelta(seconds=refresh_interval_s)
        self.feeds = feeds or SensorFeedRepository()
        self.outbox = outbox or OutboxRepository()
        self.clock = clock
        # One reading at a time: the feed of a sensor is read, changed and saved as a unit.
        self._lock = threading.Lock()

    def record(self, command: RecordReadingCommand) -> RecordReadingResult:
        kind = _parse_enum(ReadingKind, command.kind, "kind")
        if kind is None:
            raise InvalidReadingError("kind is required.")
        if kind is not ReadingKind.HEARTBEAT and _KIND_BY_DEVICE_TYPE.get(command.device_type) is not kind:
            raise InvalidReadingError(f"A {command.device_type} cannot send {kind.value} readings.")
        battery = _optional_int(command.battery, "battery")
        rssi = _optional_int(command.rssi, "rssi")

        # IMMEDIATE takes the write lock up front: a deferred transaction that reads first fails with
        # "database is locked" when the publisher thread writes before it does.
        with self._lock, db.atomic("IMMEDIATE"):
            feed = self.feeds.find_or_open(command.sensor_id)
            state = direction = None
            if kind is ReadingKind.SPACE:
                state = self._space_state(command, feed.forwarded_state)
            elif kind is ReadingKind.PASS:
                direction = _parse_enum(PassDirection, command.direction, "direction")
            elif command.state is not None or command.direction is not None:
                raise InvalidReadingError("HEARTBEAT cannot carry state or direction.")

            reading_at = feed.stamp(self.clock.now())
            reading = SensorReading(sensor_id=command.sensor_id, kind=kind, reading_at=reading_at,
                                    state=state, direction=direction, battery=battery, rssi=rssi)
            if kind is ReadingKind.SPACE:
                reason = feed.evaluate_space(state, reading_at, self.confirmation_delay, self.refresh_interval)
            else:
                reason = ForwardReason.PASSAGE if kind is ReadingKind.PASS else ForwardReason.HEARTBEAT

            self.feeds.save(feed)
            if reason.forwarded:
                self.outbox.add(reading)

        return RecordReadingResult(sensor_id=reading.sensor_id, kind=kind, reason=reason, state=state,
                                   event_id=reading.event_id if reason.forwarded else None)

    def _space_state(self, command: RecordReadingCommand, previous: SensorState | None) -> SensorState:
        if command.direction is not None:
            raise InvalidReadingError("SPACE cannot carry direction.")
        if (command.state is None) == (command.distance_cm is None):
            raise InvalidReadingError("SPACE requires exactly one of state or distanceCm.")
        if command.state is not None:
            return _parse_enum(SensorState, command.state, "state")
        return self.detection_policy.classify(command.distance_cm, previous)


class GatewayHeartbeatService:
    """Queues a HEARTBEAT of the gateway itself (``sensorId`` = gateway hardware id)."""

    def __init__(self, readings: SensorReadingApplicationService, gateway_hardware_id: str):
        self.readings = readings
        self.gateway_hardware_id = gateway_hardware_id

    def emit(self) -> RecordReadingResult:
        return self.readings.record(RecordReadingCommand(
            sensor_id=self.gateway_hardware_id, device_type="GATEWAY", kind=ReadingKind.HEARTBEAT.value))


@dataclass(frozen=True)
class DrainResult:
    published: int
    error: str | None


class OutboxPublicationService:

    def __init__(self, publisher, batch_size: int, retention_hours: int,
                 outbox: OutboxRepository | None = None, clock=SystemClock):
        self.publisher = publisher
        self.batch_size = batch_size
        self.retention = timedelta(hours=retention_hours)
        self.outbox = outbox or OutboxRepository()
        self.clock = clock

    def drain(self) -> DrainResult:
        """Publish pending readings in order until the outbox is empty or one fails."""
        published = 0
        while True:
            batch = self.outbox.next_pending(self.batch_size)
            if not batch:
                return DrainResult(published, None)
            for reading in batch:
                result = self.publisher.publish(reading)
                if result.rejected:
                    # Retrying would block every later reading behind one the backend never accepts.
                    logger.error("Backend rejected reading %s of %s: %s", reading.event_id, reading.sensor_id,
                                 result.error)
                    self.outbox.mark_rejected(reading.id, result.error or "rejected", self.clock.now())
                    continue
                if not result.acknowledged:
                    self.outbox.mark_attempt_failed(reading.id, result.error or "unknown error")
                    return DrainResult(published, result.error)
                self.outbox.mark_published(reading.id, self.clock.now())
                published += 1

    def purge(self) -> int:
        return self.outbox.purge_settled_before(self.clock.now() - self.retention)

    def status(self) -> dict:
        counts = self.outbox.counts()
        oldest = self.outbox.oldest_pending()
        return {
            "backendConnected": bool(getattr(self.publisher, "connected", False)),
            "pending": counts["PENDING"],
            "published": counts["PUBLISHED"],
            "rejected": counts["REJECTED"],
            "oldestPendingAt": oldest.reading_at.isoformat() if oldest else None,
            "lastError": oldest.last_error if oldest else None,
        }

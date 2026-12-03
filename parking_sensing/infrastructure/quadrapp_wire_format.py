"""Anti-corruption layer towards the Quadrapp backend: the reading payload.

The backend reads one JSON object per reading in ``SensorReadingTranslator``,
whatever the transport (MQTT or HTTP): ``eventId``, ``sensorId``, ``kind``,
``state`` | ``direction``, ``ts`` (ISO-8601 UTC with milliseconds and ``Z``),
and the optional ``battery`` and ``rssi``. Both publishers send exactly this.
"""
from dataclasses import dataclass
from datetime import datetime, timezone

from parking_sensing.domain.entities import SensorReading


def format_instant(moment: datetime) -> str:
    """ISO-8601 in UTC with milliseconds and a trailing Z, e.g. 2026-10-09T13:05:12.200Z."""
    utc = moment.astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def to_wire_payload(reading: SensorReading) -> dict:
    payload = {
        "eventId": reading.event_id,
        "sensorId": reading.sensor_id,
        "kind": reading.kind.value,
        "ts": format_instant(reading.reading_at),
    }
    if reading.state is not None:
        payload["state"] = reading.state.value
    if reading.direction is not None:
        payload["direction"] = reading.direction.value
    if reading.battery is not None:
        payload["battery"] = reading.battery
    if reading.rssi is not None:
        payload["rssi"] = reading.rssi
    return payload


@dataclass(frozen=True)
class PublishResult:
    """Outcome of one delivery: acknowledged, rejected for good, or to be retried (neither)."""

    acknowledged: bool
    error: str | None = None
    rejected: bool = False

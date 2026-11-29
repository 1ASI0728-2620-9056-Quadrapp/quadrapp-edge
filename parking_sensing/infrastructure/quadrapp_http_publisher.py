"""Anti-corruption layer towards the Quadrapp backend: the gateway HTTP contract.

It is the only component of the edge that knows the wire format the backend
reads in ``SensorReadingTranslator``:

* ``POST {QUADRAPP_API_URL}/api/v1/gateway-readings``;
* headers ``X-Gateway-Id`` (hardware id) and ``X-Gateway-Key``;
* one JSON object per request with ``eventId``, ``sensorId``, ``kind``,
  ``state`` | ``direction``, ``ts`` (ISO-8601 UTC with milliseconds and ``Z``),
  and the optional ``battery`` and ``rssi``.

Sending a reading twice is safe: the backend drops a repeated ``eventId``.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import requests

from parking_sensing.domain.entities import SensorReading

logger = logging.getLogger(__name__)

#: The backend will never accept this reading, so it must not be sent again.
_REJECTED_STATUSES = (400, 413, 415, 422)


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


class QuadrappHttpPublisher:
    """Sends the readings of this gateway to the backend over one keep-alive HTTP session."""

    def __init__(self, api_url: str, gateway_hardware_id: str, gateway_key: str, timeout_s: float,
                 session: requests.Session | None = None):
        self.url = f"{api_url.rstrip('/')}/api/v1/gateway-readings"
        self.timeout_s = timeout_s
        self._session = session or requests.Session()
        self._headers = {"X-Gateway-Id": gateway_hardware_id, "X-Gateway-Key": gateway_key}
        #: Whether the last attempt reached the backend with a valid credential.
        self.connected = False

    def publish(self, reading: SensorReading) -> PublishResult:
        """Never raises: an unreachable backend is an expected condition of an edge."""
        try:
            response = self._session.post(self.url, json=to_wire_payload(reading), headers=self._headers,
                                          timeout=self.timeout_s, allow_redirects=False)
        except requests.RequestException as error:
            self.connected = False
            return PublishResult(False, f"Backend unreachable: {error.__class__.__name__}")

        status = response.status_code
        self.connected = status not in (401, 403) and status < 500
        if 200 <= status < 300:
            return PublishResult(True)
        detail = f"HTTP {status}: {response.text[:200]}"
        if status in (401, 403):
            return PublishResult(False, f"{detail} (check QUADRAPP_GATEWAY_HARDWARE_ID and QUADRAPP_GATEWAY_KEY)")
        return PublishResult(False, detail, rejected=status in _REJECTED_STATUSES)

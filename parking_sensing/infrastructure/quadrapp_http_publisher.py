"""Anti-corruption layer towards the Quadrapp backend: the gateway HTTP contract.

The alternative transport to MQTT (``EDGE_TRANSPORT=http``):

* ``POST {QUADRAPP_API_URL}/api/v1/gateway-readings``;
* headers ``X-Gateway-Id`` (hardware id) and ``X-Gateway-Key``;
* one JSON object per request: the payload of ``quadrapp_wire_format``.

Sending a reading twice is safe: the backend drops a repeated ``eventId``.
"""
import logging

import requests

from parking_sensing.domain.entities import SensorReading
from parking_sensing.infrastructure.quadrapp_wire_format import PublishResult, format_instant, to_wire_payload

__all__ = ["PublishResult", "QuadrappHttpPublisher", "format_instant", "to_wire_payload"]

logger = logging.getLogger(__name__)

#: The backend will never accept this reading, so it must not be sent again.
_REJECTED_STATUSES = (400, 413, 415, 422)


class QuadrappHttpPublisher:
    """Sends the readings of this gateway to the backend over one keep-alive HTTP session."""

    def __init__(self, api_url: str, gateway_hardware_id: str, gateway_key: str, timeout_s: float,
                 session: requests.Session | None = None):
        self.url = f"{api_url.rstrip('/')}/api/v1/gateway-readings"
        #: Where the readings go, for logs and /health.
        self.target = self.url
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

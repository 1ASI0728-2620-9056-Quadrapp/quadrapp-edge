"""Anti-corruption layer towards the Quadrapp backend: the gateway MQTT contract.

The default transport (``EDGE_TRANSPORT=mqtt``). It knows how the backend's
broker (``deploy/mosquitto`` of quadrapp-backend) expects a gateway:

* MQTT 5 over TLS on 8883 (the broker's Let's Encrypt certificate, checked
  against the system CAs), with the credential ``scripts/add-gateway.sh``
  creates: username and client id ``gw-<tenantId>-<gatewayId>`` and a password;
* topic ``quadrapp/<tenantId>/<gatewayId>/readings``, the only one the broker
  lets this gateway publish to; the backend takes the institution and the
  gateway from the topic, never from the payload;
* QoS 1 and one JSON object per message: the payload of ``quadrapp_wire_format``.

A reading counts as delivered only when the broker confirms it with a
successful PUBACK, so the outbox keeps it until then and the next reading
waits: store-and-forward and order are those of the HTTP publisher. A message
sent twice (a PUBACK lost with the connection) is safe: the backend drops a
repeated ``eventId``.
"""
import json
import logging
import threading
from typing import Callable

import paho.mqtt.client as mqtt

from parking_sensing.domain.entities import SensorReading
from parking_sensing.infrastructure.quadrapp_wire_format import PublishResult, to_wire_payload

logger = logging.getLogger(__name__)

_KEEPALIVE_S = 30
_RECONNECT_MIN_S = 1
_RECONNECT_MAX_S = 30


def gateway_client_id(tenant_id: int, gateway_hardware_id: str) -> str:
    """Client id (and default username) the broker requires of this gateway."""
    return f"gw-{tenant_id}-{gateway_hardware_id}"


def _new_paho_client(client_id: str) -> mqtt.Client:
    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv5)


class QuadrappMqttPublisher:
    """Publishes the readings of this gateway to the backend's broker over one MQTT session.

    The connection is opened by :meth:`start` (or the first :meth:`publish`) and kept by
    paho's network thread, which reconnects on its own; meanwhile ``publish`` fails fast
    and the outbox backs off.
    """

    def __init__(self, host: str, port: int, tenant_id: int, gateway_hardware_id: str, username: str,
                 password: str, tls: bool, timeout_s: float, *,
                 client_factory: Callable[[str], mqtt.Client] = _new_paho_client,
                 first_connect_wait_s: float | None = None):
        self.host = host
        self.port = port
        self.topic = f"quadrapp/{tenant_id}/{gateway_hardware_id}/readings"
        self.client_id = gateway_client_id(tenant_id, gateway_hardware_id)
        self.timeout_s = timeout_s
        self._first_connect_wait_s = timeout_s if first_connect_wait_s is None else first_connect_wait_s
        #: Where the readings go, for logs and /health.
        self.target = f"{'mqtts' if tls else 'mqtt'}://{host}:{port}/{self.topic}"
        self._username = username
        self._password = password
        self._tls = tls
        self._client_factory = client_factory
        self._client: mqtt.Client | None = None
        self._start_lock = threading.Lock()
        self._online = threading.Event()
        self._connection_error: str | None = None
        #: PUBACK reason code of each message id, written by paho's network thread.
        self._pubacks: dict[int, object] = {}

    @property
    def connected(self) -> bool:
        """Whether the broker accepted this gateway's session and it is still open."""
        return self._online.is_set()

    def start(self) -> None:
        """Open the connection in the background; safe to call more than once."""
        with self._start_lock:
            if self._client is not None:
                return
            client = self._client_factory(self.client_id)
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.on_publish = self._on_publish
            if self._username:
                client.username_pw_set(self._username, self._password or None)
            if self._tls:
                client.tls_set()  # system CA certificates, hostname checked
            client.reconnect_delay_set(_RECONNECT_MIN_S, _RECONNECT_MAX_S)
            client.connect_async(self.host, self.port, keepalive=_KEEPALIVE_S)
            client.loop_start()
            self._client = client
        # The first drain usually runs right away: give the first connection a chance.
        self._online.wait(self._first_connect_wait_s)

    def publish(self, reading: SensorReading) -> PublishResult:
        """Never raises: an unreachable broker is an expected condition of an edge."""
        self.start()
        if not self._online.is_set():
            detail = f": {self._connection_error}" if self._connection_error else ""
            return PublishResult(False, f"Broker {self.host}:{self.port} unreachable{detail}")

        body = json.dumps(to_wire_payload(reading), separators=(",", ":")).encode("utf-8")
        info = self._client.publish(self.topic, body, qos=1, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            return PublishResult(False, f"Publish failed: {mqtt.error_string(info.rc)}")
        try:
            info.wait_for_publish(self.timeout_s)
        except (RuntimeError, ValueError) as error:
            return PublishResult(False, f"Publish failed: {error}")
        if not info.is_published():
            return PublishResult(False, f"No PUBACK from the broker within {self.timeout_s:g}s")

        reason = self._pubacks.pop(info.mid, None)
        if reason is not None and _refused(reason):
            # Not rejected for good: a missing ACL or subscriber is a deployment problem to fix,
            # and the reading must wait in the outbox until it is fixed.
            hint = " (check QUADRAPP_TENANT_ID and QUADRAPP_GATEWAY_HARDWARE_ID against the broker ACL)" \
                if getattr(reason, "value", None) == 0x87 else ""
            return PublishResult(False, f"Broker refused the reading: {reason}{hint}")
        return PublishResult(True)

    # --- paho callbacks (network thread) ---------------------------------------

    def _on_connect(self, _client, _userdata, _flags, reason_code, _properties) -> None:
        if reason_code.is_failure:
            self._connection_error = f"connection refused: {reason_code}"
            logger.error("MQTT broker %s:%s refused %s: %s (check QUADRAPP_MQTT_USERNAME and "
                         "QUADRAPP_MQTT_PASSWORD)", self.host, self.port, self.client_id, reason_code)
            return
        self._connection_error = None
        self._online.set()
        logger.info("Connected to MQTT broker %s:%s as %s", self.host, self.port, self.client_id)

    def _on_disconnect(self, _client, _userdata, _flags, reason_code, _properties) -> None:
        was_online = self._online.is_set()
        self._online.clear()
        if was_online:
            logger.warning("Disconnected from MQTT broker %s:%s (%s); reconnecting", self.host, self.port,
                           reason_code)

    def _on_publish(self, _client, _userdata, mid, reason_code, _properties) -> None:
        self._pubacks[mid] = reason_code


def _refused(reason_code) -> bool:
    """A failed PUBACK, or "No matching subscribers": in both cases the backend gets nothing."""
    return reason_code.is_failure or reason_code.value == 0x10

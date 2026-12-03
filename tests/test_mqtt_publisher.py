"""The MQTT publisher sends the backend wire format and confirms a reading only on its PUBACK.

A fake paho client stands in for the broker: no network is needed.
"""
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import app as edge
from parking_sensing.application.services import OutboxPublicationService
from parking_sensing.domain.entities import SensorReading
from parking_sensing.domain.value_objects import PassDirection, ReadingKind, SensorState
from parking_sensing.infrastructure.quadrapp_http_publisher import QuadrappHttpPublisher, to_wire_payload
from parking_sensing.infrastructure.quadrapp_mqtt_publisher import QuadrappMqttPublisher
from parking_sensing.infrastructure.repositories import OutboxRepository
from shared.infrastructure.config import Config
from shared.infrastructure.database import init_db

from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

AT = datetime(2026, 11, 26, 13, 0, 0, 200000, tzinfo=timezone.utc)
MQTT_ERR_SUCCESS = 0
MQTT_ERR_NO_CONN = 4


class FakeMessageInfo:
    def __init__(self, client, mid: int, rc: int):
        self.client = client
        self.mid = mid
        self.rc = rc
        self.waited_for = None
        self._published = False

    def wait_for_publish(self, timeout=None):
        self.waited_for = timeout
        if self.client.puback is not None:
            self.client.on_publish(self.client, None, self.mid, ReasonCode(PacketTypes.PUBACK, self.client.puback),
                                   None)
            self._published = True

    def is_published(self):
        return self._published


class FakeMqttClient:
    """Records what the publisher asks of paho; ``puback`` is the broker's answer (None: no answer)."""

    def __init__(self, client_id: str, online: bool = True, puback: str | None = "Success"):
        self.client_id = client_id
        self.online = online
        self.puback = puback
        self.credentials = None
        self.tls = False
        self.connected_to = None
        self.started = False
        self.published = []
        self.on_connect = self.on_disconnect = self.on_publish = None

    def username_pw_set(self, username, password=None):
        self.credentials = (username, password)

    def tls_set(self, *args, **kwargs):
        self.tls = True

    def reconnect_delay_set(self, min_delay=1, max_delay=120):
        pass

    def connect_async(self, host, port=1883, keepalive=60, **kwargs):
        self.connected_to = (host, port)

    def loop_start(self):
        self.started = True
        if self.online:
            self.come_back()

    def loop_stop(self):
        self.started = False

    def disconnect(self, *args, **kwargs):
        pass

    def come_back(self):
        self.online = True
        self.on_connect(self, None, SimpleNamespace(session_present=False), ReasonCode(PacketTypes.CONNACK, "Success"),
                        None)

    def go_away(self):
        self.online = False
        self.on_disconnect(self, None, SimpleNamespace(), ReasonCode(PacketTypes.DISCONNECT, "Unspecified error"),
                           None)

    def publish(self, topic, payload=None, qos=0, retain=False, properties=None):
        if not self.online:
            return FakeMessageInfo(self, 0, MQTT_ERR_NO_CONN)
        info = FakeMessageInfo(self, len(self.published) + 1, MQTT_ERR_SUCCESS)
        self.published.append({"topic": topic, "payload": payload, "qos": qos, "retain": retain, "info": info})
        return info


def space_reading(**overrides) -> SensorReading:
    values = {"sensor_id": "ss-01", "kind": ReadingKind.SPACE, "reading_at": AT, "state": SensorState.OCCUPIED,
              "battery": 88, "rssi": -60}
    values.update(overrides)
    return SensorReading(**values)


def make_publisher(tls=True, **fake_options) -> tuple[QuadrappMqttPublisher, FakeMqttClient]:
    clients = []

    def factory(client_id):
        clients.append(FakeMqttClient(client_id, **fake_options))
        return clients[-1]

    publisher = QuadrappMqttPublisher("broker.example.org", 8883, tenant_id=7, gateway_hardware_id="gw-x",
                                      username="gw-7-gw-x", password="secret", tls=tls, timeout_s=2.5,
                                      client_factory=factory, first_connect_wait_s=0)
    publisher.start()
    return publisher, clients[0]


class QuadrappMqttPublisherTest(unittest.TestCase):

    def publisher(self, tls=True, **fake_options):
        return make_publisher(tls, **fake_options)

    def test_connects_as_the_gateway_with_credentials_and_tls(self):
        publisher, client = self.publisher()
        self.assertEqual(client.client_id, "gw-7-gw-x")
        self.assertEqual(client.credentials, ("gw-7-gw-x", "secret"))
        self.assertTrue(client.tls)
        self.assertEqual(client.connected_to, ("broker.example.org", 8883))
        self.assertTrue(client.started and publisher.connected)

    def test_plain_connection_when_tls_is_off(self):
        _, client = self.publisher(tls=False)
        self.assertFalse(client.tls)

    def test_publishes_on_the_gateway_readings_topic_with_qos_1(self):
        publisher, client = self.publisher()
        result = publisher.publish(space_reading())
        self.assertTrue(result.acknowledged)
        [message] = client.published
        self.assertEqual(message["topic"], "quadrapp/7/gw-x/readings")
        self.assertEqual((message["qos"], message["retain"]), (1, False))

    def test_payload_is_the_one_the_http_publisher_posts(self):
        readings = [space_reading(),
                    SensorReading(sensor_id="ps-01", kind=ReadingKind.PASS, reading_at=AT,
                                  direction=PassDirection.IN),
                    SensorReading(sensor_id="gw-x", kind=ReadingKind.HEARTBEAT, reading_at=AT)]
        publisher, client = self.publisher()
        session = SimpleNamespace(posted=[])
        session.post = lambda url, **request: session.posted.append(request["json"]) or SimpleNamespace(
            status_code=202, text="")
        http = QuadrappHttpPublisher("http://backend", "gw-x", "key", 5, session=session)
        for reading in readings:
            publisher.publish(reading)
            http.publish(reading)

        sent = [json.loads(message["payload"]) for message in client.published]
        self.assertEqual(sent, session.posted)
        self.assertEqual(sent, [to_wire_payload(reading) for reading in readings])
        self.assertEqual(sent[0], {"eventId": readings[0].event_id, "sensorId": "ss-01", "kind": "SPACE",
                                   "state": "OCCUPIED", "ts": "2026-11-26T13:00:00.200Z", "battery": 88,
                                   "rssi": -60})

    def test_acknowledged_only_after_the_puback(self):
        publisher, client = self.publisher()
        self.assertTrue(publisher.publish(space_reading()).acknowledged)
        self.assertEqual(client.published[0]["info"].waited_for, 2.5)

        client.puback = None
        result = publisher.publish(space_reading())
        self.assertFalse(result.acknowledged)
        self.assertFalse(result.rejected)
        self.assertIn("PUBACK", result.error)

    def test_a_refused_puback_is_not_an_acknowledgement(self):
        for answer in ("Not authorized", "No matching subscribers"):
            publisher, _ = self.publisher(puback=answer)
            result = publisher.publish(space_reading())
            self.assertFalse(result.acknowledged, answer)
            self.assertFalse(result.rejected, answer)
            self.assertIn(answer, result.error)

    def test_nothing_is_published_while_the_broker_is_unreachable(self):
        publisher, client = self.publisher(online=False)
        result = publisher.publish(space_reading())
        self.assertFalse(result.acknowledged or result.rejected)
        self.assertEqual(client.published, [])
        self.assertFalse(publisher.connected)

        client.come_back()
        self.assertTrue(publisher.publish(space_reading()).acknowledged)
        client.go_away()
        self.assertFalse(publisher.connected)


class MqttStoreAndForwardTest(unittest.TestCase):

    def setUp(self):
        init_db(":memory:")
        self.outbox = OutboxRepository()
        self.publisher, self.client = make_publisher(online=False)
        self.publication = OutboxPublicationService(self.publisher, batch_size=10, retention_hours=1,
                                                    outbox=self.outbox)

    def test_unacknowledged_readings_stay_in_the_outbox_and_leave_in_order(self):
        first = self.outbox.add(space_reading(sensor_id="ss-01"))
        second = self.outbox.add(space_reading(sensor_id="ss-02"))

        self.assertIsNotNone(self.publication.drain().error)
        self.assertEqual(self.outbox.counts()["PENDING"], 2)

        self.client.come_back()
        self.client.puback = None
        self.assertIsNotNone(self.publication.drain().error)
        self.assertEqual(self.outbox.counts()["PENDING"], 2)

        self.client.puback = "Success"
        self.assertEqual(self.publication.drain().published, 2)
        self.assertEqual(self.outbox.counts()["PENDING"], 0)
        acknowledged = [json.loads(m["payload"])["eventId"] for m in self.client.published if m["info"].is_published()]
        self.assertEqual(acknowledged, [first.event_id, second.event_id])


class TransportSelectionTest(unittest.TestCase):

    def test_mqtt_is_the_default_transport(self):
        self.assertEqual(Config.TRANSPORT, "mqtt")

    def test_the_transport_selects_the_publisher(self):
        with mock.patch.object(Config, "TRANSPORT", "mqtt"):
            publisher = edge.create_publisher()
            self.assertIsInstance(publisher, QuadrappMqttPublisher)
            self.assertEqual(publisher.topic, f"quadrapp/{Config.TENANT_ID}/{Config.GATEWAY_HARDWARE_ID}/readings")
            self.assertFalse(publisher.connected)
        with mock.patch.object(Config, "TRANSPORT", "http"):
            self.assertIsInstance(edge.create_publisher(), QuadrappHttpPublisher)

    def test_invalid_mqtt_settings_fail_fast(self):
        with mock.patch.object(Config, "TRANSPORT", "amqp"), self.assertRaisesRegex(ValueError, "EDGE_TRANSPORT"):
            Config.validate()
        with mock.patch.object(Config, "GATEWAY_HARDWARE_ID", "gw/1"), \
                self.assertRaisesRegex(ValueError, "QUADRAPP_GATEWAY_HARDWARE_ID"):
            Config.validate()


if __name__ == "__main__":
    unittest.main()

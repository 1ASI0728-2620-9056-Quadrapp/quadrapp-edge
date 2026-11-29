"""End-to-end tests of the edge through its HTTP API, with a fake backend and clock."""
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import requests

import app as edge
from parking_sensing.application import services as sensing_services
from parking_sensing.domain.entities import SensorReading
from parking_sensing.domain.value_objects import ReadingKind
from parking_sensing.infrastructure.quadrapp_http_publisher import (
    PublishResult,
    QuadrappHttpPublisher,
    to_wire_payload,
)
from shared.infrastructure.config import Config
from shared.infrastructure.database import db

DEVICE_KEY = Config.DEVICE_API_KEY
ADMIN = {"X-API-Key": Config.ADMIN_API_KEY}
ISO_MILLIS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


class FakeClock:
    current = datetime(2026, 11, 26, 13, 0, 0, tzinfo=timezone.utc)

    @classmethod
    def now(cls):
        return cls.current

    @classmethod
    def advance(cls, seconds):
        cls.current += timedelta(seconds=seconds)


class FakePublisher:
    def __init__(self):
        self.connected = True
        self.reject = False
        self.messages = []

    def publish(self, reading):
        if not self.connected:
            return PublishResult(False, "Backend unreachable.")
        if self.reject:
            return PublishResult(False, "HTTP 422", rejected=True)
        self.messages.append(to_wire_payload(reading))
        return PublishResult(True)


class EdgeApiTest(unittest.TestCase):

    def setUp(self):
        self.publisher = FakePublisher()
        self.app = edge.create_app(publisher=self.publisher, start_workers=False, database_path=":memory:")
        self.services = self.app.extensions["quadrapp_edge"]
        self.services["readings"].clock = FakeClock
        self.client = self.app.test_client()
        seed = {
            "tenantId": Config.TENANT_ID,
            "spaceSensors": [
                {"hardwareId": "ss-01", "gatewayHardwareId": Config.GATEWAY_HARDWARE_ID},
                {"hardwareId": "ss-other", "gatewayHardwareId": "another-gateway"},
            ],
            "passSensors": [{"hardwareId": "ps-01", "gatewayHardwareId": Config.GATEWAY_HARDWARE_ID}],
        }
        result = edge.device_service.import_seed(seed, Config.TENANT_ID, Config.GATEWAY_HARDWARE_ID, DEVICE_KEY)
        self.assertEqual((result.registered, result.skipped), (2, 1))

    def post(self, body, key=DEVICE_KEY):
        return self.client.post("/api/v1/sensor-readings", json=body, headers={"X-API-Key": key})

    def drain(self):
        return self.services["publication"].drain()

    def test_space_change_confirmation_and_wire_format(self):
        first = self.post({"sensorId": "ss-01", "kind": "SPACE", "distanceCm": 40, "battery": 88, "rssi": -60})
        self.assertEqual(first.status_code, 202)
        self.assertEqual(first.json["reason"], "STATE_CHANGE")
        self.assertEqual(first.json["state"], "OCCUPIED")

        FakeClock.advance(2)
        self.assertFalse(self.post({"sensorId": "ss-01", "kind": "SPACE", "distanceCm": 41}).json["forwarded"])
        FakeClock.advance(5)
        self.assertEqual(self.post({"sensorId": "ss-01", "kind": "SPACE", "distanceCm": 42}).json["reason"],
                         "CONFIRMATION")

        self.assertEqual(self.drain().published, 2)
        message = self.publisher.messages[0]
        self.assertEqual(set(message), {"eventId", "sensorId", "kind", "state", "ts", "battery", "rssi"})
        self.assertEqual((message["sensorId"], message["kind"], message["state"]), ("ss-01", "SPACE", "OCCUPIED"))
        self.assertRegex(message["ts"], ISO_MILLIS_Z)
        self.assertLess(self.publisher.messages[0]["ts"], self.publisher.messages[1]["ts"])

    def test_pass_and_heartbeat_are_always_forwarded(self):
        self.assertTrue(self.post({"sensorId": "ps-01", "kind": "PASS", "direction": "IN"}).json["forwarded"])
        self.assertTrue(self.post({"sensorId": "ps-01", "kind": "PASS", "direction": "IN"}).json["forwarded"])
        self.assertTrue(self.post({"sensorId": "ps-01", "kind": "HEARTBEAT", "battery": 70}).json["forwarded"])
        self.drain()
        self.assertEqual([m["kind"] for m in self.publisher.messages], ["PASS", "PASS", "HEARTBEAT"])
        self.assertEqual(len({m["ts"] for m in self.publisher.messages}), 3)

    def test_gateway_heartbeat_uses_gateway_id(self):
        sensing_services.GatewayHeartbeatService(self.services["readings"], Config.GATEWAY_HARDWARE_ID).emit()
        self.drain()
        self.assertEqual(self.publisher.messages, [{
            "eventId": self.publisher.messages[0]["eventId"], "sensorId": Config.GATEWAY_HARDWARE_ID,
            "kind": "HEARTBEAT", "ts": self.publisher.messages[0]["ts"]}])

    def test_rejections(self):
        self.assertEqual(self.post({"sensorId": "ss-01", "kind": "SPACE", "state": "FREE"}, key="wrong").status_code,
                         401)
        self.assertEqual(self.post({"sensorId": "ss-other", "kind": "SPACE", "state": "FREE"}).status_code, 401)
        self.assertEqual(self.post({"sensorId": "ss-01", "kind": "PASS", "direction": "IN"}).status_code, 400)
        self.assertEqual(self.post({"sensorId": "ss-01", "kind": "SPACE"}).status_code, 400)
        self.assertEqual(self.post({"sensorId": "ss-01", "kind": "SPACE", "state": "FREE",
                                    "distanceCm": 30}).status_code, 400)
        self.assertEqual(self.post({"sensorId": "ss-01", "kind": "SPACE", "state": "PARKED"}).status_code, 400)
        self.assertEqual(self.post({"sensorId": "ps-01", "kind": "HEARTBEAT", "battery": 150}).status_code, 400)
        self.assertEqual(self.client.post("/api/v1/sensor-readings", data="[]",
                                          content_type="application/json").status_code, 400)
        self.assertEqual(self.services["publication"].status()["pending"], 0)

    def test_store_and_forward_keeps_order_while_backend_is_down(self):
        self.publisher.connected = False
        self.post({"sensorId": "ps-01", "kind": "PASS", "direction": "IN"})
        self.post({"sensorId": "ps-01", "kind": "PASS", "direction": "OUT"})
        result = self.drain()
        self.assertEqual((result.published, result.error), (0, "Backend unreachable."))
        status = self.client.get("/api/v1/outbox", headers=ADMIN).json
        self.assertEqual((status["pending"], status["backendConnected"]), (2, False))

        self.publisher.connected = True
        self.assertEqual(self.drain().published, 2)
        self.assertEqual([m["direction"] for m in self.publisher.messages], ["IN", "OUT"])
        self.assertEqual(self.client.get("/api/v1/outbox", headers=ADMIN).json["pending"], 0)

    def test_a_rejected_reading_does_not_block_the_next_ones(self):
        self.publisher.reject = True
        self.post({"sensorId": "ps-01", "kind": "PASS", "direction": "IN"})
        self.assertEqual(self.drain().error, None)
        self.publisher.reject = False
        self.post({"sensorId": "ps-01", "kind": "PASS", "direction": "OUT"})
        self.assertEqual(self.drain().published, 1)
        status = self.client.get("/api/v1/outbox", headers=ADMIN).json
        self.assertEqual((status["pending"], status["published"], status["rejected"]), (0, 1, 1))

    def test_device_registry_endpoints(self):
        self.assertEqual(self.client.get("/api/v1/devices").status_code, 401)
        created = self.client.post("/api/v1/devices", headers=ADMIN, json={
            "hardwareId": "ss-new", "deviceType": "SPACE_SENSOR", "apiKey": "node-key-123"})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.client.post("/api/v1/devices", headers=ADMIN, json={
            "hardwareId": "ss-new", "deviceType": "SPACE_SENSOR", "apiKey": "node-key-123"}).status_code, 409)
        self.assertEqual(self.post({"sensorId": "ss-new", "kind": "SPACE", "state": "FREE"},
                                   key="node-key-123").status_code, 202)

        self.client.patch("/api/v1/devices/ss-new", headers=ADMIN, json={"active": False})
        self.assertEqual(self.post({"sensorId": "ss-new", "kind": "SPACE", "state": "FREE"},
                                   key="node-key-123").status_code, 401)
        listed = self.client.get("/api/v1/devices", headers=ADMIN).json
        self.assertEqual([d["hardwareId"] for d in listed], ["ps-01", "ss-01", "ss-new"])
        self.assertNotIn("apiKey", json.dumps(listed))


class ConcurrencyTest(unittest.TestCase):
    """Nodes post at the same time while the publisher drains, on a real SQLite file."""

    def test_no_reading_is_lost_under_concurrency(self):
        folder = tempfile.mkdtemp()
        publisher = FakePublisher()
        app = edge.create_app(publisher=publisher, start_workers=False, database_path=os.path.join(folder, "edge.db"))
        sensors = [f"ps-{i}" for i in range(6)]
        try:
            for sensor in sensors:
                edge.device_service.register(sensor, "PASS_SENSOR", DEVICE_KEY, replace=True)
            statuses, posting = [], threading.Event()
            posting.set()

            def node(sensor):
                client = app.test_client()
                for _ in range(20):
                    statuses.append(client.post(
                        "/api/v1/sensor-readings", headers={"X-API-Key": DEVICE_KEY},
                        json={"sensorId": sensor, "kind": "PASS", "direction": "IN"}).status_code)

            def drain():
                while posting.is_set():
                    app.extensions["quadrapp_edge"]["publication"].drain()
                db.close()

            drainer = threading.Thread(target=drain)
            nodes = [threading.Thread(target=node, args=(sensor,)) for sensor in sensors]
            for thread in [drainer, *nodes]:
                thread.start()
            for thread in nodes:
                thread.join()
            posting.clear()
            drainer.join()
            app.extensions["quadrapp_edge"]["publication"].drain()
            self.assertEqual(statuses, [202] * 120)
            self.assertEqual(len({message["eventId"] for message in publisher.messages}), 120)
        finally:
            db.close()
            shutil.rmtree(folder, ignore_errors=True)


class FakeSession:
    """Answers one status, or fails like a closed port when it is None."""

    def __init__(self, status):
        self.status = status
        self.request = None

    def post(self, url, **request):
        if self.status is None:
            raise requests.ConnectionError("refused")
        self.request = (url, request)
        return SimpleNamespace(status_code=self.status, text="detail")


class QuadrappHttpPublisherTest(unittest.TestCase):

    def publish(self, status):
        session = FakeSession(status)
        publisher = QuadrappHttpPublisher("http://backend:8080/", "gw-1", "secret", 5, session=session)
        result = publisher.publish(SensorReading(sensor_id="ss-01", kind=ReadingKind.HEARTBEAT,
                                                 reading_at=FakeClock.now()))
        return session, publisher, result

    def test_sends_the_gateway_credential(self):
        session, publisher, result = self.publish(200)
        url, request = session.request
        self.assertEqual(url, "http://backend:8080/api/v1/gateway-readings")
        self.assertEqual(request["headers"], {"X-Gateway-Id": "gw-1", "X-Gateway-Key": "secret"})
        self.assertTrue(result.acknowledged and publisher.connected)

    def test_only_a_definitive_answer_rejects_the_reading(self):
        for status, rejected, connected in ((422, True, True), (400, True, True), (401, False, False),
                                            (404, False, True), (429, False, True), (503, False, False),
                                            (None, False, False)):
            _, publisher, result = self.publish(status)
            self.assertFalse(result.acknowledged)
            self.assertEqual((result.rejected, publisher.connected), (rejected, connected), status)


if __name__ == "__main__":
    unittest.main()

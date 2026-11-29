"""REST interface of the Parking Sensing bounded context.

The sensor nodes (the ESP32 in Wokwi) post their readings here over the local
network; this layer only handles HTTP and delegates to the application
services, which are injected by :func:`create_parking_sensing_api`.
"""
from typing import Callable

from flask import Blueprint, jsonify, request

from iam.domain.errors import DeviceNotAuthorizedError, InvalidDeviceError
from iam.interfaces.services import authenticate_device, require_admin
from parking_sensing.application.services import (
    OutboxPublicationService,
    RecordReadingCommand,
    SensorReadingApplicationService,
)
from parking_sensing.domain.errors import InvalidReadingError


def create_parking_sensing_api(readings: SensorReadingApplicationService,
                               publication: OutboxPublicationService,
                               on_reading_queued: Callable[[], None] = lambda: None) -> Blueprint:
    api = Blueprint("parking_sensing_api", __name__)

    @api.route("/api/v1/sensor-readings", methods=["POST"])
    def record_reading():
        """
        Record a reading of a sensor node
        ---
        tags: [Parking Sensing]
        description: >
          A space sensor sends either `state` or `distanceCm` (classified by the edge);
          a pass sensor sends `direction`; any sensor may send `HEARTBEAT`.
          The edge stamps the time, filters repeated space states and queues
          the reading for the Quadrapp backend.
        parameters:
          - {name: X-API-Key, in: header, required: true, type: string, description: Device key}
          - in: body
            name: body
            required: true
            schema:
              type: object
              required: [sensorId, kind]
              properties:
                sensorId: {type: string, example: demo-ss-n1-01}
                kind: {type: string, enum: [SPACE, PASS, HEARTBEAT]}
                state: {type: string, enum: [FREE, OCCUPIED]}
                distanceCm: {type: number, example: 42.5}
                direction: {type: string, enum: [IN, OUT]}
                battery: {type: integer, minimum: 0, maximum: 100, example: 87}
                rssi: {type: integer, example: -61}
        responses:
          202: {description: Accepted; `forwarded` tells whether it was queued for the backend}
          400: {description: Invalid reading}
          401: {description: Missing or invalid device credentials}
        """
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "Body must be a JSON object."}), 400
        try:
            device = authenticate_device(body.get("sensorId"))
        except (DeviceNotAuthorizedError, InvalidDeviceError):
            return jsonify({"error": "Unauthorized: invalid device credentials."}), 401
        try:
            result = readings.record(RecordReadingCommand(
                sensor_id=device.hardware_id,
                device_type=device.device_type.value,
                kind=body.get("kind"),
                state=body.get("state"),
                direction=body.get("direction"),
                distance_cm=body.get("distanceCm"),
                battery=body.get("battery"),
                rssi=body.get("rssi"),
            ))
        except InvalidReadingError as error:
            return jsonify({"error": str(error)}), 400
        if result.forwarded:
            on_reading_queued()
        return jsonify({
            "sensorId": result.sensor_id,
            "kind": result.kind.value,
            "state": result.state.value if result.state else None,
            "forwarded": result.forwarded,
            "reason": result.reason.value,
            "eventId": result.event_id,
        }), 202

    @api.route("/api/v1/outbox", methods=["GET"])
    @require_admin
    def outbox_status():
        """
        Status of the store-and-forward outbox
        ---
        tags: [Parking Sensing]
        parameters:
          - {name: X-API-Key, in: header, required: true, type: string, description: Admin key}
        responses:
          200: {description: Backend connection and pending/published/rejected counts}
          401: {description: Missing or invalid admin key}
        """
        return jsonify(publication.status()), 200

    return api

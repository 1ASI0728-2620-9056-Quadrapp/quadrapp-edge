"""REST interface of the IAM bounded context.

Exposes the device registry to the operator of the edge and the two guards
the other contexts use:

* :func:`authenticate_device`: a sensor node proves its identity with the
  ``sensorId`` of the reading plus its ``X-API-Key``.
* :func:`require_admin`: an operator proves control of the edge with
  ``EDGE_ADMIN_API_KEY`` in ``X-API-Key``.
"""
import hmac
from functools import wraps

from flask import Blueprint, jsonify, request

from iam.application.services import DeviceApplicationService
from iam.domain.entities import EdgeDevice
from iam.domain.errors import DeviceAlreadyRegisteredError, DeviceNotAuthorizedError, InvalidDeviceError
from shared.infrastructure.config import Config

iam_api = Blueprint("iam_api", __name__)

device_service = DeviceApplicationService()


def authenticate_device(hardware_id: str) -> EdgeDevice:
    """Authenticate the sensor node of the current request; raises :class:`DeviceNotAuthorizedError`."""
    return device_service.authenticate(hardware_id, request.headers.get("X-API-Key"))


def require_admin(view):
    """Decorator: the request must carry ``X-API-Key: <EDGE_ADMIN_API_KEY>``."""

    @wraps(view)
    def guarded(*args, **kwargs):
        api_key = request.headers.get("X-API-Key", "")
        if not api_key or not hmac.compare_digest(api_key, Config.ADMIN_API_KEY):
            return jsonify({"error": "Unauthorized: missing or invalid admin X-API-Key."}), 401
        return view(*args, **kwargs)

    return guarded


def _device_resource(device: EdgeDevice) -> dict:
    return {
        "hardwareId": device.hardware_id,
        "deviceType": device.device_type.value,
        "active": device.active,
        "registeredAt": device.registered_at.isoformat() if hasattr(device.registered_at, "isoformat")
        else str(device.registered_at),
    }


@iam_api.route("/api/v1/devices", methods=["GET"])
@require_admin
def list_devices():
    """
    List the sensors registered on this edge
    ---
    tags: [IAM]
    parameters:
      - {name: X-API-Key, in: header, required: true, type: string, description: Admin key}
    responses:
      200: {description: Registered sensors}
      401: {description: Missing or invalid admin key}
    """
    return jsonify([_device_resource(d) for d in device_service.list_devices()]), 200


@iam_api.route("/api/v1/devices", methods=["POST"])
@require_admin
def register_device():
    """
    Register a sensor on this edge
    ---
    tags: [IAM]
    parameters:
      - {name: X-API-Key, in: header, required: true, type: string, description: Admin key}
      - in: body
        name: body
        required: true
        schema:
          type: object
          required: [hardwareId, deviceType, apiKey]
          properties:
            hardwareId: {type: string, example: demo-ss-n1-01}
            deviceType: {type: string, enum: [SPACE_SENSOR, PASS_SENSOR]}
            apiKey: {type: string, example: dev-device-key}
    responses:
      201: {description: Registered}
      400: {description: Invalid data}
      401: {description: Missing or invalid admin key}
      409: {description: Already registered}
    """
    body = request.get_json(silent=True) or {}
    try:
        device = device_service.register(body.get("hardwareId"), body.get("deviceType"), body.get("apiKey"))
    except InvalidDeviceError as error:
        return jsonify({"error": str(error)}), 400
    except DeviceAlreadyRegisteredError as error:
        return jsonify({"error": str(error)}), 409
    return jsonify(_device_resource(device)), 201


@iam_api.route("/api/v1/devices/<hardware_id>", methods=["PATCH"])
@require_admin
def update_device(hardware_id: str):
    """
    Activate or deactivate a sensor
    ---
    tags: [IAM]
    parameters:
      - {name: X-API-Key, in: header, required: true, type: string, description: Admin key}
      - {name: hardware_id, in: path, required: true, type: string}
      - in: body
        name: body
        required: true
        schema: {type: object, required: [active], properties: {active: {type: boolean}}}
    responses:
      200: {description: Updated}
      400: {description: active is not a boolean}
      404: {description: Unknown device}
    """
    body = request.get_json(silent=True) or {}
    if not isinstance(body.get("active"), bool):
        return jsonify({"error": "active must be a boolean."}), 400
    device = device_service.set_active(hardware_id, body["active"])
    if device is None:
        return jsonify({"error": f"Device {hardware_id} is not registered."}), 404
    return jsonify(_device_resource(device)), 200


__all__ = ["iam_api", "authenticate_device", "require_admin", "device_service", "DeviceNotAuthorizedError"]

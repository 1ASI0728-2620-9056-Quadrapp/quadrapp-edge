"""Domain model of the IAM bounded context of the edge.

The edge keeps its own registry of the sensors allowed to report through it.
It mirrors the devices linked to this gateway in the Quadrapp backend
(Parking Sensing ``Device`` with types ``SPACE_SENSOR`` and ``PASS_SENSOR``):
a sensor unknown to the edge is refused on the local network, before it can
reach the backend.
"""
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from iam.domain.errors import InvalidDeviceError

MAX_HARDWARE_ID_LENGTH = 80


class DeviceType(str, Enum):
    """Kind of sensor, named as in the backend (Parking Sensing ``DeviceType``)."""

    SPACE_SENSOR = "SPACE_SENSOR"
    PASS_SENSOR = "PASS_SENSOR"


def normalize_hardware_id(value: str | None) -> str:
    """Apply the backend ``HardwareIdentifier`` rules (required, trimmed, at most 80 characters)."""
    if value is None or not str(value).strip():
        raise InvalidDeviceError("hardwareId is required.")
    value = str(value).strip()
    if len(value) > MAX_HARDWARE_ID_LENGTH:
        raise InvalidDeviceError(f"hardwareId must not exceed {MAX_HARDWARE_ID_LENGTH} characters.")
    return value


@dataclass
class EdgeDevice:
    """Aggregate root: a sensor registered on this edge.

    Attributes:
        hardware_id: Hardware id, the same one registered in the backend.
        device_type: Whether it reports space occupancy or vehicle passages.
        api_key_hash: SHA-256 of the key the sensor node presents; the key itself is never stored.
        active: An inactive device is refused without being deleted.
        registered_at: UTC time of registration on the edge.
    """

    hardware_id: str
    device_type: DeviceType
    api_key_hash: str
    active: bool
    registered_at: datetime

    def __post_init__(self):
        self.hardware_id = normalize_hardware_id(self.hardware_id)
        if not isinstance(self.device_type, DeviceType):
            try:
                self.device_type = DeviceType(self.device_type)
            except ValueError as error:
                allowed = ", ".join(t.value for t in DeviceType)
                raise InvalidDeviceError(f"deviceType must be one of {allowed}.") from error

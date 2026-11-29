"""Repository of the IAM bounded context: maps :class:`EdgeDevice` to its Peewee model."""
from iam.domain.entities import DeviceType, EdgeDevice
from iam.infrastructure.models import EdgeDeviceModel


class EdgeDeviceRepository:

    @staticmethod
    def _to_entity(model: EdgeDeviceModel) -> EdgeDevice:
        return EdgeDevice(
            hardware_id=model.hardware_id,
            device_type=DeviceType(model.device_type),
            api_key_hash=model.api_key_hash,
            active=model.active,
            registered_at=model.registered_at,
        )

    def find_by_hardware_id(self, hardware_id: str) -> EdgeDevice | None:
        model = EdgeDeviceModel.get_or_none(EdgeDeviceModel.hardware_id == hardware_id)
        return self._to_entity(model) if model else None

    def find_all(self) -> list[EdgeDevice]:
        return [self._to_entity(m) for m in EdgeDeviceModel.select().order_by(EdgeDeviceModel.hardware_id)]

    def save(self, device: EdgeDevice) -> EdgeDevice:
        """Insert or update the device (the hardware id is the key)."""
        EdgeDeviceModel.insert(
            hardware_id=device.hardware_id,
            device_type=device.device_type.value,
            api_key_hash=device.api_key_hash,
            active=device.active,
            registered_at=device.registered_at,
        ).on_conflict_replace().execute()
        return device

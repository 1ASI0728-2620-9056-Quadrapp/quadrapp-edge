"""Application services of the IAM bounded context.

Orchestrates the device-registry use cases; the rules live in the domain
(:class:`EdgeDevice`, :class:`DeviceCredentialService`).
"""
from dataclasses import dataclass

from iam.domain.entities import DeviceType, EdgeDevice, normalize_hardware_id
from iam.domain.errors import DeviceAlreadyRegisteredError, DeviceNotAuthorizedError, InvalidDeviceError
from iam.domain.services import DeviceCredentialService
from iam.infrastructure.repositories import EdgeDeviceRepository
from shared.infrastructure.clock import SystemClock


@dataclass(frozen=True)
class SeedImportResult:
    registered: int
    skipped: int


class DeviceApplicationService:

    def __init__(self, repository: EdgeDeviceRepository | None = None, clock=SystemClock):
        self.repository = repository or EdgeDeviceRepository()
        self.credentials = DeviceCredentialService()
        self.clock = clock

    def register(self, hardware_id: str, device_type: str, api_key: str, *, replace: bool = False) -> EdgeDevice:
        """Register a sensor on the edge. With ``replace`` an existing one gets the new data."""
        if not api_key or len(api_key) < 8:
            raise InvalidDeviceError("apiKey must have at least 8 characters.")
        hardware_id = normalize_hardware_id(hardware_id)
        if not replace and self.repository.find_by_hardware_id(hardware_id) is not None:
            raise DeviceAlreadyRegisteredError(f"Device {hardware_id} is already registered.")
        device = EdgeDevice(
            hardware_id=hardware_id,
            device_type=device_type,
            api_key_hash=self.credentials.hash_api_key(api_key),
            active=True,
            registered_at=self.clock.now(),
        )
        return self.repository.save(device)

    def set_active(self, hardware_id: str, active: bool) -> EdgeDevice | None:
        device = self.repository.find_by_hardware_id(hardware_id)
        if device is None:
            return None
        device.active = active
        return self.repository.save(device)

    def authenticate(self, hardware_id: str, api_key: str | None) -> EdgeDevice:
        """Return the device that owns these credentials, or raise :class:`DeviceNotAuthorizedError`."""
        device = self.repository.find_by_hardware_id(normalize_hardware_id(hardware_id))
        if not self.credentials.is_authenticated(device, api_key):
            raise DeviceNotAuthorizedError("Invalid device credentials.")
        return device

    def list_devices(self) -> list[EdgeDevice]:
        return self.repository.find_all()

    def import_seed(self, seed: dict, tenant_id: int, gateway_hardware_id: str, api_key: str) -> SeedImportResult:
        """Register the sensors of ``backend/tools/out/seed-output.json`` linked to this gateway.

        The backend rejects a reading of a sensor linked to another gateway, so
        only the sensors whose ``gatewayHardwareId`` is this gateway are imported.
        Existing devices are updated (the import can run again).
        """
        if seed.get("tenantId") != tenant_id:
            raise InvalidDeviceError(
                f"The seed belongs to tenant {seed.get('tenantId')}, but QUADRAPP_TENANT_ID is {tenant_id}.")
        groups = (("spaceSensors", DeviceType.SPACE_SENSOR), ("passSensors", DeviceType.PASS_SENSOR))
        registered = skipped = 0
        for key, device_type in groups:
            for sensor in seed.get(key, []):
                if sensor.get("gatewayHardwareId") != gateway_hardware_id:
                    skipped += 1
                    continue
                self.register(sensor["hardwareId"], device_type.value, api_key, replace=True)
                registered += 1
        return SeedImportResult(registered=registered, skipped=skipped)

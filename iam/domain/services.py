"""Domain services of the IAM bounded context."""
import hashlib
import hmac

from iam.domain.entities import EdgeDevice


class DeviceCredentialService:
    """Hashes and verifies the API keys of the sensor nodes."""

    @staticmethod
    def hash_api_key(api_key: str) -> str:
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()

    @classmethod
    def is_authenticated(cls, device: EdgeDevice | None, api_key: str | None) -> bool:
        """True when the device exists, is active and the key matches (constant-time comparison)."""
        if device is None or not device.active or not api_key:
            return False
        return hmac.compare_digest(device.api_key_hash, cls.hash_api_key(api_key))

"""Domain errors of the IAM bounded context."""


class DeviceNotAuthorizedError(Exception):
    """The credentials do not match an active registered device (answered with 401)."""


class InvalidDeviceError(ValueError):
    """The device data breaks a rule of the registry (answered with 400)."""


class DeviceAlreadyRegisteredError(Exception):
    """A device with the same hardware id already exists (answered with 409)."""

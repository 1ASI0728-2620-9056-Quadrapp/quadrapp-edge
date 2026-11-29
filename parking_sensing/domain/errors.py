"""Domain errors of the Parking Sensing bounded context."""


class InvalidReadingError(ValueError):
    """The reading breaks a rule of the gateway contract (answered with 400)."""

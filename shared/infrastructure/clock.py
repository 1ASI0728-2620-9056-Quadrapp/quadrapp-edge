"""Time source of the edge, injectable so domain rules can be tested deterministically."""
from datetime import datetime, timezone


class SystemClock:
    """Current UTC time. The backend orders readings by this time, so it must be real UTC."""

    @staticmethod
    def now() -> datetime:
        return datetime.now(timezone.utc)

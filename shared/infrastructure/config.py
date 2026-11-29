"""Configuration of the Quadrapp Edge Gateway.

Every value is read once from the environment (or from a ``.env`` file in the
working directory) with development-friendly defaults, so a change requires a
restart: the configuration of a gateway is fixed when it is provisioned.

Three credentials exist and must never be confused:

* ``EDGE_DEVICE_API_KEY``: the key a sensor node (the ESP32 in Wokwi) presents
  to **this** edge on the local network. It never leaves the edge.
* ``EDGE_ADMIN_API_KEY``: the key an operator uses for the management endpoints
  of the edge (device registry, outbox status).
* ``QUADRAPP_GATEWAY_KEY``: the key this gateway presents to the Quadrapp
  backend, issued by ``POST /api/v1/devices/{id}/gateway-keys``.
"""
import os
from pathlib import Path
from urllib.parse import urlparse


def _load_dotenv(path: Path) -> None:
    """Load ``KEY=value`` lines of ``path`` into the environment without overriding it."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def save_dotenv_value(path: Path, name: str, value: str) -> None:
    """Set ``name=value`` in ``path``, keeping its other lines."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    kept = [line for line in lines if line.split("=", 1)[0].strip() != name]
    path.write_text("\n".join([*kept, f"{name}={value}"]) + "\n", encoding="utf-8")


_load_dotenv(Path.cwd() / ".env")


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else value.strip()


def _env_int(name: str, default: int) -> int:
    return int(_env(name, str(default)))


def _env_float(name: str, default: float) -> float:
    return float(_env(name, str(default)))


def _env_bool(name: str, default: bool) -> bool:
    return _env(name, "true" if default else "false").lower() in ("true", "1", "yes")


class Config:
    """Static configuration namespace of the edge gateway."""

    # --- Gateway identity in Quadrapp ----------------------------------------
    #: Institution (tenant) id of the gateway; it must match the seed.
    TENANT_ID = _env_int("QUADRAPP_TENANT_ID", 1)
    #: Hardware id of the gateway as registered in the backend (type GATEWAY).
    GATEWAY_HARDWARE_ID = _env("QUADRAPP_GATEWAY_HARDWARE_ID", "demo-gw-01")

    # --- Quadrapp backend ------------------------------------------------------
    API_URL = _env("QUADRAPP_API_URL", "http://localhost:8080")
    GATEWAY_KEY = os.environ.get("QUADRAPP_GATEWAY_KEY", "").strip()
    #: Seconds to wait for the backend to answer one reading.
    API_TIMEOUT_S = _env_float("QUADRAPP_API_TIMEOUT_S", 5.0)

    # --- Store-and-forward outbox ---------------------------------------------
    PUBLISH_ENABLED = _env_bool("EDGE_PUBLISH_ENABLED", True)
    #: Seconds between two drains of the outbox while it is empty.
    PUBLISH_INTERVAL_S = _env_float("EDGE_PUBLISH_INTERVAL_S", 0.5)
    #: Upper bound on readings read from the outbox per drain.
    PUBLISH_BATCH_SIZE = _env_int("EDGE_PUBLISH_BATCH_SIZE", 100)
    #: Longest pause between two attempts while the backend is unreachable.
    PUBLISH_MAX_BACKOFF_S = _env_float("EDGE_PUBLISH_MAX_BACKOFF_S", 30.0)
    #: Hours a published reading is kept in the outbox before it is purged.
    OUTBOX_RETENTION_HOURS = _env_int("EDGE_OUTBOX_RETENTION_HOURS", 24)

    # --- Edge detection rules -------------------------------------------------
    #: An ultrasonic space sensor reading at or below this distance means a car is present.
    OCCUPIED_DISTANCE_CM = _env_float("EDGE_OCCUPIED_DISTANCE_CM", 100.0)
    #: Extra distance a car must clear before the space reads FREE again (avoids flicker).
    DISTANCE_HYSTERESIS_CM = _env_float("EDGE_DISTANCE_HYSTERESIS_CM", 10.0)
    #: Seconds after a state change when the next equal reading is forwarded as its
    #: confirmation. Must exceed the parking lot's minimum detection time
    #: (occupiedDebounceS / freedDebounceS, 5 s in the demo seed).
    CONFIRMATION_DELAY_S = _env_float("EDGE_CONFIRMATION_DELAY_S", 6.0)
    #: Seconds after which an unchanged space state is forwarded again, so the backend
    #: keeps seeing the sensor alive even if the node sends no heartbeat.
    STATE_REFRESH_INTERVAL_S = _env_float("EDGE_STATE_REFRESH_INTERVAL_S", 120.0)
    #: Seconds between the heartbeats the gateway publishes for itself.
    GATEWAY_HEARTBEAT_INTERVAL_S = _env_float("EDGE_GATEWAY_HEARTBEAT_INTERVAL_S", 60.0)

    # --- Local API --------------------------------------------------------------
    HOST = _env("EDGE_HOST", "0.0.0.0")
    PORT = _env_int("EDGE_PORT", 5001)
    DATABASE_PATH = _env("EDGE_DATABASE_PATH", "quadrapp_edge.db")
    DEVICE_API_KEY = _env("EDGE_DEVICE_API_KEY", "dev-device-key")
    ADMIN_API_KEY = _env("EDGE_ADMIN_API_KEY", "dev-admin-key")

    @classmethod
    def validate(cls) -> None:
        """Fail fast on a configuration the backend would reject."""
        if cls.TENANT_ID <= 0:
            raise ValueError("QUADRAPP_TENANT_ID must be a positive integer.")
        if not cls.GATEWAY_HARDWARE_ID:
            raise ValueError("QUADRAPP_GATEWAY_HARDWARE_ID is required.")
        url = urlparse(cls.API_URL)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError(f"QUADRAPP_API_URL must be http://host:port or https://host, got {cls.API_URL!r}.")
        if cls.CONFIRMATION_DELAY_S <= 0 or cls.STATE_REFRESH_INTERVAL_S <= cls.CONFIRMATION_DELAY_S:
            raise ValueError("EDGE_STATE_REFRESH_INTERVAL_S must be greater than EDGE_CONFIRMATION_DELAY_S > 0.")

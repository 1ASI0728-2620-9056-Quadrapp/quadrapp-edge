"""Entry point of the Quadrapp Edge Gateway.

Composition root: builds the bounded-context services, registers their
Blueprints, and starts the background workers (outbox publisher, gateway
heartbeat, outbox purge) that connect the edge to the Quadrapp backend.

Usage::

    python app.py                                        # run the edge on EDGE_PORT
    gunicorn -w 1 --threads 8 -b 0.0.0.0:5000 'app:create_running_app()'   # as in the Dockerfile
    flask --app app import-seed ../backend/tools/out/seed-output.json
    flask --app app register-device demo-ss-n1-01 SPACE_SENSOR
"""
import json
import logging
from pathlib import Path

import click
from flasgger import Swagger
from flask import Flask

from iam.domain.errors import InvalidDeviceError
from iam.interfaces.services import device_service, iam_api
from parking_sensing.application.services import (
    GatewayHeartbeatService,
    OutboxPublicationService,
    SensorReadingApplicationService,
)
from parking_sensing.domain.services import SpaceDetectionPolicy
from parking_sensing.infrastructure.quadrapp_http_publisher import QuadrappHttpPublisher
from parking_sensing.infrastructure.quadrapp_mqtt_publisher import QuadrappMqttPublisher
from parking_sensing.interfaces.services import create_parking_sensing_api
from shared.infrastructure.config import Config, save_dotenv_value
from shared.infrastructure.database import db, init_db
from shared.infrastructure.workers import PeriodicWorker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s")
logger = logging.getLogger("quadrapp.edge")


def create_publisher() -> QuadrappMqttPublisher | QuadrappHttpPublisher:
    """The publisher of EDGE_TRANSPORT; it opens no connection until the first reading."""
    if Config.TRANSPORT == "http":
        return QuadrappHttpPublisher(Config.API_URL, Config.GATEWAY_HARDWARE_ID, Config.GATEWAY_KEY,
                                     Config.API_TIMEOUT_S)
    return QuadrappMqttPublisher(Config.MQTT_HOST, Config.MQTT_PORT, Config.TENANT_ID, Config.GATEWAY_HARDWARE_ID,
                                 Config.MQTT_USERNAME, Config.MQTT_PASSWORD, Config.MQTT_TLS, Config.MQTT_TIMEOUT_S)


def publish_target(publisher) -> str | None:
    return getattr(publisher, "target", None) if publisher is not None else None


class OutboxPublisherTask:
    """Drains the outbox; doubles the pause after each failure, up to the configured maximum."""

    def __init__(self, publication: OutboxPublicationService):
        self.publication = publication
        self.backoff_s = Config.PUBLISH_INTERVAL_S

    def __call__(self) -> float:
        result = self.publication.drain()
        if result.published:
            logger.info("Published %d reading(s) to %s", result.published,
                        publish_target(self.publication.publisher))
        if result.error is None:
            self.backoff_s = Config.PUBLISH_INTERVAL_S
            return Config.PUBLISH_INTERVAL_S
        logger.warning("Outbox paused (%s); retrying in %.1fs", result.error, self.backoff_s)
        delay = self.backoff_s
        self.backoff_s = min(self.backoff_s * 2, Config.PUBLISH_MAX_BACKOFF_S)
        return delay


def at_regular_interval(task):
    """Drops the result of ``task``: a ``PeriodicWorker`` would read it as the seconds to wait."""
    def run() -> None:
        task()
    return run


def create_app(publisher=None, start_workers: bool = True, database_path: str | None = None) -> Flask:
    Config.validate()
    init_db(database_path or Config.DATABASE_PATH)

    readings = SensorReadingApplicationService(
        detection_policy=SpaceDetectionPolicy(Config.OCCUPIED_DISTANCE_CM, Config.DISTANCE_HYSTERESIS_CM),
        confirmation_delay_s=Config.CONFIRMATION_DELAY_S,
        refresh_interval_s=Config.STATE_REFRESH_INTERVAL_S,
    )
    heartbeat = GatewayHeartbeatService(readings, Config.GATEWAY_HARDWARE_ID)
    if publisher is None and Config.PUBLISH_ENABLED:
        publisher = create_publisher()
    publication = OutboxPublicationService(publisher, Config.PUBLISH_BATCH_SIZE, Config.OUTBOX_RETENTION_HOURS)

    workers: list[PeriodicWorker] = []
    if start_workers and publisher is not None:
        workers = [
            PeriodicWorker("outbox-publisher", Config.PUBLISH_INTERVAL_S, OutboxPublisherTask(publication)),
            PeriodicWorker("gateway-heartbeat", Config.GATEWAY_HEARTBEAT_INTERVAL_S, at_regular_interval(heartbeat.emit)),
            PeriodicWorker("outbox-purge", 3600, at_regular_interval(publication.purge)),
        ]
    on_reading_queued = workers[0].wake if workers else (lambda: None)

    app = Flask(__name__)
    app.config["SWAGGER"] = {"title": "Quadrapp Edge Gateway API", "uiversion": 3}
    Swagger(app)
    app.register_blueprint(iam_api)
    app.register_blueprint(create_parking_sensing_api(readings, publication, on_reading_queued))
    app.extensions["quadrapp_edge"] = {"readings": readings, "publication": publication, "workers": workers}

    if (database_path or Config.DATABASE_PATH) != ":memory:":
        @app.teardown_appcontext
        def close_connection(_error):
            # Each request thread opens its own connection on first use.
            if not db.is_closed():
                db.close()

    @app.route("/health", methods=["GET"])
    def health():
        """
        Edge health
        ---
        tags: [Edge]
        responses:
          200: {description: The edge is running}
        """
        return {
            "status": "ok",
            "gateway": Config.GATEWAY_HARDWARE_ID,
            "transport": Config.TRANSPORT,
            "backend": publish_target(publisher),
            "publishEnabled": publisher is not None,
            "backendConnected": bool(getattr(publisher, "connected", False)),
        }, 200

    @app.cli.command("import-seed")
    @click.argument("seed_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--api-key", default=None, help="Key the sensor nodes will use (default EDGE_DEVICE_API_KEY).")
    def import_seed(seed_file: Path, api_key: str | None):
        """Register the sensors of backend/tools/out/seed-output.json linked to this gateway."""
        seed = json.loads(seed_file.read_text(encoding="utf-8"))
        try:
            result = device_service.import_seed(seed, Config.TENANT_ID, Config.GATEWAY_HARDWARE_ID,
                                                api_key or Config.DEVICE_API_KEY)
        except InvalidDeviceError as error:
            raise click.ClickException(str(error)) from error
        gateway_key = next((gateway.get("gatewayKey") for gateway in seed.get("gateways", [])
                            if gateway.get("hardwareId") == Config.GATEWAY_HARDWARE_ID), None)
        if gateway_key:
            save_dotenv_value(Path.cwd() / ".env", "QUADRAPP_GATEWAY_KEY", gateway_key)
            click.echo("Saved the gateway key in .env.")
        click.echo(f"Registered {result.registered} sensor(s) of gateway {Config.GATEWAY_HARDWARE_ID}; "
                   f"skipped {result.skipped} of other gateways.")

    @app.cli.command("register-device")
    @click.argument("hardware_id")
    @click.argument("device_type", type=click.Choice(["SPACE_SENSOR", "PASS_SENSOR"]))
    @click.option("--api-key", default=None, help="Key the sensor node will use (default EDGE_DEVICE_API_KEY).")
    def register_device(hardware_id: str, device_type: str, api_key: str | None):
        """Register (or replace) one sensor on this edge."""
        try:
            device = device_service.register(hardware_id, device_type, api_key or Config.DEVICE_API_KEY,
                                             replace=True)
        except InvalidDeviceError as error:
            raise click.ClickException(str(error)) from error
        click.echo(f"Registered {device.hardware_id} ({device.device_type.value}).")

    return app


def start(app: Flask) -> None:
    edge = app.extensions["quadrapp_edge"]
    if Config.PUBLISH_ENABLED and Config.TRANSPORT == "http" and not Config.GATEWAY_KEY:
        logger.warning("QUADRAPP_GATEWAY_KEY is empty: the backend will refuse the readings. "
                       "Run 'flask --app app import-seed <seed-output.json>' first.")
    if Config.PUBLISH_ENABLED and Config.TRANSPORT == "mqtt" and not Config.MQTT_PASSWORD:
        logger.warning("QUADRAPP_MQTT_PASSWORD is empty: a broker without anonymous access will refuse "
                       "the gateway. Create its credential with deploy/scripts/add-gateway.sh of the backend.")
    for worker in edge["workers"]:
        worker.start()
    publisher = edge["publication"].publisher
    logger.info("Edge gateway %s (tenant %s) ready; publishing over %s to %s: %s", Config.GATEWAY_HARDWARE_ID,
                Config.TENANT_ID, Config.TRANSPORT, publish_target(publisher),
                "ENABLED" if publisher else "DISABLED")


def create_running_app() -> Flask:
    """WSGI entry point (gunicorn): the app with its background workers started.

    Run it with a single worker process, or each process would publish the outbox.
    """
    app = create_app()
    start(app)
    return app


if __name__ == "__main__":
    edge_app = create_app()
    start(edge_app)
    # threaded: the sensor nodes post concurrently; no reloader, it would start the workers twice.
    edge_app.run(host=Config.HOST, port=Config.PORT, threaded=True, use_reloader=False)

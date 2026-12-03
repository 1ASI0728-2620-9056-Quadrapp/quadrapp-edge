# Quadrapp Edge Gateway

IoT **edge** of Quadrapp. It is the campus gateway: the sensor nodes (ESP32 in
Wokwi) post their readings to it over the local network, it applies the edge
rules, keeps them in a local outbox, and publishes them to the MQTT broker of the
Quadrapp backend in the exact format it reads (`SensorReadingTranslator`).

```
ESP32 sensor node  --HTTP POST-->  Edge Gateway  --MQTT 5, TLS 8883, QoS 1-->  Mosquitto  -->  Backend (Parking Sensing)
(ultrasonic, IR)     local LAN     (this project)  quadrapp/<tenantId>/<gatewayId>/readings
```

`EDGE_TRANSPORT=http` posts to `/api/v1/gateway-readings` of the backend instead (same payload).

It replaces `backend/tools/simulator/simulator.py` as the source of readings:
the simulator invents a whole day, the edge forwards what real (or Wokwi)
sensors measure.

## What the edge does

| Rule | Why |
| --- | --- |
| Authenticates every sensor node (`sensorId` + `X-API-Key`) against its local registry | Unknown sensors never reach the backend |
| Turns the ultrasonic distance into `FREE` / `OCCUPIED` (threshold + hysteresis) | The node stays simple; a car parked right at the threshold does not flicker |
| Forwards a space reading only on a **change**, its **confirmation** (`EDGE_CONFIRMATION_DELAY_S` later) and a **refresh** every `EDGE_STATE_REFRESH_INTERVAL_S` | The backend confirms a change only with a further equal reading after the lot's minimum detection time; everything else is suppressed, so a node can sample every second |
| Forwards every `PASS` (IN / OUT) and `HEARTBEAT` | Each passage counts; heartbeats carry the battery and keep the device alive (US08, TS10) |
| Stamps each reading with UTC time, strictly increasing per sensor, and a new UUID `eventId` | The backend drops readings older than the last one of the device and deduplicates by `eventId` |
| Publishes its own `HEARTBEAT` (`sensorId` = gateway id) every `EDGE_GATEWAY_HEARTBEAT_INTERVAL_S` | Gateway health in the backend |
| **Store-and-forward**: writes to SQLite before any network call, sends in order and waits for the broker's PUBACK (or the HTTP answer); with the broker down it backs off (up to 30 s) and resumes on its own | No reading is lost or reordered while the Internet link is down (TS13) |

## Architecture

DDD layered, with the bounded-context names of the backend:

```
edge/
├── app.py                      composition root, CLI commands, background workers
├── iam/                        registry of the sensors allowed on this edge
│   ├── domain/                 EdgeDevice, DeviceType, DeviceCredentialService (SHA-256 key hash)
│   ├── application/            DeviceApplicationService (register, authenticate, import seed)
│   ├── infrastructure/         Peewee model + repository (table edge_devices)
│   └── interfaces/             /api/v1/devices, authentication guards
├── parking_sensing/            readings: edge rules, outbox, publication
│   ├── domain/                 SensorReading, SensorFeed, SpaceDetectionPolicy, value objects
│   ├── application/            SensorReadingApplicationService, OutboxPublicationService, GatewayHeartbeatService
│   ├── infrastructure/         Peewee models + repositories, ACL of the backend contract:
│   │                           quadrapp_wire_format.py (payload), quadrapp_mqtt_publisher.py, quadrapp_http_publisher.py
│   └── interfaces/             /api/v1/sensor-readings, /api/v1/outbox
├── shared/infrastructure/      configuration, SQLite, clock, periodic workers
├── tools/node_emulator.py      emulates an ESP32 node over HTTP (no Wokwi needed)
└── tests/                      unittest, no backend needed
```

`parking_sensing/infrastructure/quadrapp_wire_format.py` is the only file that knows the
backend payload, and the two publishers the only ones that know a transport; the domain never
sees MQTT or HTTP.

**MQTT contract** (broker of `quadrapp-backend/deploy`): MQTT 5 over TLS on 8883, checked against
the system CA certificates; username and client id `gw-<tenantId>-<gatewayId>` with the password
that `deploy/scripts/add-gateway.sh <tenantId> <gatewayId>` prints once; topic
`quadrapp/<tenantId>/<gatewayId>/readings` (the only one the broker ACL lets the gateway
publish to; the backend takes the institution and gateway from it); QoS 1, not retained; one
JSON object per message:

```json
{"eventId":"ffa1654e-aa74-4120-8009-0aec133f7652","sensorId":"demo-ss-n1-01","kind":"SPACE","ts":"2026-12-03T08:57:58.621Z","state":"OCCUPIED","battery":88,"rssi":-61}
```

A reading leaves the outbox only on a successful PUBACK. A PUBACK that refuses it
(`Not authorized`: topic outside the ACL; `No matching subscribers`: the backend has never
subscribed, so the broker would drop it) keeps it in the outbox and pauses the publisher like an
outage. A duplicate (PUBACK lost with the connection) is dropped by the backend by `eventId`.

## Getting started (Windows, no Docker)

Requirements: Python 3.11+, and the backend running on your local PostgreSQL (see `backend/README.md`).
Against a local backend without a broker, set `EDGE_TRANSPORT=http` in `.env`; against the
deployed broker, set the `QUADRAPP_MQTT_*` variables (see [Configuration](#configuration)).

```bash
# 1. Edge (from edge/), in CLion, PyCharm, VS Code or any terminal
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env             # adjust QUADRAPP_TENANT_ID / QUADRAPP_GATEWAY_HARDWARE_ID to the seed output

# 2. Once: register the sensors and save the gateway key in .env
flask --app app import-seed ../backend/tools/out/seed-output.json

# 3. Run
python app.py                      # http://127.0.0.1:5001, Swagger UI at /apidocs

# 4. A sensor node (until the Wokwi ESP32 exists), in another terminal
python tools/node_emulator.py
```

The spaces then change in the app and in `GET /api/v1/parking-lots/{id}/space-statuses`.
`GET /health` of the edge tells whether the backend (broker or API) accepts its readings.

## Running as a service (Docker, next to the broker)

```bash
docker build -t quadrapp-edge .
docker run -d --name quadrapp-edge --restart unless-stopped -p 5001:5000 -v edge_data:/data \
  -e QUADRAPP_TENANT_ID=1 -e QUADRAPP_GATEWAY_HARDWARE_ID=demo-gw-01 \
  -e QUADRAPP_MQTT_HOST=mqtt.example.org -e QUADRAPP_MQTT_PASSWORD=<from add-gateway.sh> \
  -e EDGE_DEVICE_API_KEY=<node key> -e EDGE_ADMIN_API_KEY=<admin key> quadrapp-edge
```

The image runs gunicorn with one worker process (it owns the background publisher) on
`0.0.0.0:5000`; the SQLite outbox and device registry live in the `/data` volume, and the
container healthcheck calls `GET /health`. Register the sensors with
`docker exec quadrapp-edge flask --app app register-device <hardwareId> SPACE_SENSOR --api-key <node key>`.

Without the seed, an administrator registers the gateway and its sensors in the backend
(`POST /api/v1/devices`), issues the key (`POST /api/v1/devices/{gatewayId}/gateway-keys`, shown
once) and puts it in `QUADRAPP_GATEWAY_KEY`; each sensor is added here with
`flask --app app register-device`.

## Sensor node contract (for the embedded application)

`POST /api/v1/sensor-readings` · headers `Content-Type: application/json`, `X-API-Key: <EDGE_DEVICE_API_KEY>`

```jsonc
{"sensorId": "demo-ss-n1-01", "kind": "SPACE", "distanceCm": 42.5, "rssi": -61}  // ultrasonic (HC-SR04)
{"sensorId": "demo-ss-n1-02", "kind": "SPACE", "state": "OCCUPIED"}             // sensor that decides itself (IR, magnetic)
{"sensorId": "demo-ps-01",    "kind": "PASS",  "direction": "IN"}               // access sensor, IN or OUT
{"sensorId": "demo-ss-n1-01", "kind": "HEARTBEAT", "battery": 87}                // every ~60 s
```

`202 Accepted`:

```json
{"sensorId": "demo-ss-n1-01", "kind": "SPACE", "state": "OCCUPIED", "forwarded": true, "reason": "STATE_CHANGE", "eventId": "8f0d5c0e-..."}
```

`reason`: `STATE_CHANGE`, `CONFIRMATION`, `REFRESH`, `PASSAGE`, `HEARTBEAT` or `UNCHANGED`
(`forwarded: false`). Errors: `400` invalid reading (message names the field), `401` unknown,
inactive or wrong key. `battery` is 0-100, `rssi` an integer, `distanceCm` 2-400 (HC-SR04 range).
The node does **not** send a time or an id: the edge stamps both.

The node should sample every 1-2 s: the confirmation of a change is the first sample after
`EDGE_CONFIRMATION_DELAY_S`, and the edge never invents one from silence.

**Wokwi networking.** A Wokwi ESP32 cannot reach `localhost` of your PC. Use Wokwi for VS Code with
the Wokwi IoT Gateway and the URL `http://host.wokwi.internal:5001/api/v1/sensor-readings`, or expose
the edge on a public URL (deployment or a tunnel) for the browser simulator.

## Management API (header `X-API-Key: <EDGE_ADMIN_API_KEY>`)

| Endpoint | Purpose |
| --- | --- |
| `GET /api/v1/devices` | Sensors registered on the edge (keys are never returned) |
| `POST /api/v1/devices` | Register one: `{"hardwareId", "deviceType": "SPACE_SENSOR" \| "PASS_SENSOR", "apiKey"}` |
| `PATCH /api/v1/devices/{hardwareId}` | `{"active": false}` refuses its readings |
| `GET /api/v1/outbox` | Backend connection, pending / published / rejected readings, oldest pending and last error |
| `GET /health` | No key; gateway and backend connection |

CLI: `flask --app app import-seed <seed-output.json>` and
`flask --app app register-device <hardwareId> SPACE_SENSOR|PASS_SENSOR [--api-key ...]`.
A sensor must also exist in the backend, linked to this gateway; otherwise the backend rejects
its readings (`sensing.rejected_readings`).

## Configuration

All variables are in [`.env.example`](.env.example); a `.env` in the working directory is loaded
at start (real environment variables win).

| Variable | Default | Meaning |
| --- | --- | --- |
| `QUADRAPP_TENANT_ID` | `1` | Institution id of the gateway |
| `QUADRAPP_GATEWAY_HARDWARE_ID` | `demo-gw-01` | Gateway hardware id in the backend (with `mqtt`: 1-64 letters, digits, `-`, `_`) |
| `EDGE_TRANSPORT` | `mqtt` | `mqtt` (backend broker) or `http` (backend REST API) |
| `QUADRAPP_MQTT_HOST` | `localhost` | Broker host (`MQTT_DOMAIN` of the backend deployment) |
| `QUADRAPP_MQTT_PORT` | `8883` | Broker port (`MQTTS_PORT` of the backend deployment) |
| `QUADRAPP_MQTT_USERNAME` | `gw-<tenantId>-<gatewayId>` | Broker username; also the client id is always `gw-<tenantId>-<gatewayId>` |
| `QUADRAPP_MQTT_PASSWORD` | empty | Password printed by `deploy/scripts/add-gateway.sh`; required by the deployed broker |
| `QUADRAPP_MQTT_TLS` | `true` | TLS with the system CA certificates; `false` only for a local plain broker |
| `QUADRAPP_MQTT_TIMEOUT_S` | `5` | Wait for the PUBACK of one reading |
| `QUADRAPP_API_URL` | `http://localhost:8080` | Backend (`https://` when deployed); `http` transport |
| `QUADRAPP_GATEWAY_KEY` | empty | Key of the gateway; required to publish over `http` |
| `QUADRAPP_API_TIMEOUT_S` | `5` | Wait for the answer of the backend; `http` transport |
| `EDGE_PUBLISH_ENABLED` | `true` | `false` keeps everything in the outbox |
| `EDGE_PUBLISH_MAX_BACKOFF_S` | `30` | Longest pause while the broker or backend is down |
| `EDGE_OUTBOX_RETENTION_HOURS` | `24` | Published readings kept locally |
| `EDGE_OCCUPIED_DISTANCE_CM`, `EDGE_DISTANCE_HYSTERESIS_CM` | `100`, `10` | Ultrasonic classification |
| `EDGE_CONFIRMATION_DELAY_S` | `6` | Must exceed the lot's `occupiedDebounceS` / `freedDebounceS` (5 in the seed) |
| `EDGE_STATE_REFRESH_INTERVAL_S` | `120` | Must stay below the lot's stale time (600 s in the seed) |
| `EDGE_GATEWAY_HEARTBEAT_INTERVAL_S` | `60` | Gateway heartbeat |
| `EDGE_DEVICE_API_KEY`, `EDGE_ADMIN_API_KEY` | `dev-device-key`, `dev-admin-key` | Change outside development |
| `EDGE_HOST`, `EDGE_PORT`, `EDGE_DATABASE_PATH` | `0.0.0.0`, `5001`, `quadrapp_edge.db` | Local API and SQLite file (`python app.py`; the Docker image listens on 5000 and uses `/data/quadrapp_edge.db`) |

## Tests

```bash
python -m unittest discover -s tests -t . -v
```

They need no backend and no broker: the publisher (or the paho client) is replaced by a fake and
the clock is fixed.

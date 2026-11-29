# Quadrapp Edge Gateway

IoT **edge** of Quadrapp. It is the campus gateway: the sensor nodes (ESP32 in
Wokwi) post their readings to it over the local network, it applies the edge
rules, keeps them in a local outbox, and sends them to the Quadrapp backend in
the exact format it reads (`SensorReadingTranslator`). No broker and no Docker.

```
ESP32 sensor node  --HTTP POST-->  Edge Gateway  --HTTP POST-->  Backend (Parking Sensing)
(ultrasonic, IR)     local LAN     (this project)                /api/v1/gateway-readings
```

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
| **Store-and-forward**: writes to SQLite before any network call, sends in order and waits for the answer; with the backend down it backs off (up to 30 s) and resumes on its own | No reading is lost or reordered while the Internet link is down (TS13) |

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
│   ├── infrastructure/         Peewee models + repositories, quadrapp_http_publisher.py (ACL: backend contract)
│   └── interfaces/             /api/v1/sensor-readings, /api/v1/outbox
├── shared/infrastructure/      configuration, SQLite, clock, periodic workers
├── tools/node_emulator.py      emulates an ESP32 node over HTTP (no Wokwi needed)
└── tests/                      unittest, no backend needed
```

`parking_sensing/infrastructure/quadrapp_http_publisher.py` is the only file
that knows the backend wire format; the domain never sees HTTP.

## Getting started (Windows, no Docker)

Requirements: Python 3.11+, and the backend running on your local PostgreSQL (see `backend/README.md`).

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
`GET /health` of the edge tells whether the backend accepts its readings.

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
| `QUADRAPP_GATEWAY_HARDWARE_ID` | `demo-gw-01` | Gateway hardware id in the backend |
| `QUADRAPP_API_URL` | `http://localhost:8080` | Backend (`https://` when deployed) |
| `QUADRAPP_GATEWAY_KEY` | empty | Key of the gateway; required to publish |
| `QUADRAPP_API_TIMEOUT_S` | `5` | Wait for the answer of the backend |
| `EDGE_PUBLISH_ENABLED` | `true` | `false` keeps everything in the outbox |
| `EDGE_PUBLISH_MAX_BACKOFF_S` | `30` | Longest pause while the backend is down |
| `EDGE_OUTBOX_RETENTION_HOURS` | `24` | Published readings kept locally |
| `EDGE_OCCUPIED_DISTANCE_CM`, `EDGE_DISTANCE_HYSTERESIS_CM` | `100`, `10` | Ultrasonic classification |
| `EDGE_CONFIRMATION_DELAY_S` | `6` | Must exceed the lot's `occupiedDebounceS` / `freedDebounceS` (5 in the seed) |
| `EDGE_STATE_REFRESH_INTERVAL_S` | `120` | Must stay below the lot's stale time (600 s in the seed) |
| `EDGE_GATEWAY_HEARTBEAT_INTERVAL_S` | `60` | Gateway heartbeat |
| `EDGE_DEVICE_API_KEY`, `EDGE_ADMIN_API_KEY` | `dev-device-key`, `dev-admin-key` | Change outside development |
| `EDGE_HOST`, `EDGE_PORT`, `EDGE_DATABASE_PATH` | `0.0.0.0`, `5001`, `quadrapp_edge.db` | Local API and SQLite file |

## Tests

```bash
python -m unittest discover -s tests -t . -v
```

They need no backend: the publisher is replaced by a fake and the clock is fixed.

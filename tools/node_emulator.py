"""Emulates a sensor node (what the ESP32 in Wokwi will do) against a running edge.

It posts the same HTTP requests the embedded application will send: the
ultrasonic distance of some space sensors every ``--period`` seconds, a car
arriving or leaving now and then (with its PASS IN / OUT at the access), and a
HEARTBEAT with the battery level every ``--heartbeat`` seconds. Standard
library only.

    python tools/node_emulator.py --spaces demo-ss-n1-01 demo-ss-n1-02 --pass-sensor demo-ps-01
"""
import argparse
import json
import random
import time
import urllib.error
import urllib.request

FREE_DISTANCE_CM = (180.0, 250.0)
OCCUPIED_DISTANCE_CM = (25.0, 60.0)


def post(edge_url: str, api_key: str, body: dict) -> None:
    request = urllib.request.Request(
        f"{edge_url.rstrip('/')}/api/v1/sensor-readings", data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-API-Key": api_key}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            answer = json.loads(response.read())
            if answer.get("forwarded"):
                print(f"{body['sensorId']:>16} {body['kind']:<9} -> {answer['reason']} {answer.get('state') or ''}")
    except urllib.error.HTTPError as error:
        print(f"{body['sensorId']:>16} rejected {error.code}: {error.read().decode()}")
    except urllib.error.URLError as error:
        print(f"Edge unreachable: {error.reason}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Emulate a Quadrapp sensor node against the edge.")
    parser.add_argument("--edge-url", default="http://127.0.0.1:5001")
    parser.add_argument("--api-key", default="dev-device-key")
    parser.add_argument("--spaces", nargs="+", default=["demo-ss-n1-01", "demo-ss-n1-02", "demo-ss-n1-03"])
    parser.add_argument("--pass-sensor", default="demo-ps-01")
    parser.add_argument("--period", type=float, default=2.0, help="Seconds between distance samples.")
    parser.add_argument("--change-probability", type=float, default=0.05, help="Per space and sample.")
    parser.add_argument("--heartbeat", type=float, default=60.0, help="Seconds between heartbeats.")
    args = parser.parse_args()

    occupied = {space: random.random() < 0.5 for space in args.spaces}
    battery = {sensor: random.randint(70, 100) for sensor in [*args.spaces, args.pass_sensor]}
    last_heartbeat = 0.0
    print(f"Emulating {len(args.spaces)} space sensor(s) and {args.pass_sensor} against {args.edge_url}")
    while True:
        for space in args.spaces:
            if random.random() < args.change_probability:
                occupied[space] = not occupied[space]
                if args.pass_sensor:
                    post(args.edge_url, args.api_key, {"sensorId": args.pass_sensor, "kind": "PASS",
                                                       "direction": "IN" if occupied[space] else "OUT"})
            low, high = OCCUPIED_DISTANCE_CM if occupied[space] else FREE_DISTANCE_CM
            post(args.edge_url, args.api_key, {"sensorId": space, "kind": "SPACE",
                                               "distanceCm": round(random.uniform(low, high), 1),
                                               "rssi": random.randint(-80, -50)})
        if time.monotonic() - last_heartbeat >= args.heartbeat:
            last_heartbeat = time.monotonic()
            for sensor, level in battery.items():
                if sensor:
                    battery[sensor] = max(0, level - random.choice((0, 0, 1)))
                    post(args.edge_url, args.api_key, {"sensorId": sensor, "kind": "HEARTBEAT",
                                                       "battery": battery[sensor]})
        time.sleep(args.period)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass

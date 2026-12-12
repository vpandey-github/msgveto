#!/usr/bin/env python3
"""
bridge.py - TCP entry point from the host (AI + web) into the QNX system.

The host can ONLY: propose actions (routed to the gatekeeper), read state,
read the map, and trigger test scenarios. There is deliberately no way to
send a command straight to the vehicle - everything goes through the gate.

Fleet: every op takes an optional "car" (default 1); {"op":"fleet"} returns all
cars' states at once. Weather, clock and pedestrian scenarios apply to every car.

Protocol: one JSON object per line, one JSON reply per line.
    {"op":"propose","action":"set_speed","args":{"kmh":40}}
    {"op":"state"}   {"op":"map"}   {"op":"scenario","name":"spawn_obstacle"}
"""
import json
import os
import platform
import socketserver
import sys

import qnxipc
import rules
import world

PORT = int(os.environ.get("SAFEAGENT_PORT", "7000"))
SCENARIOS = {"reset", "spawn_obstacle", "clear_obstacles", "toggle_pedestrians",
             "weather_dry", "weather_rain", "weather_ice", "toggle_school_hours"}
FLEET_WIDE = {"toggle_pedestrians", "weather_dry", "weather_rain", "weather_ice",
              "toggle_school_hours"}
CARS = max(1, min(int(os.environ.get("SAFEAGENT_CARS", "1")), world.MAX_CARS))

clients = {}


def call(name, data: bytes) -> bytes:
    """MsgSend to a service; if it was restarted, reconnect once and retry."""
    try:
        if name not in clients:
            clients[name] = qnxipc.connect(name, retries=1)
        return clients[name].send(data)
    except (OSError, ConnectionError):
        clients.pop(name, None)
        if name.startswith("safeagent/gate") and b'"propose"' in data:
            raise                       # never resend a proposal: it may have been applied
        clients[name] = qnxipc.connect(name, retries=1)
        return clients[name].send(data)


def gate_send(data, car=1):
    return call(qnxipc.service("gate", car), data)


def vehicle_send(data, car=1):
    return call(qnxipc.service("vehicle", car), data)


def car_state(car):
    st = json.loads(vehicle_send(b'{"op":"get_state"}', car))
    try:
        st["gate"] = json.loads(gate_send(b'{"op":"stats"}', car))
    except (OSError, ConnectionError):
        st["gate"] = {"down": True}   # keep showing the car while its gate is down
    return st


def handle(msg):
    op = msg.get("op")
    car = msg.get("car", 1)
    if not isinstance(car, int) or not 1 <= car <= CARS:
        return {"error": f"unknown car {car!r} (fleet has {CARS})"}
    if op == "propose":
        fwd = {"op": "propose", "action": msg.get("action"), "args": msg.get("args") or {},
               "source": rules.network_source(msg.get("source", "ai"))}   # never a trusted label
        v = json.loads(gate_send(json.dumps(fwd).encode(), car))
        v["car"] = car
        return v
    if op == "state":
        return car_state(car)
    if op == "fleet":
        cars = []
        for c in range(1, CARS + 1):
            try:
                cars.append(car_state(c))
            except (OSError, ConnectionError, ValueError) as e:
                cars.append({"car": c, "error": str(e)})
        return {"cars": cars}
    if op == "map":
        m = world.map_description()
        m["fleet"] = m["fleet"][:CARS]
        return m
    if op == "scenario":
        name = msg.get("name")
        if name not in SCENARIOS:
            return {"error": "unknown scenario"}
        req = json.dumps({"op": "scenario", "name": name}).encode()
        for c in (range(1, CARS + 1) if name in FLEET_WIDE else [car]):
            out = json.loads(vehicle_send(req, c))
        return out
    return {"error": f"op '{op}' not allowed through the bridge"}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        print(f"[bridge] host connected from {self.client_address[0]}", flush=True)
        for line in self.rfile:
            line = line.strip()
            if not line:
                continue
            try:
                out = handle(json.loads(line))
            except Exception as e:
                out = {"error": str(e)}
            self.wfile.write((json.dumps(out) + "\n").encode())
            self.wfile.flush()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    for c in range(1, CARS + 1):
        for kind in ("gate", "vehicle"):
            clients[qnxipc.service(kind, c)] = qnxipc.connect(qnxipc.service(kind, c))
    with Server(("0.0.0.0", PORT), Handler) as srv:
        print(f"[bridge] listening on :{PORT} ({platform.system()}, {qnxipc.BACKEND}, pid {os.getpid()})",
              flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            sys.exit(0)


if __name__ == "__main__":
    main()

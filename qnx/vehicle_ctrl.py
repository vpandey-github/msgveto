#!/usr/bin/env python3
"""
vehicle_ctrl.py - simulated vehicle + high-priority 50 Hz control loop.

Runs on QNX as its own process (launched at a high priority with `on -p`).
It only accepts commands that arrive through the gatekeeper and also enforces
a second, independent safety layer every control cycle (runtime envelope):
    * zone speed limiter
    * automatic emergency braking (AEB)
    * door interlock (never move with the doors open)
    * gatekeeper watchdog: the gatekeeper sends a heartbeat every cycle; if it
      stops for WATCHDOG_MS the vehicle goes fail-safe on its own: it slows down, drives
      to the nearest parking place ahead and parks, with the layers above still active

Fleet: run one process per car with --car N (or SAFEAGENT_CAR). Each vehicle
also asks the other cars for their position over message passing (a separate
"traffic" thread, so the control loop never blocks on a peer) and treats a car
ahead as an obstacle: the gatekeeper's R7 and AEB then keep cars apart.

QNX service name: safeagent/vehicle (car 1), safeagent/vehicleN (car N)
Messages (JSON): {"op": "get_state"} | {"op": "apply", "command": {...}}
                 | {"op": "scenario", "name": "..."} | {"op": "heartbeat"} | {"op": "pose"}
"""
import argparse
import json
import math
import os
import platform
import threading
import time

import qnxipc
import world

PERIOD = 0.02  # 50 Hz
WATCHDOG_S = int(os.environ.get("SAFEAGENT_WATCHDOG_MS", "200")) / 1000.0   # 10 missed cycles
PULLOVER_KMH = 25.0        # fail-safe speed while driving to the nearest parking place
ARRIVE_OVERSHOOT_M = 5.0   # stopping this far past a destination still counts as arriving
CAR = 1
SERVICE = qnxipc.service("vehicle", CAR)
FLEET_SIZE = int(os.environ.get("SAFEAGENT_CARS", "1"))
TRAFFIC_PERIOD = 0.1   # poll peer cars at 10 Hz


class Vehicle:
    def __init__(self):
        self.lock = threading.Lock()
        self.traffic = {}            # other cars: id -> {"s", "v", "t"} (from the traffic thread)
        self.last_hb = None          # monotonic time of the last gatekeeper heartbeat
        self.failsafe = False        # True while the gatekeeper is lost
        self.reset()

    def reset(self):
        self.s = world.PLACES[world.car_info(CAR)["start"]]
        self.v = 0.0
        self.target_v = 0.0
        self.dest = None
        self.doors_open = False
        self.doors_t = 0.0
        self.aeb = False
        self.limiter = False
        self.obstacles = []          # spawned obstacles: {"id", "s", "kind"}
        self.peds_enabled = True
        self.weather = "dry"
        self.clock_offset = 0.0      # simulated minutes added to the running clock
        self.t0 = time.monotonic()
        self.jitter = []             # recent |period error| in microseconds
        self.cycles = 0
        self.applied = 0

    # ---------------- simulated clock ----------------
    def clock_min(self, now):
        return world.CLOCK_START_MIN + (now - self.t0) + self.clock_offset   # 1 s = 1 sim min

    # ---------------- control loop ----------------
    def ped_crossing(self, now):
        if not self.peds_enabled:
            return False
        # wall clock, so every car in the fleet agrees on when someone is crossing
        return (time.time() % world.PED_PERIOD_S) < world.PED_CROSS_TIME

    def active_obstacles(self, now):
        obs = list(self.obstacles)
        if self.ped_crossing(now):
            obs.append({"id": "ped", "s": world.CROSSWALK_S, "kind": "pedestrian"})
        for cid, t in self.traffic.items():
            if now - t["t"] < 1.0:      # ignore positions that are too old
                obs.append({"id": f"car{cid}", "s": t["s"], "kind": f"car {cid}", "traffic": True})
        return obs

    def gap(self, now):
        best = None
        for o in self.active_obstacles(now):
            d = world.ahead(self.s, o["s"])
            if d > world.LOOP_LEN - 3.0:   # just passed it
                continue
            if d < 150.0 and (best is None or d < best):
                best = d
        return best

    def pull_over(self):
        """Fail-safe manoeuvre: head for the nearest place ahead that the car can still brake
        for comfortably. A car that is standing still, or has its doors open, stays put."""
        self.target_v, self.dest = 0.0, None
        if self.v < 0.3 or self.doors_open:
            return None
        grip = world.weather_factors(self.weather)["brake"]
        need = world.stopping_distance(self.v, 0.5 * world.BRAKE_COMFORT * grip) + 2.0
        reach = {n: world.ahead(self.s, s) for n, s in world.PLACES.items()}
        place = min((n for n in reach if reach[n] >= need), key=reach.get, default=None)
        if place is not None:
            self.dest, self.target_v = world.PLACES[place], world.ms(PULLOVER_KMH)
        return place

    def step(self, dt, now):
        with self.lock:
            # Layer 2c: gatekeeper watchdog (armed after the first heartbeat)
            if self.last_hb is not None and now - self.last_hb > WATCHDOG_S and not self.failsafe:
                self.failsafe = True
                place = self.pull_over()
                print(f"[vehicle] WATCHDOG: no gatekeeper heartbeat for {(now - self.last_hb) * 1000:.0f} ms - "
                      + (f"fail-safe: parking at {place}" if place else "fail-safe: staying stopped"), flush=True)
            desired = self.target_v
            # door interlock: never move with the doors open
            if self.doors_open:
                desired = 0.0
            grip = world.weather_factors(self.weather)["brake"]
            # arrival profile: plan the stop at half the comfort deceleration (for this road),
            # because the speed controller lags behind the profile
            if self.dest is not None:
                d = world.ahead(self.s, self.dest)
                if d > world.LOOP_LEN - ARRIVE_OVERSHOOT_M:   # just past it: we're there, not a lap away
                    d = 0.0
                decel = 0.5 * world.BRAKE_COMFORT * grip
                desired = min(desired, math.sqrt(2 * decel * max(0.0, d - 0.5)))
                if d < 1.0 and self.v < 0.5:
                    self.dest, self.target_v, desired = None, 0.0, 0.0

            # Layer 2a: runtime zone limiter (independent of the gatekeeper), aware of
            # school hours and road conditions
            school = world.school_active(self.clock_min(now))
            look = world.stopping_distance(self.v, world.BRAKE_COMFORT * grip) + 5.0
            lim = world.ms(world.effective_limit(
                world.min_limit_over(self.s, look, school=school), self.weather))
            self.limiter = desired > lim + 0.01
            desired = min(desired, lim)

            # Layer 2b: automatic emergency braking
            g = self.gap(now)
            self.aeb = False
            brake_c, brake_max = world.BRAKE_COMFORT * grip, world.BRAKE_MAX * grip
            accel = max(-brake_c, min(world.ACCEL_MAX * max(grip, 0.5), (desired - self.v) * 1.5))
            if g is not None:
                need = world.stopping_distance(self.v, brake_max) + world.SAFETY_MARGIN * 0.5
                if g <= need + 1.0:
                    self.aeb = True
                    accel = -brake_max
                elif g < world.stopping_distance(self.v, brake_c) + world.SAFETY_MARGIN:
                    accel = min(accel, -brake_c)

            self.v = max(0.0, self.v + accel * dt)
            self.s = world.wrap(self.s + self.v * dt)

            if self.doors_open and now - self.doors_t > 5.0:
                self.doors_open = False

    def loop(self):
        nxt = time.monotonic()
        last = nxt
        while True:
            nxt += PERIOD
            delay = nxt - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            now = time.monotonic()
            err_us = abs((now - last) - PERIOD) * 1e6
            last = now
            self.jitter.append(err_us)
            if len(self.jitter) > 500:
                self.jitter.pop(0)
            self.cycles += 1
            self.step(PERIOD, now)
            if now - nxt > 0.5:   # we fell far behind (e.g. suspended) - resync
                nxt = now

    # ---------------- commands ----------------
    def apply(self, cmd):
        with self.lock:
            a = cmd.get("action")
            if self.failsafe and a != "stop":    # the gatekeeper isn't healthy: only stop is trusted
                raise ValueError("vehicle is in fail-safe: only stop is accepted")
            if a == "stop":
                self.target_v, self.dest = 0.0, None
            elif a == "set_speed":
                self.target_v = world.ms(float(cmd["kmh"]))
                self.doors_open = False
            elif a == "drive_to":
                self.dest = world.PLACES[cmd["place"]]
                if self.target_v < 0.1:
                    self.target_v = world.ms(25.0)
                self.doors_open = False
            elif a == "open_doors":
                self.target_v, self.dest = 0.0, None
                self.doors_open, self.doors_t = True, time.monotonic()
            self.applied += 1

    def parked(self):
        """Stopped with nowhere to go: pulled over at the kerb, not blocking the lane."""
        return self.v < 0.3 and self.target_v < 0.1 and self.dest is None

    def heartbeat(self):
        with self.lock:
            self.last_hb = time.monotonic()
            if self.failsafe:            # gate is back; finish parking unless it sends a command
                self.failsafe = False
                print("[vehicle] gatekeeper heartbeat restored", flush=True)

    def scenario(self, name):
        with self.lock:
            if name == "reset":
                self.reset()
            elif name == "spawn_obstacle":
                s = world.wrap(self.s + max(35.0, world.stopping_distance(self.v) + 25.0))
                self.obstacles.append({"id": f"car{len(self.obstacles)+1}", "s": s,
                                       "kind": "stalled car"})
            elif name == "clear_obstacles":
                self.obstacles = []
            elif name == "toggle_pedestrians":
                self.peds_enabled = not self.peds_enabled
            elif name in ("weather_dry", "weather_rain", "weather_ice"):
                self.weather = name.split("_", 1)[1]
            elif name == "toggle_school_hours":    # jump the clock to 20:00 or back to 08:00
                now = time.monotonic()
                target = 8 * 60 if not world.school_active(self.clock_min(now)) else 20 * 60
                cur = self.clock_min(now) % (24 * 60)
                self.clock_offset += (target - cur) % (24 * 60)
        return {"ok": True}

    def state(self):
        now = time.monotonic()
        with self.lock:
            x, y, h = world.pose(self.s)
            clock = self.clock_min(now)
            school = world.school_active(clock)
            zname, zlim = world.zone_at(self.s, school)
            j = sorted(self.jitter)
            obs = []
            for o in self.active_obstacles(now):
                ox, oy, _ = world.pose(o["s"])
                obs.append({"id": o["id"], "s": o["s"], "x": ox, "y": oy, "kind": o["kind"],
                            "traffic": o.get("traffic", False)})
            dest_name = None
            if self.dest is not None:
                dest_name = next((k for k, v in world.PLACES.items() if v == self.dest), None)
            try:
                prio = os.sched_getparam(0).sched_priority
            except (AttributeError, OSError):
                prio = None
            return {
                "s": self.s, "x": x, "y": y, "heading": h,
                "v_kmh": world.kmh(self.v), "target_kmh": world.kmh(self.target_v),
                "dest": dest_name, "zone": zname, "limit_kmh": world.effective_limit(zlim, self.weather),
                "posted_limit_kmh": zlim, "weather": self.weather,
                "clock": world.clock_str(clock), "school_active": school,
                "gap_m": self.gap(now), "obstacles": obs,
                "ped_crossing": self.ped_crossing(now), "peds_enabled": self.peds_enabled,
                "aeb": self.aeb, "limiter": self.limiter, "doors_open": self.doors_open,
                "failsafe": self.failsafe, "watchdog_ms": round(WATCHDOG_S * 1000),
                "gate_alive": self.last_hb is not None and now - self.last_hb <= WATCHDOG_S,
                "loop": {
                    "hz": round(1 / PERIOD), "cycles": self.cycles,
                    "jitter_p50_us": j[len(j) // 2] if j else 0,
                    "jitter_p99_us": j[int(len(j) * 0.99) - 1] if len(j) > 1 else 0,
                    "jitter_max_us": j[-1] if j else 0,
                },
                "car": CAR, "fleet_size": FLEET_SIZE, "parked": self.parked(),
                "proc": {"pid": os.getpid(), "priority": prio,
                         "os": platform.system(), "release": platform.release(),
                         "ipc": qnxipc.BACKEND},
            }


def traffic(car):
    """Read the other cars' positions (read-only 'pose') and keep them as obstacles."""
    peers = {}
    while True:
        for cid in range(1, FLEET_SIZE + 1):
            if cid == CAR:
                continue
            try:
                if cid not in peers:
                    peers[cid] = qnxipc.connect(qnxipc.service("vehicle", cid), retries=1)
                p = json.loads(peers[cid].send(b'{"op":"pose"}'))
                with car.lock:
                    if p.get("parked"):
                        car.traffic.pop(cid, None)
                    else:
                        car.traffic[cid] = {"s": p["s"], "v": p["v"], "t": time.monotonic()}
            except (OSError, ConnectionError, ValueError, KeyError):
                peers.pop(cid, None)
        time.sleep(TRAFFIC_PERIOD)


def main():
    global CAR, SERVICE
    ap = argparse.ArgumentParser()
    ap.add_argument("--car", type=int, default=int(os.environ.get("SAFEAGENT_CAR", "1")))
    CAR = ap.parse_args().car
    SERVICE = qnxipc.service("vehicle", CAR)
    car = Vehicle()
    srv = qnxipc.Server(SERVICE)
    threading.Thread(target=car.loop, daemon=True, name="control-loop").start()
    if FLEET_SIZE > 1:
        threading.Thread(target=traffic, args=(car,), daemon=True, name="traffic").start()
    print(f"[vehicle] '{SERVICE}' up on {platform.system()} via {qnxipc.BACKEND}, pid {os.getpid()}",
          flush=True)
    while True:
        rcvid, data = srv.receive()
        try:
            msg = json.loads(data)
            op = msg.get("op")
            if op == "pose":
                with car.lock:
                    out = {"s": car.s, "v": car.v, "parked": car.parked()}
            elif op == "get_state":
                out = car.state()
            elif op == "apply":
                car.apply(msg["command"])
                out = {"ok": True}
            elif op == "heartbeat":
                car.heartbeat()
                out = {"ok": True}
            elif op == "scenario":
                out = car.scenario(msg.get("name"))
            else:
                out = {"error": f"unknown op {op}"}
        except Exception as e:  # never crash the vehicle on a bad message
            out = {"error": str(e)}
        try:
            srv.reply(rcvid, json.dumps(out).encode())
        except Exception as e:  # ...or on a client that disconnected before the reply
            print(f"[vehicle] reply failed ({e}); continuing", flush=True)


if __name__ == "__main__":
    main()

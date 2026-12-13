#!/usr/bin/env python3
"""
gatekeeper.py - the QNX safety gatekeeper ("AI proposes, QNX disposes").

The only process allowed to command the vehicle. For every action the AI
proposes it:
    1. MsgSend -> vehicle_ctrl   : fetch the current vehicle state
    2. rules.evaluate()          : deterministic safety policy
    3. MsgSend -> vehicle_ctrl   : forward the approved / clamped command
    4. MsgReply                  : verdict + decision latency (microseconds)

A separate thread sends the vehicle a heartbeat every control cycle. If the
gatekeeper dies or hangs, the vehicle's watchdog notices and parks the car at the nearest place.

If a decision ever takes longer than DEADLINE_US (default 20 ms, one control cycle) the gatekeeper fails safe
(rejects and commands a stop).

QNX service name: safeagent/gate
Messages (JSON): {"op": "propose", "action": ..., "args": {...}, "source": "ai"}
                 | {"op": "stats"}
"""
import argparse
import json
import os
import platform
import threading
import time

import qnxipc
import rules

CAR = 1
SERVICE = qnxipc.service("gate", CAR)
DEADLINE_US = int(os.environ.get("SAFEAGENT_DEADLINE_US", "20000"))  # one 50 Hz control cycle
HEARTBEAT_S = 0.02                                                     # every control cycle


def heartbeat():
    """Tell the vehicle we're alive. Own connection, so it never waits behind a decision."""
    hb = qnxipc.connect(qnxipc.service("vehicle", CAR))
    while True:
        try:
            hb.send(b'{"op":"heartbeat"}')
        except Exception as e:
            print(f"[gate] heartbeat failed ({e}); reconnecting", flush=True)
            time.sleep(0.5)
            hb = qnxipc.connect(qnxipc.service("vehicle", CAR))
        time.sleep(HEARTBEAT_S)


def main():
    global CAR, SERVICE
    ap = argparse.ArgumentParser()
    ap.add_argument("--car", type=int, default=int(os.environ.get("SAFEAGENT_CAR", "1")))
    CAR = ap.parse_args().car
    SERVICE = qnxipc.service("gate", CAR)
    srv = qnxipc.Server(SERVICE)
    vehicle = qnxipc.connect(qnxipc.service("vehicle", CAR))
    threading.Thread(target=heartbeat, daemon=True, name="heartbeat").start()
    limiters = {"ai": rules.RateLimiter(), "dashboard": rules.RateLimiter()}   # R0 buckets
    lockout = rules.Lockout()
    stats = {"approve": 0, "clamp": 0, "reject": 0, "deadline_miss": 0, "lat_us": []}
    print(f"[gate] '{SERVICE}' up on {platform.system()} via {qnxipc.BACKEND}, pid {os.getpid()}",
          flush=True)

    while True:
        rcvid, data = srv.receive()
        t0 = time.perf_counter_ns()
        try:
            msg = json.loads(data)
            if msg.get("op") == "stats":
                lat = sorted(stats["lat_us"])
                out = {k: v for k, v in stats.items() if k != "lat_us"}
                out["lat_p50_us"] = lat[len(lat) // 2] if lat else 0
                out["lat_max_us"] = lat[-1] if lat else 0
                out["deadline_us"] = DEADLINE_US
                out["lockout_s"] = round(lockout.remaining(time.monotonic()), 1)
                srv.reply(rcvid, json.dumps(out).encode())
                continue
            if msg.get("op") != "propose":
                srv.reply(rcvid, json.dumps({"error": "unknown op"}).encode())
                continue

            state = json.loads(vehicle.send(b'{"op":"get_state"}'))
            limiter = limiters[rules.rate_bucket(msg.get("source", "ai"))]
            verdict = rules.evaluate(msg, state, limiter, time.monotonic(), lockout)

            elapsed_us = (time.perf_counter_ns() - t0) / 1000
            if elapsed_us > DEADLINE_US:
                stats["deadline_miss"] += 1
                verdict = {"decision": "REJECT", "rule": "R8_DEADLINE",
                           "reason": f"Decision took {elapsed_us:.0f} us > {DEADLINE_US} us: fail-safe stop.",
                           "command": {"action": "stop"}}

            if verdict["command"] and (verdict["decision"] != "REJECT"
                                       or verdict["rule"] == "R8_DEADLINE"):
                rep = json.loads(vehicle.send(json.dumps({"op": "apply", "command": verdict["command"]}).encode()))
                if rep.get("error"):     # e.g. the vehicle is in fail-safe: don't claim it was applied
                    verdict = {"decision": "REJECT", "rule": "R2_FAILSAFE",
                               "reason": f"Not applied: {rep['error']}.", "command": None}

            lat_us = (time.perf_counter_ns() - t0) / 1000
            stats[verdict["decision"].lower()] += 1
            stats["lat_us"].append(lat_us)
            stats["lat_us"] = stats["lat_us"][-500:]
            verdict.update({
                "latency_us": round(lat_us, 1),
                "proposal": {"action": msg.get("action"), "args": msg.get("args")},
                "source": msg.get("source", "ai"),
                "vehicle": {"v_kmh": round(state["v_kmh"], 1), "zone": state["zone"],
                            "gap_m": state["gap_m"]},
            })
            out = verdict
        except Exception as e:
            out = {"decision": "REJECT", "rule": "R9_ERROR", "reason": f"Malformed proposal: {e}",
                   "command": None}
        try:
            srv.reply(rcvid, json.dumps(out).encode())
        except Exception as e:   # the client went away: never let that take the gate down
            print(f"[gate] reply failed ({e}); continuing", flush=True)


if __name__ == "__main__":
    main()

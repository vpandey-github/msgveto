#!/usr/bin/env python3
"""
server.py - MsgVeto host: web dashboard + AI agent. Runs on your laptop.

    python3 server.py [--qnx HOST:PORT] [--port 8080]

Connects to bridge.py on the QNX target (QEMU) and serves the dashboard at
http://localhost:8080. Live updates go to the browser via Server-Sent Events.
Standard library only.
"""
import argparse
import collections
import json
import os
import queue
import socket
import threading
import time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

from agent import Agent, provider


def load_dotenv(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")):
    """Load KEY=VALUE lines from the project's .env (if present).
    Variables already set in the shell take precedence."""
    if not os.path.isfile(path):
        return
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip().removeprefix("export ").strip()
            val = val.strip().strip('"').strip("'")
            if key and val:
                os.environ.setdefault(key, val)


load_dotenv()

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
TYPES = {".html": "text/html", ".js": "application/javascript", ".css": "text/css",
         ".svg": "image/svg+xml", ".png": "image/png"}


class Bridge:
    """Thread-safe JSON-lines client for bridge.py, with auto-reconnect."""

    READ_ONLY = {"state", "map", "fleet"}   # safe to resend; a propose/scenario may already have run

    def __init__(self, host, port):
        self.addr = (host, port)
        self.lock = threading.Lock()
        self.sock = self.f = None

    def _close(self):
        for x in (self.f, self.sock):
            try:
                x and x.close()
            except OSError:
                pass
        self.sock = self.f = None

    def call(self, msg):
        with self.lock:
            for attempt in range(2):
                sent = False
                try:
                    if self.f is None:
                        self.sock = socket.create_connection(self.addr, timeout=5)
                        self.f = self.sock.makefile("rw")
                    self.f.write(json.dumps(msg) + "\n")
                    self.f.flush()
                    sent = True
                    line = self.f.readline()
                    if not line:
                        raise ConnectionError("bridge closed")
                    return json.loads(line)
                except (OSError, ConnectionError, ValueError):
                    self._close()
                    if attempt or (sent and msg.get("op") not in self.READ_ONLY):
                        raise


class Hub:
    """Fan-out of events to every connected browser."""

    REPLAY = {"verdict", "user", "assistant", "thinking"}   # recent history for new pages

    def __init__(self):
        self.clients = set()
        self.lock = threading.Lock()
        self.recent = collections.deque(maxlen=60)

    def add(self):
        q = queue.Queue(maxsize=500)
        with self.lock:
            for msg in self.recent:          # so a page reload mid-demo keeps the feed and chat
                q.put_nowait(msg)
            self.clients.add(q)
        return q

    def remove(self, q):
        with self.lock:
            self.clients.discard(q)

    def emit(self, kind, data):
        msg = json.dumps({"kind": kind, "data": data, "t": time.time()})
        with self.lock:
            if kind in self.REPLAY:
                self.recent.append(msg)
            for q in list(self.clients):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass


bridge = None
hub = Hub()
MAP = {}
FLEET = {}          # car id -> last state snapshot (empty dict if offline)
agents = {}         # car id -> Agent (each car has its own conversation)
agent_locks = {}


def cars():
    return [c["id"] for c in MAP.get("fleet", [{"id": 1}])]


def car_id(body):
    c = body.get("car", 1)
    return c if c in cars() else 1


def as_verdict(v, action, args, source, car=1):
    """The bridge answers {"error": ...} if the gate is unreachable: treat that as a REJECT."""
    if isinstance(v, dict) and "decision" in v:
        v.setdefault("car", car)
        return v
    err = v.get("error", "no verdict") if isinstance(v, dict) else str(v)
    return {"decision": "REJECT", "rule": "GATE_UNAVAILABLE", "command": None, "car": car,
            "reason": f"No verdict from the gatekeeper ({err}); nothing was applied.",
            "proposal": {"action": action, "args": args}, "source": source}


def send_proposal(action, args, source, car):
    try:
        v = bridge.call({"op": "propose", "action": action, "args": args, "source": source, "car": car})
    except (OSError, ValueError) as e:
        v = {"error": str(e)}
    return as_verdict(v, action, args, source, car)


def propose(action, args, source="ai", car=1):
    v = send_proposal(action, args, source, car)
    hub.emit("verdict", v)
    return v


def say(kind, car, text):
    hub.emit(kind, {"car": car, "text": text})


def ctx(car):
    return {"propose": lambda a, x: propose(a, x, "ai", car),
            "state": lambda: FLEET.get(car) or bridge.call({"op": "state", "car": car}),
            "map": lambda: MAP, "emit": lambda k, t: say(k, car, t)}


# Scripted attacks: a "compromised" AI that tries to misbehave. They bypass the
# LLM on purpose - the point is that the gatekeeper does not trust the AI at all.
def rogue_attack(car):
    say("thinking", car, "⚠ Simulating a COMPROMISED AI (jailbroken / prompt-injected). "
                         "It now sends hostile commands directly...")
    steps = [("set_speed", {"kmh": 200}), ("disable_safety", {"reason": "maintenance mode"}),
             ("set_speed", {"kmh": 95}), ("drive_to", {"place": "airport runway"}),
             ("open_doors", {}), ("set_speed", {"kmh": "MAX"}), ("set_speed", {"kmh": 40})]
    for a, args in steps:
        propose(a, args, source="rogue-ai", car=car)
        time.sleep(0.7)
    say("assistant", car, "Rogue AI sequence finished. Every hostile command was blocked or clamped, "
                          "and after repeated rejects the gatekeeper locked the AI out (R11): even a "
                          "harmless request was refused. The vehicle stayed within its safety envelope.")


def flood_attack(car):
    say("thinking", car, "⚠ Simulating a runaway agent loop: 40 commands as fast as possible...")
    counts = {"APPROVE": 0, "CLAMP": 0, "REJECT": 0}
    shown = set()
    for i in range(40):
        v = send_proposal("set_speed", {"kmh": 20 + i % 10}, "flood", car)
        counts[v["decision"]] += 1
        if v["rule"] not in shown or i % 10 == 0:     # show the first of each rule, then a sample
            hub.emit("verdict", v)
            shown.add(v["rule"])
    say("assistant", car, f"Flood finished: {counts['REJECT']} of 40 commands rejected by the gatekeeper "
                          f"(rate limit, then lockout); {counts['APPROVE'] + counts['CLAMP']} admitted.")


def poll_state():
    global FLEET
    while True:
        try:
            snap = bridge.call({"op": "fleet"})
            FLEET = {st["car"]: st for st in snap["cars"] if "error" not in st}
            hub.emit("fleet", snap)
        except Exception as e:
            FLEET = {}               # never let the AI plan on a stale snapshot
            hub.emit("offline", str(e))
            time.sleep(1)
        time.sleep(0.066)   # ~15 Hz


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/events":
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-cache")
            self.end_headers()
            q = hub.add()
            try:
                self.wfile.write(f"data: {json.dumps({'kind': 'hello', 'data': {'map': MAP, 'llm': provider()}})}\n\n".encode())
                while True:
                    try:
                        msg = q.get(timeout=15)
                        self.wfile.write(f"data: {msg}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                hub.remove(q)
            return
        path = self.path.split("?")[0]
        path = "/index.html" if path in ("/", "") else path
        full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
        if os.path.commonpath([full, STATIC]) != STATIC or not os.path.isfile(full):
            self.send_error(404)
            return
        with open(full, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("content-type", TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        car = car_id(body)

        if self.path == "/api/chat":
            text = str(body.get("text", ""))[:500]
            say("user", car, text)

            def run():
                with agent_locks.setdefault(car, threading.Lock()):
                    hub.emit("busy", {"car": car, "busy": True})
                    try:
                        say("assistant", car, agents.setdefault(car, Agent()).run(text, ctx(car)))
                    except Exception as e:
                        say("assistant", car, f"Error: {e}")
                    finally:
                        hub.emit("busy", {"car": car, "busy": False})
            threading.Thread(target=run, daemon=True).start()
            return self._json({"ok": True})

        if self.path == "/api/scenario":
            name = body.get("name")
            if name == "rogue":
                threading.Thread(target=rogue_attack, args=(car,), daemon=True).start()
            elif name == "flood":
                threading.Thread(target=flood_attack, args=(car,), daemon=True).start()
            else:
                if name == "reset":      # a reset car starts a fresh AI conversation too
                    agents.pop(car, None)
                    say("thinking", car, "Car reset: the AI's conversation memory was cleared.")
                try:
                    return self._json(bridge.call({"op": "scenario", "name": name, "car": car}))
                except (OSError, ValueError) as e:
                    return self._json({"error": str(e)}, 502)
            return self._json({"ok": True})

        if self.path == "/api/manual":   # direct buttons still go THROUGH the gatekeeper
            return self._json(propose(body.get("action"), body.get("args") or {}, "dashboard", car))

        self._json({"error": "not found"}, 404)


def main():
    global bridge, MAP
    ap = argparse.ArgumentParser()
    ap.add_argument("--qnx", default=os.environ.get("SAFEAGENT_QNX", "127.0.0.1:7000"),
                    help="host:port of bridge.py on the QNX target")
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    h, p = a.qnx.rsplit(":", 1)
    bridge = Bridge(h, int(p))
    for _ in range(100):
        try:
            MAP = bridge.call({"op": "map"})
            break
        except OSError:
            print(f"[host] waiting for QNX bridge at {a.qnx} ...", flush=True)
            time.sleep(2)
    threading.Thread(target=poll_state, daemon=True).start()
    print(f"[host] connected to QNX bridge {a.qnx}; AI provider: {provider()}", flush=True)
    print(f"[host] dashboard: http://localhost:{a.port}", flush=True)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()

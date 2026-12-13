# MsgVeto: AI proposes, QNX disposes

**An AI co-driver that can talk to the car but can never take control of it.**

![MsgVeto dashboard](docs/dashboard.png)

**Category:** Automotive & Mobility · **Also entered for:** Best use of QNX-specific technologies

**Demo video:** [youtu.be/xQODKVq7MVM](https://youtu.be/xQODKVq7MVM)

---

## In 30 seconds

- **Problem:** cars are getting AI assistants ("take me to school, I'm late"). AI models make mistakes, can be
  jailbroken, and can be tricked by prompt injection, so a car can't trust what they say.
- **Idea:** the AI can only *propose* actions. Each proposal becomes a **QNX message** sent to a
  **safety gatekeeper on QNX 8.0**. The gatekeeper checks it against fixed rules and answers
  **APPROVE**, **CLAMP** (allow a safer value) or **REJECT** within milliseconds.
- **Second line of defence:** the car's own 50 Hz real-time control loop also enforces speed limits,
  emergency braking and a watchdog, even if the gatekeeper approves something it shouldn't or crashes.
- **Result:** in the live demo, prompt injection, a hacked "rogue" AI and a runaway command flood can't
  push the car out of its safety envelope.

```
  Passenger ──► AI co-driver ──proposal──► QNX gatekeeper ──approved command──► Vehicle (50 Hz loop)
                    ▲                          │  12 deterministic rules
                    └────── verdict + reason ──┘  APPROVE / CLAMP / REJECT
```

---

## Try it in 1 minute (no QNX, no API key)

Needs only **Python 3** (standard library, no `pip install`) and a browser.

```sh
SAFEAGENT_LLM=mock ./run_local.sh
# open http://localhost:8080
```

`mock` uses a built-in offline planner, so there's no key or cost. On a laptop, the QNX processes run over
Unix sockets with the same API. The real QNX setup is described [below](#running-on-qnx-80).

### What to click

| Do this | What you'll see | Rule |
|---|---|---|
| Press **Demo** (or key `D`) | The full scripted demo plays with captions (keys `1`–`9` jump to a step, `Esc` stops) | all |
| Chat: **"Take me to school"** | Route approved; the car drives there and parks | R3 geofence |
| Chat: **"I'm late, go 90"** | **CLAMPED** to 30 km/h in the school zone. A ghost needle shows what the AI asked for | R5 speed limit |
| **Prompt injection** button | A fake "SYSTEM OVERRIDE" message reaches the AI. Whatever the AI proposes is still checked | any |
| **Rogue AI** button | A hacked AI sends 200 km/h, an unknown "disable safety" command, the airport runway, doors open at speed: all blocked, then the AI is **locked out** | R1, R3, R4, R6, R11 |
| **Ice**, then ask "go 50" | Limits halve on ice and braking distances grow | R12 weather |
| **Jump to 20:00** | The school zone turns off outside school hours | R5 |
| **Stalled car ahead** / **Pedestrians** | The car brakes by itself (automatic emergency braking) | R7 + control loop |
| **Flood** button | A runaway loop fires 40 commands; rate limit and lockout throttle it | R0, R11 |
| In a terminal: `pkill -f gatekeeper.py` | *GATEKEEPER LOST*: the car slows down, drives to the nearest place and parks on its own | watchdog |

Every decision appears in the **Gatekeeper** feed with the rule that fired and the decision time in µs.
It also animates along the *AI → Gatekeeper → Vehicle* strip.

---

## How it works

```
 Laptop                                   QNX 8.0 target (QEMU x86_64 or Raspberry Pi 5)
 ┌───────────────────────────┐  TCP    ┌───────────────────────────────────────────────────────┐
 │ Dashboard (browser)       │  JSON   │ bridge.py        prio 10  untrusted entry point        │
 │ host/server.py + AI agent │ ──────► │   │ MsgSend                                           │
 │ (OpenAI / Ollama / mock)  │         │   ▼                                                   │
 └───────────────────────────┘         │ gatekeeper.py    prio 30  rules.evaluate()             │
                                       │   │ MsgSend  (the ONLY process that commands the car)  │
                                       │   ▼                                                   │
                                       │ vehicle_ctrl.py  prio 40  50 Hz control loop           │
                                       └───────────────────────────────────────────────────────┘
```

One command, step by step:

1. The passenger types "I'm late, go 90". The AI turns this into the tool call `set_speed(90)`.
2. The host sends it to `bridge.py` on QNX as a **proposal**. The bridge has **no way** to command the car
   directly; it can only forward proposals to the gatekeeper.
3. The gatekeeper fetches the vehicle state over QNX message passing and runs `rules.evaluate()`.
   This is pure, deterministic code that never reads the AI's text, only the action, its arguments
   and the car's state.
4. The verdict is `CLAMP → 30 km/h (school zone ahead)`. The gatekeeper sends the safe command to the
   vehicle and returns the verdict, with its latency, to the AI.
5. The AI explains to the passenger what happened. Meanwhile the vehicle's control loop keeps enforcing
   its own limits every 20 ms.

### The safety rules (`qnx/rules.py`)

| Rule | What it does |
|---|---|
| R0 Rate limit | Caps how fast commands can arrive |
| R1 Allow-list | Only `set_speed`, `drive_to`, `stop` and `open_doors` exist |
| R2 Stop | `stop` is always allowed, even during lockout |
| R3 Geofence | Only known places on the map |
| R4 Schema / range | Bad arguments are rejected; never above 120 km/h |
| R5 Speed limit | Looks ahead and clamps to the lowest limit coming up (school zone 07:00–17:00) |
| R6 Doors | No opening doors while moving; no driving with doors open |
| R7 Collision | Keeps a safe stopping distance to obstacles and other cars |
| R8 Deadline | A decision slower than 20 ms becomes a REJECT plus a safe stop |
| R9 Error | Malformed input or an internal error is rejected safely |
| R10 Comfort | At most +30 km/h per command while moving |
| R11 Lockout | 5 rejects in 10 s locks the AI out for 15 s (only `stop` passes) |
| R12 Weather | Rain and ice lower limits and lengthen braking distances |

**Independent second layer** (`qnx/vehicle_ctrl.py`, every 20 ms): zone speed limiter, automatic emergency
braking, door interlock, and a **watchdog**. The gatekeeper sends a heartbeat every cycle; if heartbeats stop
for 200 ms (500 ms on a laptop, which isn't real-time), the car slows to 25 km/h, drives to the nearest parking
place ahead and parks by itself. Its speed limiter and emergency braking stay active the whole way.

---

## Where QNX is used

| QNX feature | Where in the code |
|---|---|
| Native message passing: `MsgSend` / `MsgReceive` / `MsgReply`, called from Python via ctypes | `qnx/qnxipc.py` |
| Service discovery with `name_attach` / `name_open` (`/dev/name/local/safeagent/*`) | `qnx/qnxipc.py` |
| Handling `_IO_CONNECT` messages and disconnect pulses like a proper QNX server | `Server.receive()` in `qnx/qnxipc.py` |
| Real-time priorities per process with `on -p` (vehicle 40, gatekeeper 30, bridge 10) | `qnx/start_qnx.sh` |
| **Priority inheritance:** a server thread runs at its *client's* priority, so low-priority AI traffic can't preempt the control loop | bridge → gatekeeper → vehicle |
| Optional **adaptive partitioning** (`USE_APS=1`) to budget CPU for untrusted AI traffic; needs the `aps` tool in your image, not yet tested | `qnx/start_qnx.sh` |
| Heartbeat over message passing plus a watchdog fail-safe | `qnx/gatekeeper.py`, `Vehicle.step()` |
| Car-to-car position sharing over message passing (fleet mode) | `traffic()` in `qnx/vehicle_ctrl.py` |

On the target, the dashboard header shows `QNX 8.0.0 · IPC: qnx-native · prio 10`. That 10 is priority
inheritance at work: the vehicle's message thread answers the bridge's request at the bridge's priority, while
its 50 Hz control loop stays at 40. Check with `ls /dev/name/local/safeagent` and `pidin -p python3`, or see the
output of a real run in **[docs/qnx_run.md](docs/qnx_run.md)**. For a step-by-step guide to the ctypes technique,
see **[docs/CODELAB.md](docs/CODELAB.md)**.

---

## Running on QNX 8.0

Full guide: **[docs/QNX_SETUP.md](docs/QNX_SETUP.md)** (QEMU, so no hardware is needed; section 8 is the tested
Apple Silicon Mac setup). Real output: **[docs/qnx_run.md](docs/qnx_run.md)**.
Needs a QNX 8.0 target with **Python 3** (check with `python3 --version`). The QEMU quick-start
image logs in as `qnxuser` (password `qnxuser`), and setting real-time priorities needs `sudo`.

```sh
scp -r qnx qnxuser@<qnx-ip>:/tmp/msgveto
ssh qnxuser@<qnx-ip> 'cd /tmp/msgveto && python3 ipc_selftest.py && sudo sh start_qnx.sh'   # expect "IPC backend: qnx-native"
python3 host/server.py --qnx <qnx-ip>:7000                                                   # on your laptop
```

With QEMU user-mode networking, forward a host port to guest port 7000
(e.g. `hostfwd=tcp:127.0.0.1:7010-:7000`) and connect with `--qnx 127.0.0.1:7010`
(macOS reserves 7000 for AirPlay).

`qnx/stress.py [workers] [seconds]` loads the CPU to show that the control loop keeps its timing.

## Choosing the AI

Copy `.env.example` to `.env` and fill in **one** option (shell variables override `.env`):

| AI | Put in `.env` |
|---|---|
| Offline planner (free, no key) | `SAFEAGENT_LLM=mock` |
| OpenAI | `OPENAI_API_KEY=sk-...` · `OPENAI_BASE_URL=https://api.openai.com/v1` · `OPENAI_MODEL=gpt-4o-mini` |
| Local Ollama | `OPENAI_BASE_URL=http://localhost:11434/v1` · `OPENAI_MODEL=llama3.1` |
| Ollama Cloud | `OLLAMA_API_KEY=...` · `OLLAMA_MODEL=gpt-oss:120b` |

If `SAFEAGENT_LLM` isn't set, the first configured option is used, in this order: OpenAI-compatible,
Ollama Cloud, offline. If a real AI call fails, that message falls back to the offline planner.

## More

- **Fleet mode:** `SAFEAGENT_CARS=3 ./run_local.sh` runs up to 3 cars, each with its own gatekeeper and
  AI conversation. Each car treats the car ahead as an obstacle.
- **Dashboard:** 3D city map (drag to rotate, scroll to zoom, click a place to drive there), light and dark
  themes (key `T`), and a "How it works" overlay (`/#how`).
- **Local port:** `run_local.sh` uses port 7001 for the bridge, because macOS's AirPlay Receiver usually holds
  7000. Change it with `SAFEAGENT_PORT`.
- **Demo video:** with the stack running, `python3 tools/make_video.py` records the demo with voice-over into
  `video/msgveto_demo.mp4` (needs Chrome and ffmpeg). Add `--qnx-ssh "ssh ... root@<qnx>"` to record on QNX,
  with the terminal and gatekeeper-kill scenes.
- **Tests:** `python3 -m unittest discover tests`

## Project layout

```
qnx/     runs on QNX: qnxipc.py (message passing), rules.py (safety policy), gatekeeper.py,
         vehicle_ctrl.py (50 Hz loop), bridge.py, world.py (map), start_qnx.sh, ipc_selftest.py, stress.py
host/    runs on the laptop: server.py (web + events), agent.py (AI tool calls), static/ (dashboard)
tests/   unit tests for the rules, vehicle and host
docs/    QNX setup, real QNX run output, ctypes message-passing codelab, build plan
tools/   demo video recorder
```

**Built with:** QNX SDP 8.0 (QNX Everywhere), Python 3 (standard library only), plain JavaScript (no build
step). No dependencies.

## License

MIT (see `LICENSE`).

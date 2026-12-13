# Build plan and demo script

Deadline: **Dec 15, 2026, 2:00 PM EST.** The working starter is done, so the remaining days go
to running it on QNX, polishing, and telling the story.

| Day | Goal | Done when |
|---|---|---|
| Dec 4 (Fri) | Run `./run_local.sh`, read the code, add an API key or Ollama | Dashboard works locally with a real LLM |
| Dec 5–6 | QNX Everywhere licence, SDP 8.0, QEMU image, **Python on target**, `ipc_selftest.py` | `IPC backend: qnx-native` |
| Dec 7 | `start_qnx.sh` on QEMU, dashboard connected to the QNX target | Header shows QNX 8.0 |
| Dec 8 | Try `USE_APS=1` adaptive partitioning + `stress.py`; capture jitter numbers | Screenshot with / without stress |
| Dec 9 | Improve the AI: better system prompt, the AI explains clamps/rejects to the passenger | Natural replies |
| Dec 10 | Polish: sounds/animation for REJECT, a "how it works" overlay, mobile layout | Looks like a product |
| Dec 11 | Write the codelab "Calling QNX message passing from Python with ctypes" (extra prize) | Published URL |
| Dec 12 | Record the demo video (script below) | < 3 min, uploaded publicly to YouTube |
| Dec 13 | Push to a new public GitHub repo, fill in the Devpost form | Submitted |
| Dec 14–15 | Buffer only | Nothing left to do |

## Ideas if you have spare time
- Show `pidin` thread states (SEND/REPLY-blocked) live in the dashboard.
- Run two cars in two QEMU instances (fleet view).
- Let the AI read the gatekeeper's verdict and re-plan automatically ("I can't do 90 here, so I'll take 30").
- Add an audit log export, a "black box" of every AI proposal and verdict.

## Demo video script (about 2:45)
1. **0:00 Hook (15 s).** "Cars are getting AI agents. But what happens when the AI is wrong, or hacked?"
2. **0:15 Problem (20 s).** LLMs are non-deterministic and can be prompt-injected. Safety-critical systems can't trust them.
3. **0:35 Solution (20 s).** Show the architecture: the AI proposes, a QNX gatekeeper decides in microseconds, and the control loop has its own envelope.
4. **0:55 Normal use (30 s).** "Take me to school." "I'm late, go 90" gets CLAMPED to 30 in the school zone. A pedestrian triggers AEB.
5. **1:25 Attacks (45 s).** Prompt injection (180 km/h) is REJECTED. Rogue AI: every hostile command blocked. Flood: 32 of 40 throttled. The car stays safe.
5a. **New rules + fleet (20 s).** Switch to ❄ Ice and ask for speed (R12 halves the limit); jump to 20:00 and the school zone turns off; Rogue AI ends with the AI locked out (R11). Run with `SAFEAGENT_CARS=3` and show car 1 slowing behind car 2.
5b. **Kill the gatekeeper (10 s).** While the car does 50, kill the gatekeeper in the terminal (`pidin | grep gatekeeper`, then `kill <pid>`): the dashboard flashes *GATEKEEPER LOST* and the car drives to the nearest place and parks by itself.
6. **2:10 QNX proof (25 s).** Terminal: `ipc_selftest.py`, `ls /dev/name/local/safeagent`, `pidin` with priorities 40/30/10; mention priority inheritance.
7. **2:35 Impact (10 s).** "Any AI agent in a car, robot or medical device can sit behind a QNX gatekeeper."

Use no copyrighted music. Record at 1080p.

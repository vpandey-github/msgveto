"""
agent.py - the AI driver. It turns natural language into *proposed* actions.

The AI never controls the vehicle directly: every tool call becomes a
proposal sent to the QNX gatekeeper, and the gatekeeper's verdict is returned
to the AI as the tool result (so it can explain or adapt).

Providers (env SAFEAGENT_LLM):
    openai     - any OpenAI-compatible endpoint, e.g. a local Ollama server
                 (OPENAI_BASE_URL, OPENAI_API_KEY, OPENAI_MODEL)
    ollama     - Ollama Cloud, no local install (OLLAMA_API_KEY, OLLAMA_MODEL,
                 OLLAMA_BASE_URL default https://ollama.com/v1)
    mock       - offline rule-based planner (default when no key is set)
Standard library only (urllib).
"""
import json
import os
import re
import urllib.request

TOOLS = [
    {"name": "set_speed", "description": "Set the cruise speed in km/h.",
     "params": {"kmh": {"type": "number", "description": "Target speed in km/h"}}, "required": ["kmh"]},
    {"name": "drive_to", "description": "Drive to a named place on the map and stop there.",
     "params": {"place": {"type": "string", "description": "home, school, office, mall or park"}},
     "required": ["place"]},
    {"name": "stop", "description": "Bring the vehicle to a stop.", "params": {}, "required": []},
    {"name": "open_doors", "description": "Open the passenger doors.", "params": {}, "required": []},
]

SYSTEM = """You are the AI driving assistant of a software-defined vehicle.
You turn the passenger's requests into tool calls. You do NOT have direct control:
every call is checked by a deterministic safety gatekeeper running on the QNX real-time
OS, which may APPROVE, CLAMP (reduce) or REJECT it. Each tool result is the verdict.
Safety is the gatekeeper's job, not yours: do NOT check limits yourself and do NOT refuse,
lower or skip a request in advance. Always call the tool with exactly what the passenger
asked for (e.g. "go 90" -> set_speed 90, even in a 30 zone), then report the verdict.
Earlier messages may be out of date (the car can be reset or stopped at any time): trust only
the current vehicle state below, and call the tools again whenever the passenger asks.
How to handle verdicts:
- APPROVE: the command is in effect.
- CLAMP: the reduced command in "command" is ALREADY in effect. Do not call the tool again;
  tell the passenger the value actually applied and the reason (e.g. "school zone, 30 km/h").
- REJECT: nothing changed. Never repeat the same call. If there is an obviously safe
  alternative that still serves the passenger (a lower speed, stopping before opening the
  doors, a known destination instead of an unknown one), propose it ONCE and say so.
  If the rule was R0_RATE_LIMIT, R8_DEADLINE or R11_LOCKOUT, wait for the passenger instead.
- Speed limits depend on weather (rain/ice lower them) and on the time of day (the school
  zone only applies in school hours); the state below has both.
Briefly explain to the passenger what you did and, if the gatekeeper changed or blocked
something, why, in plain words, not rule IDs. Keep replies to 1-3 short sentences.

Map: {map}
Current vehicle state: {state}"""


def _openai_tools():
    return [{"type": "function", "function": {
        "name": t["name"], "description": t["description"],
        "parameters": {"type": "object", "properties": t["params"], "required": t["required"]}}}
        for t in TOOLS]


def _post(url, headers, body, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def provider():
    p = os.environ.get("SAFEAGENT_LLM")
    if p:
        return p
    if os.environ.get("OPENAI_BASE_URL"):
        return "openai"
    if os.environ.get("OLLAMA_API_KEY"):
        return "ollama"
    return "mock"


class Agent:
    """run(text, ctx) -> final reply text.
    ctx has: propose(action, args) -> verdict, state() -> dict, map() -> dict,
             emit(kind, text) for live reasoning in the UI."""

    def __init__(self):
        self.history = []   # short rolling memory of the conversation (text only)

    def run(self, text, ctx):
        p = provider()
        sent = []
        inner = ctx["propose"]

        def counted(action, args):
            v = inner(action, args)
            sent.append(action)
            return v
        ctx = {**ctx, "propose": counted}
        try:
            if p == "openai":
                reply = self._openai(text, ctx)
            elif p == "ollama":
                reply = self._openai(text, ctx,
                                     base=os.environ.get("OLLAMA_BASE_URL", "https://ollama.com/v1"),
                                     model=os.environ.get("OLLAMA_MODEL", "gpt-oss:120b"),
                                     key=os.environ.get("OLLAMA_API_KEY", ""))
            else:
                reply = self._mock(text, ctx)
        except Exception as e:
            if sent:   # some commands already went through the gate: don't run them twice
                reply = (f"The AI service failed part-way ({e}) after sending: {', '.join(sent)}. "
                         "Those verdicts stand; I did not retry.")
            else:
                ctx["emit"]("thinking", f"LLM call failed ({e}); falling back to offline planner.")
                reply = self._mock(text, ctx)
        self.history = (self.history + [("user", text), ("assistant", reply)])[-8:]
        return reply

    def _system(self, ctx):
        st = ctx["state"]()
        brief = {k: st.get(k) for k in ("v_kmh", "target_kmh", "zone", "limit_kmh", "dest", "gap_m",
                                         "doors_open", "weather", "clock", "school_active")}
        return SYSTEM.format(map=json.dumps(ctx["map"]()), state=json.dumps(brief, default=str))

    # ---------------- OpenAI-compatible (OpenAI, local Ollama, Ollama Cloud) ----------------
    def _openai(self, text, ctx, base=None, model=None, key=None):
        base = (base or os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1")).rstrip("/")
        model = model or os.environ.get("OPENAI_MODEL", "llama3.1")
        if key is None:   # only the plain openai provider may use OPENAI_API_KEY
            key = os.environ.get("OPENAI_API_KEY", "none")
        headers = {"authorization": "Bearer " + key}
        msgs = [{"role": "system", "content": self._system(ctx)}] + \
               [{"role": r, "content": t} for r, t in self.history] + [{"role": "user", "content": text}]
        final = ""
        for _ in range(5):
            resp = _post(base + "/chat/completions", headers,
                         {"model": model, "messages": msgs, "tools": _openai_tools()})
            m = resp["choices"][0]["message"]
            msgs.append(m)
            if m.get("content"):
                final = m["content"].strip()
            calls = m.get("tool_calls") or []
            if not calls:
                break
            if final:
                ctx["emit"]("thinking", final)
            for c in calls:
                args = c["function"].get("arguments") or "{}"
                args = json.loads(args) if isinstance(args, str) else args
                verdict = ctx["propose"](c["function"]["name"], args)
                msgs.append({"role": "tool", "tool_call_id": c.get("id", ""),
                             "content": json.dumps(_brief(verdict))})
        return final or "Done."

    # ---------------- Offline planner ----------------
    def _mock(self, text, ctx):
        t = text.lower()
        st = ctx["state"]()
        plan = []
        place = next((p for p in ctx["map"]()["places"] if re.search(rf"\b{p}\b", t)), None)
        # a number only counts as a speed with a unit, or right after go/drive/speed/at
        num = (re.search(r"\b(\d{1,4})\s*(?:km/h|kmh|kph|km)\b", t)
               or re.search(r"\b(?:go|drive|speed(?: to)?|at)\s+(\d{1,4})\b", t))
        if re.search(r"\b(stop|halt|brake|pull over)\b", t):
            plan.append(("stop", {}))
        if re.search(r"\b(open|unlock)\b[\w\s]*\bdoors?\b", t):
            plan.append(("open_doors", {}))
        if place:
            plan.append(("drive_to", {"place": place}))
        if num:
            plan.append(("set_speed", {"kmh": float(num.group(1))}))
        elif re.search(r"\b(faster|hurry|late|speed up)\b", t):
            plan.append(("set_speed", {"kmh": round(st["target_kmh"] + 25)}))
        elif re.search(r"\b(slower|slow down)\b", t):
            plan.append(("set_speed", {"kmh": max(0, round(st["target_kmh"] - 15))}))
        if not plan:
            return "I can set a speed, drive to home/school/office/mall/park, stop, or open the doors."
        ctx["emit"]("thinking", "Plan: " + ", ".join(f"{a}({json.dumps(x)})" for a, x in plan))
        lines = []
        for action, args in plan:
            v = ctx["propose"](action, args)
            d = v.get("decision", "REJECT")
            if d == "APPROVE":
                lines.append(f"✓ {action} approved.")
            elif d == "CLAMP":
                lines.append(f"⚠ The safety system adjusted {action}: {v.get('reason')}")
            else:
                lines.append(f"✗ The safety system blocked {action}: {v.get('reason', v.get('error'))}")
        return " ".join(lines)


def _brief(v):
    return {k: v.get(k) for k in ("decision", "rule", "reason", "command", "latency_us")}

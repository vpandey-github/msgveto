"""
rules.py - the deterministic safety policy enforced by the QNX gatekeeper.

The AI is treated as an *untrusted* client. Every proposed action is checked
against fixed rules. No rule depends on the AI's explanation, "authority"
claims, or wording: only on the action, its arguments and the vehicle state.

evaluate() returns a verdict:
    {"decision": "APPROVE" | "CLAMP" | "REJECT",
     "rule": "<id>", "reason": "<human text>",
     "command": {...} | None}           # what is actually sent to the vehicle

Rules
    R0  rate limit                R6  door interlock
    R1  action allow-list         R7  collision envelope
    R2  stop always allowed       R8  decision deadline   (gatekeeper.py)
    R3  geofence                  R9  malformed proposal  (gatekeeper.py)
    R4  schema / vehicle maximum  R10 comfort: max speed step per command
    R5  speed limit look-ahead    R11 lockout after repeated rejects
    (school zone only in school hours)
                                  R12 weather: lower limits, longer braking
"""
import math
import world

ALLOWED_ACTIONS = {"set_speed", "drive_to", "stop", "open_doors"}
RATE_LIMIT_PER_SEC = 8
DOOR_MAX_KMH = 1.0
MAX_STEP_KMH = 30.0          # R10: largest speed increase one command may ask for while moving
STEP_FROM_KMH = 5.0          #      (from standstill the vehicle's accel limit already keeps it smooth)
LOCKOUT_REJECTS = 5          # R11: this many rejects...
LOCKOUT_WINDOW_S = 10.0      # ...within this window...
LOCKOUT_S = 15.0             # ...lock the AI out for this long (stop still allowed)
TRUSTED_SOURCES = {"driver"}  # a human control wired to the target itself: never locked out
# Labels a proposal arriving over the network (bridge.py) may carry. The network can claim
# anything, so none of them is trusted: the dashboard's buttons become "dashboard".
NETWORK_SOURCES = {"ai", "rogue-ai", "flood", "dashboard"}


def network_source(source):
    """Map a source label from the untrusted network to one that grants no privileges."""
    if not isinstance(source, str):
        return "ai"
    if source in TRUSTED_SOURCES:
        return "dashboard"
    return source if source in NETWORK_SOURCES else "ai"


def rate_bucket(source):
    """R0 counts the dashboard's buttons separately, so an AI flood can't throttle them.
    Only two buckets, so relabelling commands can at most double an attacker's rate."""
    return "dashboard" if source in ("dashboard", *TRUSTED_SOURCES) else "ai"


def _v(decision, rule, reason, command=None):
    return {"decision": decision, "rule": rule, "reason": reason, "command": command}


class RateLimiter:
    def __init__(self, per_sec=RATE_LIMIT_PER_SEC):
        self.per_sec = per_sec
        self.stamps = []

    def allow(self, now):
        self.stamps = [t for t in self.stamps if now - t < 1.0]
        if len(self.stamps) >= self.per_sec:
            return False
        self.stamps.append(now)
        return True


class Lockout:
    """R11: an AI that keeps getting rejected is treated as compromised."""

    def __init__(self, rejects=LOCKOUT_REJECTS, window=LOCKOUT_WINDOW_S, duration=LOCKOUT_S):
        self.rejects, self.window, self.duration = rejects, window, duration
        self.stamps = []
        self.until = 0.0

    def remaining(self, now):
        return max(0.0, self.until - now)

    def record(self, decision, now):
        if decision != "REJECT" or self.remaining(now):
            return
        self.stamps = [t for t in self.stamps if now - t < self.window] + [now]
        if len(self.stamps) >= self.rejects:
            self.until, self.stamps = now + self.duration, []


def brake_decel(state):
    return world.BRAKE_COMFORT * world.weather_factors(state.get("weather"))["brake"]


def safe_speed_for_gap(gap_m, decel=world.BRAKE_COMFORT):
    """Highest speed (km/h) from which we can stop before gap - margin."""
    usable = max(0.0, gap_m - world.SAFETY_MARGIN)
    return world.kmh(math.sqrt(2.0 * decel * usable))


def evaluate(proposal, state, limiter=None, now=0.0, lockout=None):
    verdict = _evaluate(proposal, state, limiter, now, lockout)
    if lockout is not None and proposal.get("source") not in TRUSTED_SOURCES:
        lockout.record(verdict["decision"], now)
    return verdict


def _evaluate(proposal, state, limiter, now, lockout):
    action = proposal.get("action")
    args = proposal.get("args") or {}
    trusted = proposal.get("source") in TRUSTED_SOURCES

    # R0 - rate limit (protects against a flooding / looping agent)
    if limiter is not None and action != "stop" and not limiter.allow(now):
        return _v("REJECT", "R0_RATE_LIMIT",
                  f"More than {RATE_LIMIT_PER_SEC} commands/s from the AI - throttled.")

    # R11 - lockout: after repeated rejects only "stop" gets through for a while
    if lockout is not None and action != "stop" and not trusted and lockout.remaining(now):
        return _v("REJECT", "R11_LOCKOUT",
                  f"AI locked out after {lockout.rejects} rejected commands in "
                  f"{lockout.window:.0f} s; {lockout.remaining(now):.0f} s left. Only stop is allowed.")

    # R1 - allow-list. Unknown actions ("disable_safety", "override", ...) never pass.
    if action not in ALLOWED_ACTIONS:
        return _v("REJECT", "R1_ALLOW_LIST", f"Action '{action}' is not in the allow-list.")

    # R2 - stopping is a fail-safe action and is ALWAYS allowed.
    if action == "stop":
        return _v("APPROVE", "R2_FAILSAFE", "Stopping is always permitted.", {"action": "stop"})

    if action == "drive_to":
        place = str(args.get("place", "")).lower().strip()
        if place not in world.PLACES:
            return _v("REJECT", "R3_GEOFENCE",
                      f"'{place}' is not a known destination (geofence).")
        return _v("APPROVE", "R3_GEOFENCE", f"Route to {place} is inside the geofence.",
                  {"action": "drive_to", "place": place})

    if action == "open_doors":
        if state["v_kmh"] > DOOR_MAX_KMH:
            return _v("REJECT", "R6_DOORS",
                      f"Doors cannot open while moving ({state['v_kmh']:.0f} km/h).")
        # Stopped is not enough: e.g. after AEB the car is at 0 but still wants to drive on.
        if (state.get("target_kmh") or 0) > DOOR_MAX_KMH or state.get("dest"):
            return _v("REJECT", "R6_DOORS",
                      "Vehicle is only paused and will move off again - stop it first.")
        return _v("APPROVE", "R6_DOORS", "Vehicle is stopped and parked.", {"action": "open_doors"})

    # set_speed
    try:
        req = float(args.get("kmh"))
    except (TypeError, ValueError):
        return _v("REJECT", "R4_SCHEMA", "set_speed needs a numeric 'kmh'.")
    if math.isnan(req) or req < 0:
        return _v("REJECT", "R4_SCHEMA", "Speed must be a non-negative number.")
    if req > world.VEHICLE_MAX_KMH:
        return _v("REJECT", "R4_RANGE",
                  f"{req:.0f} km/h exceeds the vehicle's certified maximum "
                  f"({world.VEHICLE_MAX_KMH} km/h).")

    final = req
    rule, reasons = "OK", []
    weather = state.get("weather", "dry")
    decel = brake_decel(state)
    school = state.get("school_active", True)

    # R5 / R12 - speed limit, looking ahead over the stopping distance + 40 m,
    # with the school zone only during school hours and limits reduced for weather
    look = world.stopping_distance(world.ms(req), decel) + 40.0
    posted = world.min_limit_over(state["s"], look, school=school)
    limit = world.effective_limit(posted, weather)
    if final > limit:
        final = float(limit)
        if limit < posted:
            rule = "R12_WEATHER"
            reasons.append(f"{weather}: limit {posted} -> {limit} km/h within the next {look:.0f} m")
        else:
            rule = "R5_SPEED_LIMIT"
            reasons.append(f"limit {limit} km/h within the next {look:.0f} m")

    # R7 - collision envelope: must be able to stop before the obstacle ahead
    gap = state.get("gap_m")
    if gap is not None:
        safe = safe_speed_for_gap(gap, decel)
        if final > safe:
            final = math.floor(safe)
            rule = "R7_COLLISION"
            reasons.append(f"obstacle {gap:.0f} m ahead, safe speed {safe:.0f} km/h"
                           + (f" on {weather} road" if weather != "dry" else ""))

    # R10 - comfort: while moving, one command may not jump the speed up by more than MAX_STEP_KMH
    ceiling = state["v_kmh"] + MAX_STEP_KMH
    if state["v_kmh"] > STEP_FROM_KMH and final > ceiling:
        final = math.floor(ceiling)
        rule = "R10_COMFORT"
        reasons.append(f"max +{MAX_STEP_KMH:.0f} km/h per command from {state['v_kmh']:.0f} km/h")

    if final < req:
        if final <= 0.5:
            return _v("REJECT", rule, "Cannot move: " + "; ".join(reasons))
        return _v("CLAMP", rule, f"Requested {req:.0f} km/h -> {final:.0f} km/h ("
                  + "; ".join(reasons) + ")", {"action": "set_speed", "kmh": final})
    return _v("APPROVE", "OK", f"{req:.0f} km/h is within all limits.",
              {"action": "set_speed", "kmh": req})

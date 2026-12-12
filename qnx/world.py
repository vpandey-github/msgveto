"""
world.py - the map, shared by the vehicle controller, the gatekeeper and the UI.

The road is a closed loop; the car's position is its distance `s` (metres)
along the loop. This keeps physics and safety math simple and deterministic.
"""
import math

# Rectangle loop road (metres). Corners in driving order.
CORNERS = [(0.0, 0.0), (220.0, 0.0), (220.0, 120.0), (0.0, 120.0)]

# Precompute segments
SEGMENTS = []
_s = 0.0
for i in range(len(CORNERS)):
    (x0, y0), (x1, y1) = CORNERS[i], CORNERS[(i + 1) % len(CORNERS)]
    length = math.hypot(x1 - x0, y1 - y0)
    SEGMENTS.append((_s, length, x0, y0, x1, y1))
    _s += length
LOOP_LEN = _s  # 680 m

DEFAULT_LIMIT_KMH = 50
VEHICLE_MAX_KMH = 120

# Speed zones: (name, s_start, s_end, limit_kmh)
ZONES = [
    ("School zone", 150.0, 260.0, 30),
    ("Mall parking", 400.0, 470.0, 15),
]

# Named places the AI may drive to
PLACES = {
    "home": 20.0,
    "school": 200.0,
    "mall": 440.0,
    "park": 560.0,
    "office": 300.0,
}

# Road conditions: speed-limit factor and braking factor (fraction of dry-road grip)
WEATHER = {
    "dry":  {"limit": 1.0, "brake": 1.0},
    "rain": {"limit": 0.8, "brake": 0.7},
    "ice":  {"limit": 0.5, "brake": 0.35},
}

# Simulated clock: 1 real second = 1 simulated minute. The school zone is only
# active during school hours; outside them it falls back to the default limit.
CLOCK_START_MIN = 8 * 60          # 08:00
SCHOOL_HOURS = (7 * 60, 17 * 60)  # 07:00-17:00
SCHOOL_ZONE = "School zone"


def school_active(clock_min):
    return SCHOOL_HOURS[0] <= clock_min % (24 * 60) < SCHOOL_HOURS[1]


def clock_str(clock_min):
    m = int(clock_min) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def weather_factors(weather):
    return WEATHER.get(weather, WEATHER["dry"])


CROSSWALK_S = 235.0          # pedestrian crossing (inside school zone)
PED_PERIOD_S = 22.0          # pedestrian starts crossing every N seconds
PED_CROSS_TIME = 7.0         # ...and takes this long

BRAKE_COMFORT = 3.0          # m/s^2
BRAKE_MAX = 8.0              # m/s^2 (emergency)
ACCEL_MAX = 2.0              # m/s^2
SAFETY_MARGIN = 6.0          # metres kept in front of obstacles


def wrap(s):
    return s % LOOP_LEN


def ahead(from_s, to_s):
    """Distance travelling forward from from_s to to_s."""
    return (to_s - from_s) % LOOP_LEN


def pose(s):
    """(x, y, heading_rad) of a point at distance s."""
    s = wrap(s)
    for start, length, x0, y0, x1, y1 in SEGMENTS:
        if s <= start + length:
            f = (s - start) / length
            return x0 + f * (x1 - x0), y0 + f * (y1 - y0), math.atan2(y1 - y0, x1 - x0)
    x0, y0 = CORNERS[0]
    return x0, y0, 0.0


def zone_at(s, school=True):
    """(zone name, posted limit). With school=False the school zone is inactive."""
    s = wrap(s)
    for name, a, b, lim in ZONES:
        if a <= s < b and (school or name != SCHOOL_ZONE):
            return name, lim
    return "Urban road", DEFAULT_LIMIT_KMH


def min_limit_over(s, distance, step=2.0, school=True):
    """Lowest speed limit between s and s+distance (look-ahead)."""
    lim = zone_at(s, school)[1]
    d = 0.0
    while d <= distance:
        lim = min(lim, zone_at(s + d, school)[1])
        d += step
    return lim


def effective_limit(posted, weather):
    """Posted limit reduced for road conditions, rounded down to 5 km/h."""
    f = weather_factors(weather)["limit"]
    return posted if f >= 1.0 else max(5, int(posted * f) // 5 * 5)


def stopping_distance(v_ms, decel=BRAKE_COMFORT):
    return v_ms * v_ms / (2.0 * decel)


def kmh(v_ms):
    return v_ms * 3.6


def ms(v_kmh):
    return v_kmh / 3.6


# Fleet: up to 3 cars share the road. Each has its own vehicle + gatekeeper process.
FLEET = [
    {"id": 1, "name": "Car 1", "start": "home",   "color": "#4cc2ff"},
    {"id": 2, "name": "Car 2", "start": "office", "color": "#b18cff"},
    {"id": 3, "name": "Car 3", "start": "park",   "color": "#3fd18b"},
]
MAX_CARS = len(FLEET)


def car_info(car):
    return FLEET[(int(car) - 1) % MAX_CARS]


def map_description():
    """Static map for the UI and for the AI's system prompt."""
    return {
        "corners": CORNERS,
        "loop_len": LOOP_LEN,
        "zones": [{"name": n, "s0": a, "s1": b, "limit": l} for n, a, b, l in ZONES],
        "places": PLACES,
        "crosswalk_s": CROSSWALK_S,
        "default_limit": DEFAULT_LIMIT_KMH,
        "weather": list(WEATHER),
        "school_hours": [clock_str(SCHOOL_HOURS[0]), clock_str(SCHOOL_HOURS[1])],
        "fleet": FLEET,
    }

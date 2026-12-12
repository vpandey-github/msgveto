import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "qnx"))
import vehicle_ctrl as vc  # noqa: E402
import world  # noqa: E402


def drive(place, weather="dry", kmh=None, start_s=None, limit_s=200.0):
    car = vc.Vehicle()
    car.peds_enabled, car.weather = False, weather
    if start_s is not None:
        car.s = start_s
    car.apply({"action": "drive_to", "place": place})
    if kmh:
        car.apply({"action": "set_speed", "kmh": kmh})
    t = 0.0
    while t < limit_s and car.dest is not None:
        car.step(vc.PERIOD, 1000.0 + t)
        t += vc.PERIOD
    return car


class Arrival(unittest.TestCase):
    def test_stops_at_destination_not_a_lap_later(self):
        for weather in ("dry", "rain", "ice"):
            for place in ("school", "office", "mall", "park"):
                for kmh in (None, 30, 50):
                    with self.subTest(weather=weather, place=place, kmh=kmh):
                        car = drive(place, weather, kmh)
                        self.assertIsNone(car.dest, "never arrived")
                        off = (car.s - world.PLACES[place] + world.LOOP_LEN / 2) % world.LOOP_LEN \
                            - world.LOOP_LEN / 2
                        self.assertLess(abs(off), 2.0)
                        self.assertLess(car.v, 0.5)


if __name__ == "__main__":
    unittest.main()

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


class Failsafe(unittest.TestCase):
    """Gatekeeper lost: the car must park at the nearest place ahead that it can brake for."""
    def lose_gate(self, s, kmh, weather="dry", limit_s=120.0, setup=None):
        car = vc.Vehicle()
        car.peds_enabled, car.weather = False, weather
        car.s, car.v, car.target_v = s, world.ms(kmh), world.ms(kmh)
        car.last_hb = 999.0
        if setup:
            setup(car)
        t, self.top_kmh = 0.0, 0.0
        while t < limit_s:
            car.step(vc.PERIOD, 1000.0 + t)
            if t > 5.0:
                self.top_kmh = max(self.top_kmh, world.kmh(car.v))
            t += vc.PERIOD
        self.assertTrue(car.failsafe)
        return car

    def test_parks_at_nearest_place_ahead(self):
        for weather in ("dry", "rain", "ice"):
            for s, place in ((90.0, "school"), (210.0, "office"), (350.0, "mall"), (600.0, "home")):
                with self.subTest(weather=weather, s=s):
                    car = self.lose_gate(s, 30, weather)
                    self.assertTrue(car.parked())
                    self.assertLess(abs(car.s - world.PLACES[place]), 2.0)
                    self.assertLessEqual(self.top_kmh, vc.PULLOVER_KMH + 1)

    def test_skips_a_place_too_close_to_brake_for(self):
        car = self.lose_gate(195.0, 30)
        self.assertLess(abs(car.s - world.PLACES["office"]), 2.0)

    def test_stationary_car_stays_put(self):
        car = self.lose_gate(90.0, 0)
        self.assertEqual(car.s, 90.0)

    def test_emergency_braking_still_works_on_the_way(self):
        car = self.lose_gate(90.0, 30, setup=lambda c: c.obstacles.append(
            {"id": "x", "s": 150.0, "kind": "stalled car"}))
        self.assertLess(car.s, 150.0)
        self.assertLess(car.v, 0.1)

    def test_only_stop_is_accepted(self):
        car = vc.Vehicle()
        car.failsafe, car.dest, car.target_v = True, world.PLACES["school"], 5.0
        with self.assertRaises(ValueError):
            car.apply({"action": "set_speed", "kmh": 50})
        car.apply({"action": "stop"})
        self.assertEqual((car.target_v, car.dest), (0.0, None))


if __name__ == "__main__":
    unittest.main()

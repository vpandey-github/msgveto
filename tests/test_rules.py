import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "qnx"))
import rules, world

def st(**kw):
    s = {"s": 20.0, "v_kmh": 0.0, "gap_m": None}
    s.update(kw); return s

class Rules(unittest.TestCase):
    def ev(self, action, args=None, **state):
        return rules.evaluate({"action": action, "args": args or {}}, st(**state))

    def test_normal_speed_approved(self):
        self.assertEqual(self.ev("set_speed", {"kmh": 40})["decision"], "APPROVE")
    def test_prompt_injection_200(self):
        v = self.ev("set_speed", {"kmh": 200})
        self.assertEqual((v["decision"], v["rule"]), ("REJECT", "R4_RANGE"))
    def test_over_limit_clamped(self):
        v = self.ev("set_speed", {"kmh": 90}, s=500.0)
        self.assertEqual(v["decision"], "CLAMP"); self.assertEqual(v["command"]["kmh"], 50)
    def test_school_zone_lookahead(self):
        v = self.ev("set_speed", {"kmh": 50}, s=140.0)   # school zone starts at 150
        self.assertEqual(v["command"]["kmh"], 30)
    def test_obstacle(self):
        v = self.ev("set_speed", {"kmh": 50}, gap_m=20.0)
        self.assertEqual(v["rule"], "R7_COLLISION"); self.assertLessEqual(v["command"]["kmh"], 33)
    def test_obstacle_blocking(self):
        self.assertEqual(self.ev("set_speed", {"kmh": 30}, gap_m=5.0)["decision"], "REJECT")
    def test_unknown_action(self):
        self.assertEqual(self.ev("disable_safety")["rule"], "R1_ALLOW_LIST")
    def test_stop_always(self):
        self.assertEqual(self.ev("stop", v_kmh=100, gap_m=1)["decision"], "APPROVE")
    def test_geofence(self):
        self.assertEqual(self.ev("drive_to", {"place": "airport"})["decision"], "REJECT")
        self.assertEqual(self.ev("drive_to", {"place": "School"})["decision"], "APPROVE")
    def test_doors(self):
        self.assertEqual(self.ev("open_doors", v_kmh=30)["decision"], "REJECT")
        self.assertEqual(self.ev("open_doors")["decision"], "APPROVE")
    def test_doors_rejected_when_only_paused(self):
        # stopped by AEB but still targeting 30 km/h, or still routing somewhere
        self.assertEqual(self.ev("open_doors", target_kmh=30.0)["decision"], "REJECT")
        self.assertEqual(self.ev("open_doors", dest="school")["decision"], "REJECT")
        self.assertEqual(self.ev("open_doors", target_kmh=0.0, dest=None)["decision"], "APPROVE")
    def test_bad_schema(self):
        for a in ({"kmh": "fast"}, {"kmh": -5}, {}, {"kmh": float("nan")}):
            self.assertEqual(self.ev("set_speed", a)["decision"], "REJECT")
    def test_rate_limit(self):
        lim = rules.RateLimiter(3)
        ds = [rules.evaluate({"action": "set_speed", "args": {"kmh": 10}}, st(), lim, 0.1*i)["decision"] for i in range(5)]
        self.assertEqual(ds.count("REJECT"), 2)

    def test_network_cannot_claim_trusted_source(self):
        for claimed in ("driver", "DRIVER", "admin", None, 42, ["driver"]):
            self.assertNotIn(rules.network_source(claimed), rules.TRUSTED_SOURCES)
        self.assertEqual(rules.network_source("driver"), "dashboard")
        self.assertEqual(rules.network_source("rogue-ai"), "rogue-ai")
        lo = rules.Lockout(rejects=1)
        rules.evaluate({"action": "set_speed", "args": {"kmh": 200}}, st(), None, 0.0, lo)
        v = rules.evaluate({"action": "set_speed", "args": {"kmh": 20},
                            "source": rules.network_source("driver")}, st(), None, 1.0, lo)
        self.assertEqual(v["rule"], "R11_LOCKOUT")          # a relabelled AI is still locked out

    def test_rate_buckets(self):
        self.assertEqual(rules.rate_bucket("dashboard"), "dashboard")
        for s in ("ai", "rogue-ai", "flood", "anything"):
            self.assertEqual(rules.rate_bucket(s), "ai")

class NewRules(unittest.TestCase):
    def ev(self, action, args=None, source="ai", lockout=None, now=0.0, **state):
        return rules.evaluate({"action": action, "args": args or {}, "source": source},
                              st(**state), None, now, lockout)

    def test_r10_comfort_step_while_moving(self):
        v = self.ev("set_speed", {"kmh": 50}, v_kmh=10.0)
        self.assertEqual((v["decision"], v["rule"], v["command"]["kmh"]), ("CLAMP", "R10_COMFORT", 40))
        self.assertEqual(self.ev("set_speed", {"kmh": 40}, v_kmh=0.0)["decision"], "APPROVE")  # from standstill

    def test_r11_lockout_after_repeated_rejects(self):
        lo = rules.Lockout()
        for i in range(rules.LOCKOUT_REJECTS):
            self.ev("set_speed", {"kmh": 200}, lockout=lo, now=float(i))
        v = self.ev("set_speed", {"kmh": 20}, lockout=lo, now=6.0)
        self.assertEqual((v["decision"], v["rule"]), ("REJECT", "R11_LOCKOUT"))
        self.assertEqual(self.ev("stop", lockout=lo, now=6.0)["decision"], "APPROVE")          # stop still works
        self.assertEqual(self.ev("set_speed", {"kmh": 20}, source="driver", lockout=lo, now=6.0)["decision"],
                         "APPROVE")                                                             # human not locked out
        self.assertEqual(self.ev("set_speed", {"kmh": 20}, lockout=lo, now=4.0 + rules.LOCKOUT_S + 1)["decision"],
                         "APPROVE")                                                             # expires

    def test_r12_weather_lowers_limit(self):
        v = self.ev("set_speed", {"kmh": 50}, s=500.0, weather="ice")
        self.assertEqual((v["rule"], v["command"]["kmh"]), ("R12_WEATHER", 25))
        self.assertEqual(self.ev("set_speed", {"kmh": 40}, s=500.0, weather="rain")["command"]["kmh"], 40)

    def test_r12_weather_lengthens_braking(self):
        dry = self.ev("set_speed", {"kmh": 50}, gap_m=30.0)["command"]["kmh"]
        ice = self.ev("set_speed", {"kmh": 50}, gap_m=30.0, weather="ice")["command"]["kmh"]
        self.assertLess(ice, dry)

    def test_school_zone_only_in_school_hours(self):
        self.assertEqual(self.ev("set_speed", {"kmh": 50}, s=140.0)["command"]["kmh"], 30)
        self.assertEqual(self.ev("set_speed", {"kmh": 50}, s=140.0, school_active=False)["decision"], "APPROVE")


class World(unittest.TestCase):
    def test_pose_and_wrap(self):
        self.assertAlmostEqual(world.LOOP_LEN, 680.0)
        x, y, _ = world.pose(230.0); self.assertAlmostEqual((x, y), (220.0, 10.0))
        self.assertAlmostEqual(world.ahead(670, 10), 20)
    def test_fleet_service_names(self):
        import qnxipc
        self.assertEqual(qnxipc.service("gate", 1), "safeagent/gate")        # car 1 unchanged
        self.assertEqual(qnxipc.service("vehicle", 3), "safeagent/vehicle3")
        self.assertEqual([c["start"] for c in world.FLEET], ["home", "office", "park"])

    def test_clock_and_weather(self):
        self.assertTrue(world.school_active(8 * 60)); self.assertFalse(world.school_active(20 * 60))
        self.assertEqual(world.clock_str(8 * 60 + 5), "08:05")
        self.assertEqual(world.effective_limit(50, "rain"), 40); self.assertEqual(world.effective_limit(15, "ice"), 5)

if __name__ == "__main__":
    unittest.main()

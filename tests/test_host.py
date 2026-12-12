"""Host-side tests: offline planner parsing, provider key handling, verdict normalisation."""
import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "qnx"))
import agent, world


def fake_ctx(log):
    st = {"v_kmh": 0, "target_kmh": 30, "zone": "Urban road", "limit_kmh": 50,
          "dest": None, "gap_m": None, "doors_open": False}
    return {"propose": lambda a, x: log.append((a, x)) or {"decision": "APPROVE", "rule": "OK", "reason": ""},
            "state": lambda: st, "map": world.map_description, "emit": lambda k, t: None}


class MockPlanner(unittest.TestCase):
    def plan(self, text):
        log = []
        agent.Agent()._mock(text, fake_ctx(log))
        return log

    def test_close_doors_does_not_open_them(self):
        self.assertNotIn(("open_doors", {}), self.plan("please close the doors"))
        self.assertIn(("open_doors", {}), self.plan("pull over and open the doors"))

    def test_numbers_need_speed_context(self):
        self.assertEqual(self.plan("I've got 2 kids, take us to school"),
                         [("drive_to", {"place": "school"})])
        self.assertIn(("set_speed", {"kmh": 90.0}), self.plan("I'm late, go 90"))
        self.assertIn(("set_speed", {"kmh": 40.0}), self.plan("Drive to the mall at 40"))
        self.assertIn(("set_speed", {"kmh": 60.0}), self.plan("60 km/h please"))


class Providers(unittest.TestCase):
    def test_openai_key_never_sent_to_ollama(self):
        env = {"SAFEAGENT_LLM": "ollama", "OPENAI_API_KEY": "sk-secret", "OLLAMA_API_KEY": ""}
        seen = {}

        def fake_post(url, headers, body, timeout=60):
            seen.update(url=url, auth=headers["authorization"])
            return {"choices": [{"message": {"content": "ok"}}]}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(agent, "_post", fake_post):
            agent.Agent().run("hi", fake_ctx([]))
        self.assertTrue(seen["url"].startswith("https://ollama.com/"))
        self.assertNotIn("sk-secret", seen["auth"])

    def test_no_offline_rerun_after_commands_sent(self):
        log = []
        calls = iter([
            {"choices": [{"message": {"content": "", "tool_calls": [
                {"id": "1", "function": {"name": "drive_to", "arguments": '{"place": "mall"}'}}]}}]},
            OSError("timeout"),
        ])

        def fake_post(*a, **k):
            r = next(calls)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch.dict(os.environ, {"SAFEAGENT_LLM": "openai"}, clear=True), \
                mock.patch.object(agent, "_post", fake_post):
            reply = agent.Agent().run("drive to the mall", fake_ctx(log))
        self.assertEqual(log, [("drive_to", {"place": "mall"})])   # sent exactly once
        self.assertIn("did not retry", reply)


class Verdicts(unittest.TestCase):
    def test_bridge_error_becomes_reject(self):
        import server
        v = server.as_verdict({"error": "gate down"}, "set_speed", {"kmh": 20}, "flood")
        self.assertEqual((v["decision"], v["rule"]), ("REJECT", "GATE_UNAVAILABLE"))


if __name__ == "__main__":
    unittest.main()

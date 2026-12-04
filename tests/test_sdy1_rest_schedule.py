"""Fixed rest from Smart Checksheet: schedule parsing, rest by the clock, timer pause. Hardware and MQTT are mocked."""
import ast
import os
import sys
import threading
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import sdy_rest_schedule as rest_schedule
from sdy_downtime_session import empty_session, transition, pause, resume, derived_mode

MIN = 60000


def schedule(shift_id="S1", windows=((100 * MIN, 145 * MIN),), line="SDY1"):
    return {"line_code": line, "shift_id": shift_id, "schedule_id": "abc",
            "windows": [{"start_ms": a, "end_ms": b} for a, b in windows]}


class RestScheduleTests(unittest.TestCase):
    def test_parse_checks_line_and_windows(self):
        parsed = rest_schedule.parse_schedule(schedule(), "SDY1")
        self.assertEqual(parsed, {"shift_id": "S1", "schedule_id": "abc", "windows": [[100 * MIN, 145 * MIN]]})
        for bad in (schedule(line="ZZ9"), {**schedule(), "windows": [{"start_ms": 5, "end_ms": 5}]},
                    {**schedule(), "shift_id": ""}, {**schedule(), "windows": "x"}, "text"):
            with self.assertRaises(ValueError):
                rest_schedule.parse_schedule(bad, "SDY1")

    def test_rest_starts_and_ends_by_the_clock_only_for_its_own_shift(self):
        held = rest_schedule.parse_schedule(schedule(), "SDY1")
        rest, change = rest_schedule.rest_step(None, held, "S1", 99 * MIN)
        self.assertIsNone(change)
        rest, change = rest_schedule.rest_step(rest, held, "S1", 100 * MIN)
        self.assertEqual((change, rest["end_ms"]), ("start", 145 * MIN))
        rest, change = rest_schedule.rest_step(rest, held, "S1", 120 * MIN)
        self.assertIsNone(change)
        rest, change = rest_schedule.rest_step(rest, held, "S1", 145 * MIN)
        self.assertEqual((change, rest["active"]), ("end", False))
        self.assertIsNone(rest_schedule.rest_step(None, held, "S2", 110 * MIN)[1], "another shift's schedule is ignored")
        self.assertIsNone(rest_schedule.rest_step(None, held, "NO PROD", 110 * MIN)[1])

    def test_timer_paused_for_rest_leaves_the_rest_out(self):
        state, _ = transition(empty_session(), {"action": "start", "revision": 0, "data": {"downtimeCategory": "Planned Stop", "presetTime": 60}}, 0, "S1")
        state = pause(state, 30 * MIN)
        self.assertEqual(state["paused_at"], 30 * MIN)
        self.assertEqual(pause(state, 31 * MIN)["paused_at"], 30 * MIN, "pausing twice keeps the first time")
        state = resume(state, 75 * MIN)
        self.assertEqual((state["paused_ms"], state["paused_at"]), (45 * MIN, None))
        self.assertEqual(state["target_ms"], 105 * MIN, "a 60-minute countdown moves on by the 45-minute rest")
        state, effects = transition(state, {"action": "stop", "revision": state["revision"], "session_id": state["id"]}, 90 * MIN, "S1")
        self.assertEqual(state["elapsed_ms"], 45 * MIN)
        state, effects = transition(state, {"action": "log", "revision": state["revision"], "session_id": state["id"], "data": {"actionTaken": "Done"}}, 91 * MIN, "S1")
        self.assertEqual(effects["log"]["durationMinutes"], 45)
        self.assertEqual(effects["log"]["remarks"], "Paused 45 min for rest")

    def test_stop_during_rest_counts_up_to_the_rest_only(self):
        state, _ = transition(empty_session(), {"action": "start", "revision": 0, "data": {"downtimeCategory": "Machine", "machineIssue": "Jam"}}, 0, "S1")
        state = pause(state, 10 * MIN)
        state, _ = transition(state, {"action": "stop", "revision": state["revision"], "session_id": state["id"]}, 20 * MIN, "S1")
        self.assertEqual((state["elapsed_ms"], state["paused_ms"]), (10 * MIN, 10 * MIN))


SCRIPT_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "sdy1.py")


class TrackerRestTests(unittest.TestCase):
    def load(self, shift_id="S1"):
        with open(SCRIPT_PATH, encoding="utf-8") as source:
            tree = ast.parse(source.read())
        names = {"apply_rest_schedule", "after_rest_mode", "receive_rest_schedule", "process_downtime_command", "finish_due_downtime", "reset_shift_data"}
        ns = {"rest_schedule": rest_schedule, "rest_state": rest_schedule.empty_rest(), "rest_schedule_data": None,
              "downtime_session": empty_session(), "downtime_transition": transition, "pause_downtime": pause,
              "resume_downtime": resume, "derived_mode": derived_mode, "current_mode": "NORMAL", "force_delay": False,
              "current_shift": {"shift_id": shift_id}, "shift_state_lock": threading.RLock(), "LINE_CODE": "SDY1",
              "MODE_NORMAL": "NORMAL", "MODE_REST": "REST", "checkpoint_runtime_state": lambda **kw: True,
              "record_downtime": lambda log: None, "reset_production_runtime_counters": lambda: None, "clear_shift_entry_window": lambda: None, "datetime": __import__("datetime").datetime,
              "time": SimpleNamespace(time=lambda: 0), "mqtt_client": SimpleNamespace(publish=lambda *a, **kw: None)}
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names], type_ignores=[]), SCRIPT_PATH, "exec"), ns)
        return ns

    def command(self, ns, action, data=None):
        s = ns["downtime_session"]
        return ns["process_downtime_command"]({"action": action, "revision": s["revision"], "session_id": s["id"], "data": data or {}})

    def test_rest_pauses_a_planned_stop_and_returns_to_it(self):
        ns = self.load()
        self.assertTrue(ns["receive_rest_schedule"](schedule()))
        self.assertFalse(ns["receive_rest_schedule"](schedule(line="ZZ9")))
        self.assertEqual(self.command(ns, "start", {"downtimeCategory": "Planned Stop"})["error"], "")
        self.assertEqual(ns["current_mode"], "PLANNED STOP")
        ns["apply_rest_schedule"](100 * MIN)
        self.assertEqual(ns["current_mode"], "REST")
        self.assertIsNotNone(ns["downtime_session"]["paused_at"])
        self.assertEqual(ns["after_rest_mode"](), "PLANNED STOP")
        self.assertIn("after rest", self.command(ns, "start", {"downtimeCategory": "Machine", "machineIssue": "x"})["error"])
        self.assertIn("fixed rest", self.command(ns, "mode", {"mode": "NORMAL"})["error"])
        ns["apply_rest_schedule"](145 * MIN)
        self.assertEqual(ns["current_mode"], "PLANNED STOP")
        self.assertEqual(ns["downtime_session"]["paused_ms"], 45 * MIN)

    def test_timer_stopped_during_rest_keeps_rest_then_normal(self):
        ns = self.load()
        ns["receive_rest_schedule"](schedule())
        self.command(ns, "start", {"downtimeCategory": "Machine", "machineIssue": "Jam"})
        ns["apply_rest_schedule"](100 * MIN)
        self.assertEqual(self.command(ns, "stop")["error"], "")
        self.assertEqual(ns["current_mode"], "REST", "stopping the timer does not end rest")
        ns["apply_rest_schedule"](145 * MIN)
        self.assertEqual(ns["current_mode"], "NORMAL")

    def test_new_shift_during_rest_starts_in_normal(self):
        # 2026-12-04: the day shift's 16:15-16:30 rest was running when the night form came at 16:27; the night shift stayed in REST.
        ns = self.load()
        ns["receive_rest_schedule"](schedule())
        ns["apply_rest_schedule"](100 * MIN)
        self.assertEqual(ns["current_mode"], "REST")
        ns["reset_shift_data"](save_checkpoint=False)
        self.assertEqual((ns["current_mode"], ns["rest_state"]["active"]), ("NORMAL", False))
        ns["current_shift"]["shift_id"] = "S2"
        ns["receive_rest_schedule"](schedule(shift_id="S2", windows=((300 * MIN, 345 * MIN),)))
        ns["apply_rest_schedule"](110 * MIN)
        self.assertEqual(ns["current_mode"], "NORMAL")

    def test_rest_with_no_fixed_rest_running_goes_back_to_normal(self):
        ns = self.load()
        ns["receive_rest_schedule"](schedule())
        ns["current_mode"] = "REST"  # restored from a checkpoint saved while stuck
        ns["apply_rest_schedule"](10 * MIN)
        self.assertEqual(ns["current_mode"], "NORMAL")
        ns["apply_rest_schedule"](100 * MIN)
        self.assertEqual(ns["current_mode"], "REST", "the real fixed rest still starts")
        ns["apply_rest_schedule"](120 * MIN)
        self.assertEqual(ns["current_mode"], "REST", "and is not cut short")

    def test_manual_rest_without_a_schedule_is_left_alone(self):
        ns = self.load()
        ns["current_mode"] = "REST"
        ns["apply_rest_schedule"](10 * MIN)
        self.assertEqual(ns["current_mode"], "REST")

    def test_without_a_schedule_nothing_changes(self):
        ns = self.load()
        ns["apply_rest_schedule"](100 * MIN)
        self.assertEqual(ns["current_mode"], "NORMAL")


if __name__ == "__main__":
    unittest.main()

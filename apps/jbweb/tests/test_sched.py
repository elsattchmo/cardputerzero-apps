import asyncio
import os
import time
import unittest

from jbweb.sched import Sched, next_run, parse_action, parse_when
from tests.test_ctl import STATUS
from tests.test_modules import Base, jcall
from tests.util import until


def ts(y, mo, d, h=0, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


class TZ(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/London"
        time.tzset()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old
        time.tzset()


class NextRunTest(TZ):
    def nr(self, when, now):
        return next_run(*parse_when(when), now)

    def test_daily_across_midnight(self):  # Thu 2026-11-26
        self.assertEqual(self.nr("daily 07:00", ts(2026, 11, 26, 6)), ts(2026, 11, 26, 7))
        self.assertEqual(self.nr("daily 07:00", ts(2026, 11, 26, 7)), ts(2026, 11, 27, 7))  # strictly later
        self.assertEqual(self.nr("daily 07:00", ts(2026, 11, 26, 23, 59)), ts(2026, 11, 27, 7))

    def test_weekdays_skip_weekend(self):  # Fri 27, Sat 28, Sun 29, Mon 30
        mon = ts(2026, 11, 30, 9)
        self.assertEqual(self.nr("weekdays 09:00", ts(2026, 11, 27, 10)), mon)
        self.assertEqual(self.nr("weekdays 09:00", ts(2026, 11, 28, 12)), mon)
        self.assertEqual(self.nr("weekdays 09:00", ts(2026, 11, 29, 8)), mon)
        self.assertEqual(self.nr("weekdays 09:00", ts(2026, 11, 27, 8)), ts(2026, 11, 27, 9))

    def test_every(self):
        self.assertEqual(self.nr("every 15 min", 1000.0), 1900.0)

    def test_dst(self):
        # clocks go forward Sun 2026-03-29: Sat 04:00 -> Sun 03:00 is 22 real hours
        r = self.nr("daily 03:00", ts(2026, 3, 28, 4))
        self.assertEqual((r, r - ts(2026, 3, 28, 4)), (ts(2026, 3, 29, 3), 22 * 3600))
        now = ts(2026, 3, 28, 2)  # 01:30 does not exist on the 29th: still a later, sane time
        r = self.nr("daily 01:30", now)
        self.assertTrue(now < r < now + 26 * 3600)
        # clocks go back Sun 2026-10-25 (25 hour day)
        now = ts(2026, 10, 24, 12)
        r = self.nr("daily 01:30", now)
        self.assertEqual(time.localtime(r)[:5], (2026, 10, 25, 1, 30))

    def test_validation(self):
        for bad in ("daily 25:00", "hourly 10:00", "every 0 min", "every 99999 min", "daily 7:00", "daily 07:00 x", ""):
            with self.assertRaises(ValueError, msg=bad):
                parse_when(bad)
        self.assertEqual(parse_when("every 5 min"), ("every", {"min": 5}))
        known = ("health",)
        self.assertEqual(parse_action("jumpbox off", known), "jumpbox off")
        self.assertEqual(parse_action("module health check", known), "module health check")
        self.assertEqual(parse_action("report export", known), "report export")
        self.assertEqual(parse_action("jumpbox hotspot-only", known), "jumpbox hotspot-only")
        for bad in ("jumpbox on; reboot", "jumpbox", "rm -rf /", "module nope check", "jumpbox ap", "module health check x", 5):
            with self.assertRaises(ValueError, msg=bad):
                parse_action(bad, known)


class SchedTest(Base, TZ):
    known = {"jumpbox": ("JumpBox", False)}

    def loader(self, mid):
        import importlib
        return importlib.import_module("jbweb.modules." + mid).MODULE()

    def reply(self, line):
        return (STATUS if line == "status" else "OK -" if line == "profiles" else "OK").encode() + b"\n"

    async def asyncSetUp(self):
        TZ.setUp(self)
        await super().asyncSetUp()
        self.mods.load()
        self.now = ts(2026, 11, 26, 12)
        self.sched = Sched(self.app, self.mods, now=lambda: self.now)

    async def asyncTearDown(self):
        self.sched.close()
        await super().asyncTearDown()
        TZ.tearDown(self)

    async def test_crud_and_validation(self):
        p = self.port
        st, b = await jcall(p, "POST", "/api/sched", {"when": "daily 22:00", "action": "jumpbox off"})
        self.assertEqual(st, 200)
        sid = b["id"]
        self.assertIn(sid, self.sched.due)  # re-planned on change
        st, b = await jcall(p, "GET", "/api/sched")
        row = b[0]
        self.assertEqual((row["when"], row["action"], row["enabled"]), ("daily 22:00", "jumpbox off", True))
        self.assertEqual(row["next"], ts(2026, 11, 26, 22))
        for body in ({"when": "daily 99:00", "action": "jumpbox off"}, {"when": "daily 22:00", "action": "jumpbox on; reboot"},
                     {"when": "daily 22:00", "action": "x"}, {"when": "daily 22:00"}, {"action": "jumpbox on"}):
            self.assertEqual((await jcall(p, "POST", "/api/sched", body))[0], 400, body)
        st, _ = await jcall(p, "POST", "/api/sched/update", {"id": sid, "action": "bad"})
        self.assertEqual(st, 400)
        st, _ = await jcall(p, "POST", "/api/sched/update", {"id": sid, "when": "weekdays 06:30"})
        self.assertEqual(st, 200)
        self.assertEqual((await jcall(p, "GET", "/api/sched"))[1][0]["when"], "weekdays 06:30")
        st, _ = await jcall(p, "POST", "/api/sched/update", {"id": sid, "enabled": False})
        self.assertNotIn(sid, self.sched.due)
        self.assertEqual((await jcall(p, "POST", "/api/sched/update", {"id": 999, "enabled": True}))[0], 404)
        self.assertEqual((await jcall(p, "POST", "/api/sched/delete", {"id": sid}))[0], 200)
        self.assertEqual((await jcall(p, "GET", "/api/sched"))[1], [])

    async def test_quiet_hours_pair(self):
        p = self.port
        st, _ = await jcall(p, "POST", "/api/sched/quiet", {"start": "22:00", "end": "07:00"})
        self.assertEqual(st, 200)
        rows = (await jcall(p, "GET", "/api/sched"))[1]
        self.assertEqual([(r["when"], r["action"]) for r in rows],
                         [("daily 22:00", "jumpbox off"), ("daily 07:00", "jumpbox on")])
        self.assertEqual((await jcall(p, "POST", "/api/sched/quiet", {"start": "22:00", "end": "7pm"}))[0], 400)
        self.assertEqual(len((await jcall(p, "GET", "/api/sched"))[1]), 2)

    async def test_tick_runs_action_as_schedule(self):
        self.store.schedules().add("every", {"min": 5, "action": "jumpbox off"})
        self.sched.plan()
        due = self.now + 300
        self.assertEqual(list(self.sched.due.values()), [due])
        await self.sched.tick(now=due - 1)
        self.assertNotIn("off", self.lines())  # not due yet
        await self.sched.tick(now=due)
        self.assertIn("off", self.lines())
        row = self.store.log_get(kind="action")[0]
        self.assertEqual((row["who"], row["text"]), ("schedule", "every 5 min jumpbox off: ok"))
        self.assertEqual(list(self.sched.due.values()), [due + 300])

    async def test_ctl_error_logged(self):
        self.store.schedules().add("daily", {"at": "12:01", "action": "jumpbox ap on"})
        self.reply = lambda line: b"ERR busy\n" if line == "ap on" else b"OK\n"
        self.sched.plan()
        await self.sched.tick(now=self.sched.due[1])
        self.assertEqual(self.store.log_get(kind="action")[0]["text"], "daily 12:01 jumpbox ap on: busy")

    async def test_missed_runs_skipped(self):
        self.store.schedules().add("daily", {"at": "13:00", "action": "jumpbox on"})
        self.sched.plan()
        due = ts(2026, 11, 26, 13)
        await self.sched.tick(now=due + 121)  # woke from sleep: too late
        self.assertNotIn("on", self.lines())
        self.assertEqual(self.store.log_get()[0]["text"], "daily 13:00 jumpbox on: skipped (missed)")
        self.assertEqual(self.sched.due[1], ts(2026, 11, 27, 13))
        await self.sched.tick(now=ts(2026, 11, 27, 13) + 119)  # within grace: runs
        self.assertIn("on", self.lines())

    async def test_wait_capped_at_one_hour(self):
        self.store.schedules().add("daily", {"at": "23:00", "action": "jumpbox on"})
        self.sched.plan()
        self.assertEqual(self.sched.delay, 3600)
        self.store.schedules().add("every", {"min": 2, "action": "jumpbox on"})
        self.sched.plan()
        self.assertEqual(self.sched.delay, 120)

    async def test_disabled_and_unchanged_keep_due(self):
        a = self.store.schedules().add("every", {"min": 10, "action": "jumpbox on"})
        self.sched.plan()
        first = self.sched.due[a]
        self.now += 60
        self.sched.plan()  # nothing changed: an every-N timer must not slide
        self.assertEqual(self.sched.due[a], first)
        self.store.schedules().update(a, enabled=False)
        self.sched.plan()
        self.assertEqual(self.sched.due, {})

    async def test_module_check_and_module_off(self):
        self.store.schedules().add("daily", {"at": "12:01", "action": "module jumpbox check"})
        self.store.schedules().add("daily", {"at": "12:01", "action": "module health check"})
        self.sched.plan()
        await self.sched.tick(now=ts(2026, 11, 26, 12, 1))
        got = sorted(r["text"] for r in self.store.log_get(kind="action"))
        self.assertEqual(got, ["daily 12:01 module health check: module is off", "daily 12:01 module jumpbox check: ok"])

    async def test_log_failure_does_not_stop_scheduler(self):
        self.store.schedules().add("every", {"min": 5, "action": "jumpbox on"})
        self.sched.plan()
        due = self.now + 300

        def boom(*a, **k):
            raise RuntimeError("disk full")
        self.store.log = boom
        await self.sched.tick(now=due)  # must not raise
        self.assertIsNotNone(self.sched.timer)
        self.assertEqual(list(self.sched.due.values()), [due + 300])

    async def test_plan_during_tick_runs_once(self):
        import threading
        sc = self.store.schedules()
        sc.add("every", {"min": 5, "action": "jumpbox on"})
        sc.add("every", {"min": 5, "action": "jumpbox off"})
        self.sched.plan()
        due = self.now + 300
        self.now = due
        ran, gate = [], threading.Event()

        def slow(action):
            ran.append(action)
            gate.wait(2)
            return "ok"
        self.sched._run = slow
        t = asyncio.create_task(self.sched.tick())
        await asyncio.sleep(0.05)
        self.sched.plan()  # a POST arrives while the first action is still running
        await asyncio.sleep(0.05)
        gate.set()
        await t
        await asyncio.sleep(0.05)
        self.assertEqual(sorted(ran), ["jumpbox off", "jumpbox on"])
        self.assertEqual(sorted(self.sched.due.values()), [due + 300] * 2)

    async def test_clock_step_back_recomputes(self):
        self.store.schedules().add("every", {"min": 10, "action": "jumpbox on"})
        self.sched.plan()
        self.now -= 3 * 3600
        self.sched.plan()
        self.assertEqual(list(self.sched.due.values()), [self.now + 600])
        first = list(self.sched.due.values())[0]
        self.now -= 60  # a small step back keeps the plan
        self.sched.plan()
        self.assertEqual(list(self.sched.due.values()), [first])

    async def test_hotspot_only_runs_both_lines_in_order(self):
        self.store.schedules().add("daily", {"at": "12:01", "action": "jumpbox hotspot-only"})
        self.sched.plan()
        self.fake.got.clear()
        await self.sched.tick(now=ts(2026, 11, 26, 12, 1))
        ctl = [l for l in self.lines() if l in ("ap on", "routing off")]
        self.assertEqual(ctl, ["ap on", "routing off"])
        self.assertEqual(self.store.log_get(kind="action")[0]["text"], "daily 12:01 jumpbox hotspot-only: ok")

    async def test_hotspot_only_stops_at_first_error(self):
        self.store.schedules().add("daily", {"at": "12:01", "action": "jumpbox hotspot-only"})
        self.reply = lambda line: b"ERR busy\n" if line == "ap on" else b"OK\n"
        self.sched.plan()
        self.fake.got.clear()
        await self.sched.tick(now=ts(2026, 11, 26, 12, 1))
        self.assertNotIn("routing off", self.lines())
        self.assertEqual(self.store.log_get(kind="action")[0]["text"], "daily 12:01 jumpbox hotspot-only: busy")

    async def test_plan_failure_in_tick_retries(self):
        self.store.schedules().add("every", {"min": 5, "action": "jumpbox on"})
        self.sched.plan()
        due = self.now + 300
        orig, calls = self.sched.plan, []

        def flaky(now=None):
            calls.append(now)
            if len(calls) == 1:
                raise RuntimeError("database is locked")
            return orig(now)
        self.sched.plan = flaky
        self.sched.retry = 0.05
        await self.sched.tick(now=due)  # must not raise
        self.assertIsNotNone(self.sched.timer)  # the retry is armed
        await until(lambda: len(calls) == 2)
        self.assertEqual(list(self.sched.due.values()), [self.now + 300])

    async def test_no_rearm_after_close(self):
        self.store.schedules().add("every", {"min": 5, "action": "jumpbox on"})
        self.sched.plan()
        self.assertIsNotNone(self.sched.timer)
        self.sched.close()
        self.sched.plan()
        self.assertIsNone(self.sched.timer)

    async def test_cancelled_tick_after_close_does_not_rearm(self):
        import threading
        self.store.schedules().add("every", {"min": 5, "action": "jumpbox on"})
        self.sched.plan()
        ran, gate = [], threading.Event()

        def slow(action):
            ran.append(action)
            gate.wait(5)
            return "ok"
        self.sched._run = slow
        t = asyncio.create_task(self.sched.tick(now=self.now + 300))
        await until(lambda: ran)
        self.sched.close()  # shutdown: close, then the running task is cancelled
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        gate.set()
        self.assertIsNone(self.sched.timer)


if __name__ == "__main__":
    unittest.main()

import asyncio
import os
import unittest

from jbweb.modules import Module
from jbweb.power import Power
from tests.test_modules import Base, Ticker, jcall, call
from tests.util import until


class Heavy(Ticker):
    id, title, heavy = "heavy", "Heavy", True


class PowerBase(Base):
    known = {"tick": ("Tick", False), "heavy": ("Heavy", True)}

    def loader(self, mid):
        return Ticker() if mid == "tick" else Heavy()

    def reply(self, line):
        return b"ERR nope\n" if line == "set cpu_governor conservative" else (b"OK 60\n" if line.startswith("get ") else b"OK\n")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bat = os.path.join(self.d.name, "bat")
        os.makedirs(self.bat)
        self.exits = []
        self.mods.load()
        self.power = Power(self.app, self.mods, battery_path=self.bat, exit_fn=self.exits.append, restart_delay=0.1)
        self.bat_set(capacity=50, current_now=-300000)

    def bat_set(self, **kw):
        for k, v in kw.items():
            with open(os.path.join(self.bat, k), "w") as f:
                f.write(str(v))

    def saver_log(self):
        return [r["text"] for r in self.store.log_get() if r["kind"] == "power"]


class PowerTest(PowerBase):
    async def test_saver_triggers_and_restores_with_hysteresis(self):
        await self.power.evaluate()
        self.assertEqual((self.app.interval_mult, "heavy" in self.mods.live), (1, True))  # 50% is above 25
        self.bat_set(capacity=20)
        await self.power.evaluate()
        self.assertEqual(self.app.interval_mult, 4)
        self.assertNotIn("heavy", self.mods.live)
        self.assertIn("tick", self.mods.live)
        self.assertTrue(self.store.get("mod.heavy.enabled", True))  # persisted flag untouched
        self.assertFalse(self.mods.turned_off)
        self.bat_set(capacity=29)
        await self.power.evaluate()
        self.assertEqual(self.app.interval_mult, 4)  # below saver_pct + 5: still on
        self.bat_set(capacity=30)
        await self.power.evaluate()
        self.assertEqual((self.app.interval_mult, "heavy" in self.mods.live), (1, True))
        self.assertEqual(len(self.saver_log()), 2)

    async def test_charging_restores_and_does_not_trigger(self):
        self.bat_set(capacity=10, current_now=200000)
        await self.power.evaluate()
        self.assertEqual(self.app.interval_mult, 1)
        self.bat_set(current_now=-200000, status="Discharging")
        await self.power.evaluate()
        self.assertEqual(self.app.interval_mult, 4)
        self.bat_set(status="Charging")  # status disagrees with the sign: not discharging
        await self.power.evaluate()
        self.assertEqual((self.app.interval_mult, "heavy" in self.mods.live), (1, True))

    async def test_user_disabled_heavy_is_not_restored(self):
        self.bat_set(capacity=10)
        await self.power.evaluate()
        self.store.set("mod.heavy.enabled", False)
        self.bat_set(capacity=90)
        await self.power.evaluate()
        self.assertNotIn("heavy", self.mods.live)

    async def test_unreadable_battery_does_nothing_and_logs_once(self):
        os.remove(os.path.join(self.bat, "capacity"))
        for _ in range(3):
            await self.power.evaluate()
        self.assertEqual(self.app.interval_mult, 1)
        self.assertEqual(len(self.saver_log()), 1)

    async def test_multiplier_applies_through_every(self):
        mod = self.mods.live["tick"][0]
        await asyncio.sleep(0.1)
        self.app.interval_mult = 10000
        await asyncio.sleep(0.1)  # the pending 0.01 s timer fires once more, then waits 100 s
        n = mod.n
        await asyncio.sleep(0.2)
        self.assertLessEqual(mod.n, n + 1)

    async def test_dials_send_exact_ctl_lines(self):
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/power/settings",
                            {"screen_timeout": "120", "wlan_powersave": False, "cpu_governor": "powersave"})
        self.assertEqual(st, 200, b)
        self.assertEqual(sorted(self.lines()), ["set cpu_governor powersave", "set screen_timeout 120", "set wlan_powersave 0"])
        for bad in ({"screen_timeout": "45"}, {"cpu_governor": "performance"}, {"wlan_powersave": "1"}, {"nope": 1}):
            self.fake.got.clear()
            st, _ = await jcall(self.port, "POST", "/api/power/settings", bad)
            self.assertEqual((st, self.lines()), (400, []))
        st, b = await jcall(self.port, "POST", "/api/power/settings", {"cpu_governor": "conservative"})
        self.assertEqual((st, b["err"]), (409, "nope"))

    async def test_saver_settings_typed_and_validated(self):
        st, _ = await jcall(self.port, "POST", "/api/power/settings", {"saver_pct": 20, "saver_mult": 3, "saver_enabled": False})
        self.assertEqual(st, 200)
        self.assertEqual([self.store.get("power." + k) for k in ("saver_pct", "saver_mult", "saver_enabled")], [20, 3, False])
        for bad in ({"saver_pct": "20"}, {"saver_pct": 90}, {"saver_enabled": 1}):
            st, _ = await jcall(self.port, "POST", "/api/power/settings", bad)
            self.assertEqual(st, 400)
        self.bat_set(capacity=10)  # saver off: never triggers
        await self.power.evaluate()
        self.assertEqual(self.app.interval_mult, 1)

    async def test_get_power_and_runtime_estimate(self):
        st, b = await jcall(self.port, "GET", "/api/power")
        self.assertEqual(st, 200)
        self.assertEqual(b["battery"]["runtime"], {"kind": "unknown"})
        self.assertEqual(b["saver"]["values"], {"saver_enabled": True, "saver_pct": 25, "saver_mult": 4})
        self.assertEqual(b["dials"]["cpu_governor"], "60")
        self.assertEqual({m["id"] for m in b["modules"]}, {"tick", "heavy"})
        self.bat_set(charge_now=1000000, charge_full=2000000)  # 1000 mAh at 300 mA
        b = (await jcall(self.port, "GET", "/api/power"))[1]
        self.assertEqual(b["battery"]["runtime"], {"kind": "estimate", "minutes": 200})
        self.bat_set(time_to_empty_now=7200)
        b = (await jcall(self.port, "GET", "/api/power"))[1]
        self.assertEqual(b["battery"]["runtime"], {"kind": "reported", "minutes": 120})

    async def test_restart_flag_and_exit(self):
        self.assertFalse((await jcall(self.port, "GET", "/api/power"))[1]["restart_needed"])
        await jcall(self.port, "POST", "/api/modules/tick/enabled", {"on": False})
        self.assertTrue((await jcall(self.port, "GET", "/api/power"))[1]["restart_needed"])
        st, _, _ = await call(self.port, "POST", "/api/restart", {}, csrf=None)
        self.assertEqual((st, self.exits), (403, []))
        st, b = await jcall(self.port, "POST", "/api/restart", {})
        self.assertEqual((st, b), (200, {"ok": True}))  # the reply went out
        await until(lambda: self.exits == [75])  # non-zero so Restart=on-failure brings it back

    async def test_reschedule_is_immediate(self):
        mod = self.mods.live["tick"][0]
        self.app.interval_mult = 10000
        self.mods.reschedule()
        await asyncio.sleep(0.05)
        n = mod.n
        await asyncio.sleep(0.15)
        self.assertLessEqual(mod.n, n + 1)  # waiting 100 s now
        self.app.interval_mult = 1
        self.mods.reschedule()
        await until(lambda: mod.n > n + 3)

    async def test_transitions_and_mult_save_reschedule(self):
        calls = []
        self.mods.reschedule = lambda: calls.append(1)
        self.bat_set(capacity=10)
        await self.power.evaluate()
        self.bat_set(capacity=90)
        await self.power.evaluate()
        self.assertEqual(len(calls), 2)
        self.bat_set(capacity=10)
        await self.power.evaluate()
        await jcall(self.port, "POST", "/api/power/settings", {"saver_mult": 7})
        self.assertEqual((self.app.interval_mult, len(calls)), (7, 4))

    async def test_paused_by_saver(self):
        self.bat_set(capacity=10)
        await self.power.evaluate()
        by = {m["id"]: m for m in (await jcall(self.port, "GET", "/api/power"))[1]["modules"]}
        self.assertEqual((by["heavy"]["enabled"], by["heavy"]["paused"]), (False, "saver"))
        self.assertNotIn("paused", by["tick"])

    async def test_partial_dial_failure(self):
        self.fake.got.clear()
        st, b = await jcall(self.port, "POST", "/api/power/settings",
                            {"saver_pct": 20, "screen_timeout": "120", "cpu_governor": "conservative"})
        self.assertEqual(st, 409)
        self.assertEqual((b["err"], b["applied"], b["failed"]), ("nope", ["screen_timeout"], "cpu_governor"))
        self.assertEqual(self.store.get("power.saver_pct"), 20)

    async def test_sse_power_event(self):
        got = []

        class W:
            transport = type("T", (), {"get_write_buffer_size": lambda s: 0})()
            write = got.append
        w = W()
        self.app.sse.add(w)
        self.bat_set(capacity=10)
        await self.power.evaluate()
        self.app.sse.discard(w)
        self.assertTrue(got and got[0].startswith(b"event: power"))

    async def test_restart_needs_session(self):
        self.app.authenticate = lambda req: None
        st, _ = await jcall(self.port, "POST", "/api/restart", {})
        self.assertEqual((st, self.exits), (401, []))

    # Resume anyway: a module the saver paused runs again by hand until the saver next changes
    async def test_resume_anyway_runs_until_the_next_saver_change(self):
        self.bat_set(capacity=10)
        await self.power.evaluate()
        self.assertNotIn("heavy", self.mods.live)
        st, b = await jcall(self.port, "POST", "/api/power/resume", {"id": "heavy"})
        self.assertEqual((st, b.get("id")), (200, "heavy"))
        self.assertIn("heavy", self.mods.live)
        self.assertEqual(self.app.interval_mult, 4)  # the saver itself stays on
        self.assertNotIn("heavy", self.mods.paused)
        self.assertTrue(any("Heavy resumed by hand" in t for t in self.saver_log()))
        self.bat_set(capacity=30)
        await self.power.evaluate()  # saver off: nothing to restore for it, and no error
        self.assertIn("heavy", self.mods.live)
        self.assertNotIn("heavy", self.mods.errors)
        self.bat_set(capacity=10)
        await self.power.evaluate()  # the next time the saver comes on, it is paused again
        self.assertNotIn("heavy", self.mods.live)
        self.assertIn("heavy", self.mods.paused)

    async def test_resume_only_what_the_saver_paused(self):
        await self.power.evaluate()
        for body in ({"id": "heavy"}, {"id": "tick"}, {"id": "nope"}, {}):
            st, _ = await jcall(self.port, "POST", "/api/power/resume", body)
            self.assertIn(st, (400, 409), body)

    async def test_resume_needs_session(self):
        self.bat_set(capacity=10)
        await self.power.evaluate()
        self.app.authenticate = lambda req: None
        st, _ = await jcall(self.port, "POST", "/api/power/resume", {"id": "heavy"})
        self.assertEqual(st, 401)
        self.assertNotIn("heavy", self.mods.live)



class CriticalTest(PowerBase):
    """Critical battery: power off through the root helper after 3 low readings spanning 120 s, on battery only."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.t, self.up, self.verbs, self.fired, self.codes = 1000.0, 600.0, [], [], []
        self.power.now, self.power.uptime, self.power.alert_wait = (lambda: self.t), (lambda: self.up), 0
        self.app.system = type("S", (), {"_root_verb": lambda s, verb: self.verbs.append(verb) or (
            self.codes.pop(0) if self.codes else (0, "Powering off."))})()
        self.on_fire = None
        self.app.alerts = type("A", (), {"fire": lambda s, rule, text: self.fired.append((rule, text)) or (
            self.on_fire and self.on_fire())})()
        self.bat_set(capacity=3, current_now=-300000, status="Discharging")

    async def tick(self, dt=60):   # the production interval (Power.start: every 60 s)
        await self.power.evaluate()
        self.t += dt
        self.up += dt

    def crit_log(self):
        return [r["text"] for r in self.store.log_get() if r["kind"] == "power"]

    async def test_three_readings_over_120_s_then_powers_off_once(self):
        for _ in range(2):
            await self.tick()      # 0 s, 60 s: still waiting
        self.assertEqual(self.verbs, [])
        await self.tick()          # third reading, 120 s at 3 %
        self.assertEqual(self.verbs, ["poweroff"])
        self.assertEqual(self.fired, [("battery_critical", "Battery at 3%: cp0 is shutting down")])
        self.assertTrue(any("shutting down" in t for t in self.crit_log()))
        for _ in range(3):
            await self.tick()
        self.assertEqual(self.verbs, ["poweroff"])

    async def test_readings_close_together_are_not_enough(self):
        for _ in range(5):
            await self.tick(10)    # 5 readings over 40 s
        self.assertEqual(self.verbs, [])
        await self.tick()          # 50 s, 110 s: still under 120 s since the first
        await self.tick()
        self.assertEqual(self.verbs, [])
        await self.tick()          # 170 s
        self.assertEqual(self.verbs, ["poweroff"])

    async def test_one_good_reading_restarts_the_hold(self):
        await self.tick()
        await self.tick()
        self.bat_set(capacity=4)   # above 3 %
        await self.tick()
        self.bat_set(capacity=3)
        await self.tick()
        await self.tick()
        self.assertEqual(self.verbs, [])
        await self.tick()
        self.assertEqual(self.verbs, ["poweroff"])

    async def test_never_when_charging_full_or_unreadable(self):
        for kw in ({"current_now": 200000, "status": "Charging"}, {"current_now": 0, "status": "Full"},
                   {"current_now": -300000, "status": "Charging"}, {"current_now": 0, "status": "Not charging"}):
            self.bat_set(**kw)
            for _ in range(4):
                await self.tick()
        os.remove(os.path.join(self.bat, "capacity"))
        for _ in range(4):
            await self.tick()
        self.assertEqual((self.verbs, self.fired), ([], []))

    async def test_zero_percent_needs_a_low_voltage(self):
        self.bat_set(capacity=0)
        for _ in range(4):
            await self.tick()      # no voltage_now: a gauge that says 0 is not trusted
        self.bat_set(voltage_now=3900000)
        for _ in range(4):
            await self.tick()
        self.assertEqual(self.verbs, [])
        self.bat_set(voltage_now=3200000)
        for _ in range(3):
            await self.tick()
        self.assertEqual(self.verbs, ["poweroff"])

    async def test_waits_two_minutes_after_boot(self):
        self.up = 0
        for _ in range(3):
            await self.tick(30)    # readings at 0, 30, 60 s of uptime
        self.t += 120              # held long enough, but only 90 s since boot
        await self.tick(30)
        self.assertEqual(self.verbs, [])
        await self.tick()          # 120 s since boot
        self.assertEqual(self.verbs, ["poweroff"])

    async def test_unreadable_uptime_is_inactive_and_says_so_once(self):
        self.power.uptime = lambda: None
        for _ in range(5):
            await self.tick()
        self.assertEqual(self.verbs, [])
        self.assertEqual(sum("inactive" in t for t in self.crit_log()), 1)

    async def test_failed_poweroff_is_logged_and_tried_again(self):
        self.codes = [(1, "Access denied")]
        for _ in range(3):
            await self.tick()
        self.assertEqual(self.verbs, ["poweroff"])
        self.assertTrue(any("power off failed" in t and "Access denied" in t for t in self.crit_log()))
        await self.tick()          # still critical: the next check tries again
        self.assertEqual(self.verbs, ["poweroff", "poweroff"])

    async def test_alert_failure_does_not_block_a_retry(self):
        def boom():
            raise OSError("ntfy down")
        self.on_fire = boom
        for _ in range(3):
            await self.tick()
        self.assertEqual(self.verbs, [])
        self.assertTrue(any("ntfy down" in t for t in self.crit_log()))
        self.on_fire = None
        await self.tick()
        self.assertEqual(self.verbs, ["poweroff"])

    async def test_plugged_in_before_the_call_cancels(self):
        self.on_fire = lambda: self.bat_set(current_now=400000, status="Charging")
        for _ in range(3):
            await self.tick()
        self.assertEqual(self.verbs, [])
        self.assertTrue(any("cancelled" in t for t in self.crit_log()))

    async def test_setting_off_and_threshold(self):
        st, _ = await jcall(self.port, "POST", "/api/power/settings", {"crit_enabled": False})
        self.assertEqual(st, 200)
        for _ in range(4):
            await self.tick()
        self.assertEqual(self.verbs, [])
        for bad in ({"crit_pct": 3}, {"crit_pct": "4"}, {"crit_enabled": "yes"}):
            self.assertEqual((await jcall(self.port, "POST", "/api/power/settings", bad))[0], 400)
        await jcall(self.port, "POST", "/api/power/settings", {"crit_enabled": True, "crit_pct": "2"})
        for _ in range(4):
            await self.tick()
        self.assertEqual(self.verbs, [])   # 3 % is above 2 %
        b = (await jcall(self.port, "GET", "/api/power"))[1]
        self.assertEqual(b["critical"]["values"], {"crit_enabled": True, "crit_pct": "2"})

    async def test_acts_in_low_power_mode(self):
        self.app.low_power = True
        for _ in range(3):
            await self.tick()
        self.assertEqual(self.verbs, ["poweroff"])


if __name__ == "__main__":
    unittest.main()

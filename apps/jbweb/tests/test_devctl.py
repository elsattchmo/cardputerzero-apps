"""Device controls (devctl.py): the power source from the gauge, the root helper's usb-replug and cam-off/cam-on verbs
(port 1 refused, mounted/shared refused, the unbind ids kept), the camera switch (module refusal, restart, re-applied
at start), low-power mode (governor, Wi-Fi power save, camera, heavy modules; put back; the schedule's edges; the
screen app's socket line), the PIN routes (fresh password, validation, never a hash) and CSRF on every POST.

No GPIO is read for the power source: the schematic's M5IOE1 power pins are the board revision (PYG2), the power switch
(PYG5) and the power latch (PYG14, an output), none of them "plugged in" (devctl.py's docstring)."""
import asyncio
import os
import shutil
import subprocess
import tempfile
import unittest

from jbweb.devctl import DevCtl, in_window, power_source
from jbweb.power import Power
from tests.test_camera import CamBase
from tests.test_modules import call, jcall
from tests.util import until

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(APP, "packaging", "jbweb-script")
HUBIF = "devices/1-1/1-1:1.0"


def wr(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def rd(path):
    with open(path) as f:
        return f.read()


class PowerSourceTest(unittest.TestCase):
    def test_states(self):
        f = lambda st, ua, pct="98": power_source({"capacity": pct, "current_now": ua, "status": st})
        self.assertEqual(f("Not charging", "0"), {"state": "full", "pct": 98, "sure": False,
                                                 "text": "Plugged in · full · 98% (probably)"})
        self.assertEqual(f("Charging", "350000", "60")["text"], "Plugged in · charging · 60%")
        self.assertEqual(f("Unknown", "120000")["state"], "charging")   # current in: charging whatever the status says
        self.assertEqual(f("Full", "-20000")["state"], "full")
        self.assertEqual(f("Discharging", "-540000", "80")["text"], "On battery · 80% (probably)")
        self.assertEqual(f("Not charging", "-400000")["state"], "battery")   # drawing 400 mA: not on the charger
        self.assertEqual(f("Unknown", "0")["state"], "unknown")
        self.assertEqual(power_source({"capacity": None, "current_now": None, "status": None})["text"], "Power source unknown")

    def test_window(self):
        self.assertTrue(in_window("23:00", "22:00", "06:00") and in_window("05:59", "22:00", "06:00"))
        self.assertFalse(in_window("06:00", "22:00", "06:00") or in_window("12:00", "22:00", "06:00"))
        self.assertTrue(in_window("13:00", "12:30", "14:00") and not in_window("14:00", "12:30", "14:00"))
        self.assertFalse(in_window("10:00", "10:00", "10:00"))


@unittest.skipUnless(shutil.which("sh") and shutil.which("awk"), "needs a POSIX shell")
class HelperTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        T = self.T = self.t.name
        self.usb, self.blk, self.mounts, self.out = (os.path.join(T, x) for x in ("usb", "blk", "mounts", "out"))
        for p in (1, 2, 3, 4):
            wr(os.path.join(self.usb, HUBIF, "1-1-port%d" % p, "disable"), "0\n")
        os.makedirs(os.path.join(self.usb, "drivers/usbip-host"))
        disk = os.path.join(T, "sys/devices/platform/soc/3f980000.usb/usb1/1-1/1-1.3/1-1.3:1.0/host0/block/sda")
        wr(os.path.join(disk, "dev"), "8:0\n")
        wr(os.path.join(disk, "sda1/dev"), "8:1\n")
        os.makedirs(self.blk)
        os.symlink(disk, os.path.join(self.blk, "sda"))
        os.symlink(disk + "/sda1", os.path.join(self.blk, "sda1"))
        wr(self.mounts, "/dev/mmcblk0p2 / ext4 rw 0 0\n")
        # the fake sleep records each port's disable value while the helper waits
        self.sleep = os.path.join(T, "sleep")
        wr(self.sleep, '#!/bin/sh\ncat "%s"/%s/1-1-port*/disable | tr -d "\\n" >>"%s/during"\n' % (self.usb, HUBIF, T))
        os.chmod(self.sleep, 0o755)
        self.cam = os.path.join(T, "imx219")
        wr(os.path.join(self.cam, "unbind"), "")
        wr(os.path.join(self.cam, "bind"), "")
        os.makedirs(os.path.join(T, "i2c-10/10-0010"))
        os.symlink(os.path.join(T, "i2c-10/10-0010"), os.path.join(self.cam, "10-0010"))
        self.camdir = os.path.join(T, "camstate")

    def tearDown(self):
        self.t.cleanup()

    def run_verb(self, verb):
        e = dict(os.environ, JBW_TEST="1", JBW_OUT=self.out, JBW_USB=self.usb, JBW_SYSBLK=self.blk, JBW_MOUNTS=self.mounts,
                 JBW_SLEEP=self.sleep, JBW_CAMDRV=self.cam, JBW_CAMDIR=self.camdir)
        r = subprocess.run(["sh", SCRIPT, verb], env=e, capture_output=True, text=True)
        p = os.path.join(self.out, verb + ".out")
        return r.returncode, rd(p) if os.path.exists(p) else r.stderr

    def disable(self, p):
        return rd(os.path.join(self.usb, HUBIF, "1-1-port%d" % p, "disable")).strip()

    def test_replug_off_two_seconds_then_on(self):
        rc, out = self.run_verb("usb-replug-2")
        self.assertEqual(rc, 0, out)
        self.assertIn("USB port 2 replugged", out)
        self.assertEqual(rd(os.path.join(self.T, "during")), "0100")   # port 2 off while it waited, nothing else
        self.assertEqual([self.disable(p) for p in (1, 2, 3, 4)], ["0"] * 4)

    def test_replug_never_port_1_nor_anything_else(self):
        for verb in ("usb-replug-1", "usb-replug-5", "usb-replug-", "usb-replug-2x", "usb-replug-1-1"):
            rc, out = self.run_verb(verb)
            self.assertEqual(rc, 2, verb)
            self.assertIn("unknown verb", out)
        self.assertEqual(self.disable(1), "0")
        self.assertFalse(os.path.exists(os.path.join(self.T, "during")))

    def test_replug_refused_while_mounted_or_shared(self):
        wr(self.mounts, "/dev/sda1 /media/jbweb/STICK vfat ro 0 0\n")
        rc, out = self.run_verb("usb-replug-3")
        self.assertEqual(rc, 3)
        self.assertIn("Eject/stop sharing first", out)
        self.assertEqual(self.disable(3), "0")
        rc, out = self.run_verb("usb-replug-2")   # the drive is on port 3, not 2
        self.assertEqual(rc, 0, out)
        wr(self.mounts, "")
        os.makedirs(os.path.join(self.usb, "drivers/usbip-host/1-1.4"))
        rc, out = self.run_verb("usb-replug-4")
        self.assertEqual(rc, 3)
        self.assertIn("shared over USB/IP", out)
        self.assertEqual(self.disable(4), "0")
        rc, out = self.run_verb("usb-replug-3")
        self.assertEqual(rc, 0, out)

    def test_camera_off_and_on(self):
        rc, out = self.run_verb("cam-off")
        self.assertEqual(rc, 0, out)
        self.assertIn("unbound 10-0010", out)
        self.assertEqual(rd(os.path.join(self.cam, "unbind")), "10-0010\n")
        self.assertEqual(rd(os.path.join(self.camdir, "off")), "10-0010\n")
        os.unlink(os.path.join(self.cam, "10-0010"))   # what the kernel does on unbind
        rc, out = self.run_verb("cam-off")              # again (at boot): still off, the id kept once
        self.assertEqual((rc, rd(os.path.join(self.camdir, "off"))), (0, "10-0010\n"))
        rc, out = self.run_verb("cam-on")
        self.assertEqual(rc, 0, out)
        self.assertEqual(rd(os.path.join(self.cam, "bind")), "10-0010\n")
        self.assertFalse(os.path.exists(os.path.join(self.camdir, "off")))


class FakeSystem:
    def __init__(self):
        self.lock, self.verbs, self.codes = asyncio.Lock(), [], {}

    def _root_verb(self, verb):
        self.verbs.append(verb)
        code = self.codes.get(verb, 0)
        return code, "refused: sda1 is mounted: Eject/stop sharing first" if code == 3 else "done"


class DevCtlTest(CamBase):
    def reply(self, line):
        self.got.append(line)
        if line == "pin status":
            return ("OK set=%d idle=%d wait=0\n" % (self.pin_set, self.idle)).encode()
        if line.startswith("pin set ") or line == "pin clear" or line.startswith("pin idle "):
            if line.startswith("pin set "):
                self.pin_set = 1
            if line == "pin clear":
                self.pin_set = 0
            if line.startswith("pin idle "):
                self.idle = int(line.split()[2])
            return b"OK\n"
        return {"get cpu_governor": b"OK ondemand\n", "get wlan_powersave": b"OK 0\n"}.get(line, b"OK\n")

    async def asyncSetUp(self):
        self.got, self.pin_set, self.idle = [], 0, 5
        await super().asyncSetUp()
        self.bat = os.path.join(self.d.name, "bat")
        for k, v in (("capacity", 98), ("current_now", 0), ("status", "Not charging")):
            wr(os.path.join(self.bat, k), str(v))
        self.bl = os.path.join(self.d.name, "brightness")
        wr(self.bl, "80\n")
        self.app.system = self.sys = FakeSystem()
        self.app.battery_path = self.bat
        self.app.is_elevated = lambda req: self.elevated
        self.elevated = False
        self.power = Power(self.app, self.mods, battery_path=self.bat, exit_fn=lambda c: None)
        self.dev = DevCtl(self.app, self.mods, self.power, battery_path=self.bat, backlight=self.bl, clock=lambda: self.clock)
        self.clock = 0

    async def test_state_and_power_source(self):
        st, j = await jcall(self.port, "GET", "/api/devctl")
        self.assertEqual(st, 200)
        self.assertEqual(j["power"]["text"], "Plugged in · full · 98% (probably)")
        self.assertEqual((j["camera_off"], j["lowpower"], j["pin"]), (False, False, {"set": False, "idle_min": 5, "wait_s": 0}))
        st, j = await jcall(self.port, "GET", "/api/status")
        self.assertEqual(j["power"]["state"], "full")
        st, j = await jcall(self.port, "GET", "/api/power")
        self.assertEqual(j["battery"]["source"]["state"], "full")

    async def test_csrf_on_every_post(self):
        for path in ("/api/devctl/camera", "/api/devctl/lowpower", "/api/devctl/pin", "/api/io/replug"):
            st, _, _ = await call(self.port, "POST", path, {"on": True}, csrf=None)
            self.assertEqual(st, 403, path)
        self.assertEqual(self.sys.verbs, [])

    async def test_replug(self):
        st, j = await jcall(self.port, "POST", "/api/io/replug", {"port": "usba"})
        self.assertEqual((st, j["err"]), (400, "confirm required"))
        for bad in ("eth", "1", 1, None, "usbc2"):
            st, j = await jcall(self.port, "POST", "/api/io/replug", {"port": bad, "confirm": True})
            self.assertEqual(st, 400)
        st, j = await jcall(self.port, "POST", "/api/io/replug", {"port": "cap", "confirm": True})
        self.assertEqual((st, j["ok"]), (200, True))
        self.sys.codes["usb-replug-3"] = 3
        st, j = await jcall(self.port, "POST", "/api/io/replug", {"port": "usbc1", "confirm": True})
        self.assertEqual((st, j["err"]), (409, "Eject/stop sharing first"))
        self.assertEqual(self.sys.verbs, ["usb-replug-4", "usb-replug-3"])
        self.assertTrue(any("USB replug usbc1 (port 3): exit 3" in r["text"] for r in self.store.log_get()))

    async def test_camera_off_refuses_and_on_again(self):
        st, j = await jcall(self.port, "POST", "/api/devctl/camera", {"on": False})
        self.assertEqual((st, j["camera_off"]), (200, True))
        self.assertEqual(self.sys.verbs, ["cam-off"])
        self.assertIn("camera", self.mods.live)   # restarted: up, but refusing
        st, j = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertEqual(j["state"], "off")
        st, j = await jcall(self.port, "GET", "/api/m/camera/snapshot.jpg")
        self.assertEqual((st, j["err"][:13]), (409, "Camera is off"))
        st, _, _ = await call(self.port, "GET", "/api/m/camera/live")
        self.assertEqual(st, 409)
        self.assertTrue(self.store.get("devctl.cam_off"))
        # kept across a restart: a new DevCtl re-applies cam-off at start
        self.sys.verbs.clear()
        self.app.camera_off = False
        dev2 = DevCtl(self.app, self.mods, self.power, battery_path=self.bat, backlight=self.bl)
        self.assertTrue(self.app.camera_off)
        dev2.start()
        await asyncio.sleep(0.2)
        self.assertEqual(self.sys.verbs, ["cam-off"])
        st, j = await jcall(self.port, "POST", "/api/devctl/camera", {"on": True})
        self.assertEqual((st, j["camera_off"]), (200, False))
        st, j = await jcall(self.port, "GET", "/api/m/camera/status")
        self.assertNotEqual(j["state"], "off")
        self.sys.codes["cam-off"] = 1   # a failed unbind leaves it on
        st, j = await jcall(self.port, "POST", "/api/devctl/camera", {"on": False})
        self.assertEqual(st, 502)
        self.assertFalse(self.app.camera_off)

    async def test_low_power_on_and_back(self):
        st, j = await jcall(self.port, "POST", "/api/devctl/lowpower", {"on": True})
        self.assertEqual((st, j["lowpower"]), (200, True))
        self.assertIn("set cpu_governor powersave", self.got)
        self.assertIn("set wlan_powersave 1", self.got)
        self.assertEqual(rd(self.bl), "0\n")
        self.assertEqual(self.sys.verbs, ["cam-off"])
        self.assertNotIn("camera", self.mods.live)   # heavy: paused on the battery saver's path
        self.assertEqual(self.power.stopped, ["camera"])
        await self.power.evaluate()                  # plugged in: the saver would resume it, low power holds it
        self.assertNotIn("camera", self.mods.live)
        st, live = await jcall(self.port, "GET", "/api/devctl")
        self.assertTrue(live["lowpower"])
        self.assertEqual(self.dev._live()["title"], "Low-power mode on")
        st, j = await jcall(self.port, "POST", "/api/devctl/camera", {"on": True})
        self.assertEqual(st, 409)
        self.got.clear()
        st, j = await jcall(self.port, "POST", "/api/devctl/lowpower", {"on": False})
        self.assertEqual((st, j["lowpower"]), (200, False))
        self.assertEqual([g for g in self.got if g.startswith("set ")], ["set cpu_governor ondemand", "set wlan_powersave 0"])
        self.assertEqual(rd(self.bl), "80\n")
        self.assertEqual(self.sys.verbs, ["cam-off", "cam-on"])
        self.assertIn("camera", self.mods.live)
        self.assertFalse(self.app.camera_off)
        self.assertIsNone(self.dev._live())

    async def test_low_power_keeps_a_camera_already_off(self):
        await jcall(self.port, "POST", "/api/devctl/camera", {"on": False})
        await jcall(self.port, "POST", "/api/devctl/lowpower", {"on": True})
        await jcall(self.port, "POST", "/api/devctl/lowpower", {"on": False})
        self.assertEqual(self.sys.verbs, ["cam-off"])
        self.assertTrue(self.app.camera_off)

    async def test_screen_line(self):
        loop = asyncio.get_running_loop()
        self.assertEqual(await loop.run_in_executor(None, self.dev.ctl_line, ""), "OK 0")
        self.assertEqual(await loop.run_in_executor(None, self.dev.ctl_line, "on"), "OK 1")
        await until(lambda: self.app.low_power and self.sys.verbs == ["cam-off"])
        self.assertEqual(await loop.run_in_executor(None, self.dev.ctl_line, "off"), "OK 0")
        await until(lambda: not self.app.low_power and self.sys.verbs == ["cam-off", "cam-on"])
        self.assertTrue(self.dev.ctl_line("bogus").startswith("ERR"))

    async def test_schedule_edges(self):
        st, j = await jcall(self.port, "POST", "/api/devctl/lowpower", {"sched": {"enabled": True, "start": "22:00", "end": "07:00"}})
        self.assertEqual((st, j["sched"]), (200, {"enabled": True, "start": "22:00", "end": "07:00"}))
        for bad in ({"enabled": True, "start": "25:00", "end": "07:00"}, {"enabled": "yes", "start": "22:00", "end": "07:00"},
                    {"enabled": True, "start": "07:00", "end": "07:00"}, {"enabled": True, "start": "7:00", "end": "08:00"}):
            st, _ = await jcall(self.port, "POST", "/api/devctl/lowpower", {"sched": bad})
            self.assertEqual(st, 400, bad)
        import time as _t
        at = lambda hm: _t.mktime(_t.strptime("2026-11-28 " + hm, "%Y-%m-%d %H:%M"))
        self.clock = at("12:00")
        await self.dev.tick()          # start-up outside the window: nothing
        self.assertFalse(self.app.low_power)
        self.clock = at("22:01")
        await self.dev.tick()          # into the window: on
        self.assertTrue(self.app.low_power)
        await jcall(self.port, "POST", "/api/devctl/lowpower", {"on": False})   # by hand inside the window: sticks
        await self.dev.tick()
        self.assertFalse(self.app.low_power)
        self.clock = at("07:00")
        await self.dev.tick()          # out of the window: off (already)
        self.clock = at("22:00")
        await self.dev.tick()
        self.assertTrue(self.app.low_power)
        self.clock = at("06:59")
        await self.dev.tick()
        self.assertTrue(self.app.low_power)
        self.clock = at("07:30")
        await self.dev.tick()
        self.assertFalse(self.app.low_power)

    async def test_pin_needs_a_fresh_password_and_never_returns_a_hash(self):
        st, j = await jcall(self.port, "POST", "/api/devctl/pin", {"action": "set", "pin": "2468"})
        self.assertEqual((st, j.get("reauth")), (403, True))
        self.assertNotIn("pin set 2468", self.got)
        self.elevated = True
        for bad in ("12", "123456789", "12a4", 2468, None, " 2468"):
            st, j = await jcall(self.port, "POST", "/api/devctl/pin", {"action": "set", "pin": bad})
            self.assertEqual(st, 400, bad)
        st, j = await jcall(self.port, "POST", "/api/devctl/pin", {"action": "set", "pin": "2468"})
        self.assertEqual((st, j), (200, {"ok": True, "pin": {"set": True, "idle_min": 5, "wait_s": 0}}))
        self.assertIn("pin set 2468", self.got)
        self.assertNotIn("2468", str([r["text"] for r in self.store.log_get()]))   # logged, the PIN not
        st, j = await jcall(self.port, "POST", "/api/devctl/pin", {"action": "idle", "minutes": 10})
        self.assertEqual(j["pin"]["idle_min"], 10)
        for bad in (0, 61, "5", True):
            st, _ = await jcall(self.port, "POST", "/api/devctl/pin", {"action": "idle", "minutes": bad})
            self.assertEqual(st, 400)
        st, j = await jcall(self.port, "POST", "/api/devctl/pin", {"action": "clear"})
        self.assertEqual(j["pin"]["set"], False)
        st, j = await jcall(self.port, "GET", "/api/devctl")
        self.assertEqual(set(j["pin"]), {"set", "idle_min", "wait_s"})
        st, j = await jcall(self.port, "POST", "/api/devctl/pin", {"action": "show"})
        self.assertEqual(st, 400)


if __name__ == "__main__":
    unittest.main()

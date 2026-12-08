"""Device controls (core, not a module): where cp0's power comes from, USB port replug, the camera off switch,
low-power mode and the Cardputer screen PIN.

Power source. The schematic (C154 CardputerZERO SCH V0.6.1) puts no charger status on a line the CPU can read: the
IP2315 charger's state only drives the red/green LED. The M5IOE1 "power-status" pins are PYG2_HW_DET (an ADC divider
on VSYS_CM0 that names the board revision: 2.0 V = V0.6), PYG5_PWR_DET (the power slide switch, SW_EN through a 20k/20k
divider: on while cp0 runs) and PYG14_PWR_EN (an output that holds VSYS on through D8; reading it as a GPIO would
re-request it and could cut the power). None says "plugged in", so the source is inferred from the BQ27220 gauge:
current into the battery = charging; about 0 mA = plugged in and full (on battery cp0 always draws 300+ mA); current
out = on battery. Inferred states carry "probably".

Root verbs (packaging/jbweb-script): usb-replug-<2|3|4>, cam-off, cam-on. The PIN lives in jumpboxd ("pin ..." ctl
lines, hashed in its 0700 state directory): jbweb only passes it through after a fresh password (is_elevated)."""
import asyncio
import logging
import re
import time

from .ctl import CtlDown
from .http import Response
from .modules.health import PATHS, _num, read_battery

log = logging.getLogger("jbweb")

IDLE_MA = 40   # |current| at or under this, with the gauge not discharging: plugged in and full
PORTS = {"usba": 2, "usbc1": 3, "cap": 4}   # I/O card -> GL852G hub port; 1 (Ethernet) is never replugged
BACKLIGHT = "/sys/class/backlight/backlight/brightness"
_PIN = re.compile(r"[0-9]{4,8}", re.ASCII)
_HHMM = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]", re.ASCII)


def power_source(raw):
    """read_battery() fields -> {state: charging|full|battery|unknown, pct, text, sure}."""
    pct, ma, st = _num(raw.get("capacity")), _num(raw.get("current_now"), 0.001), raw.get("status") or ""
    if ma is not None and ma > IDLE_MA or st == "Charging":
        state, sure = "charging", True
    elif st in ("Full", "Not charging") and (ma is None or abs(ma) <= IDLE_MA):
        state, sure = "full", False
    elif ma is not None and ma < -IDLE_MA or st == "Discharging":
        state, sure = "battery", False
    else:
        state, sure = "unknown", False
    words = {"charging": "Plugged in · charging", "full": "Plugged in · full", "battery": "On battery",
             "unknown": "Power source unknown"}[state]
    pc = " · %d%%" % pct if pct is not None else ""
    return {"state": state, "pct": pct, "sure": sure, "text": words + pc + ("" if sure or state == "unknown" else " (probably)")}


def in_window(now_hm, start, end):
    """now_hm, start, end "HH:MM": inside [start, end), over midnight when end <= start (start == end: never)."""
    if start == end:
        return False
    return start <= now_hm < end if start < end else now_hm >= start or now_hm < end


class DevCtl:
    def __init__(self, app, mods, power, battery_path=PATHS["battery"], backlight=BACKLIGHT, clock=time.time):
        self.app, self.mods, self.power, self.path, self.bl, self.clock = app, mods, power, battery_path, backlight, clock
        self.lp_lock = asyncio.Lock()
        self.sched_in = None   # the schedule window as last seen: act on its edges only, so a manual change sticks
        app.camera_off = bool(app.store.get("devctl.cam_off", False))   # the camera module refuses while set
        app.low_power = bool(app.store.get("devctl.lp_on", False))      # the battery saver leaves the modules alone
        app.lp_live = self._live
        if getattr(app, "auth", None):   # the screen app's Low power row and its key-press wake
            app.auth.handlers["lowpower"] = self.ctl_line
        app.route("GET", "/api/devctl", self._get)
        app.route("POST", "/api/devctl/camera", self._camera)
        app.route("POST", "/api/devctl/lowpower", self._lowpower)
        app.route("POST", "/api/devctl/pin", self._pin)
        app.route("POST", "/api/io/replug", self._replug)

    def start(self):
        """After Modules.load(): re-apply the camera switch (unbinding does not survive a reboot) and run the schedule."""
        if self.app.camera_off:
            self.app.loop.run_in_executor(None, self._verb, "cam-off")
        if self.app.low_power:   # on across a restart: put the pieces back in place
            self.app.loop.create_task(self.set_low_power(True, "restart", force=True))
        self.mods.core.every(lambda: 30, self.tick, always=True)

    # ---- helpers ----
    def _verb(self, verb):
        code, out = self.app.system._root_verb(verb)
        if code:
            log.warning("devctl: %s failed (%d): %s", verb, code, out.strip()[:200])
        return code, out

    def _who(self, req):
        return req.peer[0] if req and req.peer else "screen"

    def _log(self, who, text):
        self.app.store.log("action", "web" if who != "screen" else "jumpbox", who, text)

    def _ctl(self, line):
        try:
            return self.app.ctl.cmd(line)
        except CtlDown as e:
            return False, "jumpboxd not running (%s)" % e

    # ---- camera ----
    async def set_camera(self, off, who):
        """Unbind (off) or bind (on) the IMX219; the camera module restarts so nothing holds it. (code, output)"""
        loop = asyncio.get_running_loop()
        restart = "camera" in self.mods.live
        if off:
            self.app.camera_off = True
            if restart:
                self.mods.disable("camera")   # live, motion, timelapse let go before the unbind
        code, out = await loop.run_in_executor(None, self._verb, "cam-off" if off else "cam-on")
        if not off and code == 0:
            self.app.camera_off = False
            if restart:
                self.mods.disable("camera")
        if code == 0:
            self.app.store.set("devctl.cam_off", off)
        else:
            self.app.camera_off = bool(self.app.store.get("devctl.cam_off", False))
        if restart and "camera" not in self.mods.live and self.mods.enabled("camera"):
            try:
                self.mods.enable("camera")
            except Exception as e:
                log.exception("camera module failed to restart")
                self.mods.errors["camera"] = "%s: %s" % (type(e).__name__, e)
        self._log(who, "camera %s: exit %d" % ("off" if off else "on", code))
        return code, out

    async def _camera(self, req):
        body = req.json()
        if not isinstance(body, dict) or not isinstance(body.get("on"), bool):
            return Response.json({"err": "on: true or false"}, 400)
        if self.app.low_power and body["on"]:
            return Response.json({"err": "Low-power mode keeps the camera off: end it first"}, 409)
        code, out = await self.set_camera(not body["on"], self._who(req))
        if code:
            return Response.json({"err": out.strip() or "exit %d" % code}, 502)
        return Response.json({"ok": True, "camera_off": self.app.camera_off})

    # ---- USB replug ----
    async def _replug(self, req):
        body = req.json()
        port = PORTS.get(body.get("port")) if isinstance(body, dict) else None
        if not port:
            return Response.json({"err": "unknown port"}, 400)
        if body.get("confirm") is not True:
            return Response.json({"err": "confirm required"}, 400)
        lock = self.app.system.lock
        if lock.locked():
            return Response.json({"err": "another script is running"}, 409)
        async with lock:
            code, out = await asyncio.get_running_loop().run_in_executor(None, self._verb, "usb-replug-%d" % port)
        self._log(self._who(req), "USB replug %s (port %d): exit %d" % (body["port"], port, code))
        if code == 3:
            return Response.json({"err": "Eject/stop sharing first", "out": out.strip()}, 409)
        if code:
            return Response.json({"err": out.strip() or "exit %d" % code}, 502)
        return Response.json({"ok": True, "out": out.strip()})

    # ---- low-power mode ----
    def sched(self):
        s = self.app.store.get("devctl.lp_sched", None) or {}
        return {"enabled": bool(s.get("enabled")), "start": s.get("start", "22:00"), "end": s.get("end", "06:00")}

    def _lp_apply(self, on):
        """Executor: governor, Wi-Fi power save and the backlight (camera and modules are the loop's)."""
        if on:
            saved = {}
            for k in ("cpu_governor", "wlan_powersave"):
                ok, v = self._ctl("get " + k)
                if ok:
                    saved[k] = v
            saved["backlight"] = self._bl_read()
            if not self.app.store.get("devctl.lp_saved"):   # a restart while on keeps the first values
                self.app.store.set("devctl.lp_saved", saved)
            self._ctl("set cpu_governor powersave")
            self._ctl("set wlan_powersave 1")   # jumpboxd holds it until the hotspot is off
            self._bl_write(0)
        else:
            saved = self.app.store.get("devctl.lp_saved") or {}
            for k in ("cpu_governor", "wlan_powersave"):
                if k in saved:
                    self._ctl("set %s %s" % (k, saved[k]))
            if saved.get("backlight"):
                self._bl_write(saved["backlight"])
            self.app.store.set("devctl.lp_saved", None)

    def _bl_read(self):
        try:
            with open(self.bl) as f:
                v = int(f.read().strip())
            return v if v > 20 else 100   # dimmed or off already: come back at full
        except (OSError, ValueError):
            return None

    def _bl_write(self, v):
        try:
            with open(self.bl, "w") as f:
                f.write("%d\n" % v)
        except OSError:
            pass   # the screen app holds it dark too

    async def set_low_power(self, on, who, force=False):
        async with self.lp_lock:
            if on == self.app.low_power and not force:
                return
            loop = asyncio.get_running_loop()
            self.app.low_power = on
            self.app.store.set("devctl.lp_on", on)
            await loop.run_in_executor(None, self._lp_apply, on)
            if on:
                cam_was_off = self.app.store.get("devctl.cam_off", False)
                if not force or self.app.store.get("devctl.lp_cam") is None:
                    self.app.store.set("devctl.lp_cam", bool(cam_was_off))
                if not cam_was_off:
                    await self.set_camera(True, "low-power")
                if self.app.interval_mult == 1:   # the battery saver's path: heavy modules paused, polling slowed
                    self.power._set(True, self.power.saver_values(), self.power.battery() or {"pct": "?"})
            else:
                if self.app.interval_mult != 1:
                    self.power._set(False, self.power.saver_values(), self.power.battery() or {"pct": "?"})
                if self.app.store.get("devctl.lp_cam") is False:
                    await self.set_camera(False, "low-power")
                self.app.store.set("devctl.lp_cam", None)
            self._log(who, "low-power mode %s" % ("on" if on else "off"))

    async def tick(self):
        s = self.sched()
        if not s["enabled"]:
            self.sched_in = None
            return
        now = time.strftime("%H:%M", time.localtime(self.clock()))
        inside = in_window(now, s["start"], s["end"])
        if inside != self.sched_in:
            first, self.sched_in = self.sched_in is None, inside
            if inside or not first:   # at start-up outside the window: leave a manual "on" alone
                await self.set_low_power(inside, "schedule")

    def ctl_line(self, rest):
        """The screen app (pwsock thread): "lowpower" -> "OK 0|1"; "lowpower on|off"."""
        if rest == "":
            return "OK %d" % self.app.low_power
        if rest in ("on", "off"):   # not waited for: the camera verb can outlast the screen's 1 s reply limit
            asyncio.run_coroutine_threadsafe(self.set_low_power(rest == "on", "screen"), self.app.loop)
            return "OK %d" % (rest == "on")
        return "ERR expected lowpower [on|off]"

    async def _lowpower(self, req):
        body = req.json()
        if not isinstance(body, dict):
            return Response.error(400)
        if "sched" in body:
            s = body["sched"]
            if (not isinstance(s, dict) or not isinstance(s.get("enabled"), bool)
                    or not all(isinstance(s.get(k), str) and _HHMM.fullmatch(s[k]) for k in ("start", "end"))):
                return Response.json({"err": "sched: enabled, start and end as HH:MM"}, 400)
            if s["start"] == s["end"]:
                return Response.json({"err": "start and end must differ"}, 400)
            self.app.store.set("devctl.lp_sched", {k: s[k] for k in ("enabled", "start", "end")})
            self.sched_in = None
            self._log(self._who(req), "low-power schedule %s %s-%s" % ("on" if s["enabled"] else "off", s["start"], s["end"]))
        if "on" in body:
            if not isinstance(body["on"], bool):
                return Response.json({"err": "on: true or false"}, 400)
            await self.set_low_power(body["on"], self._who(req))
        return Response.json({"ok": True, "lowpower": self.app.low_power, "sched": self.sched()})

    def _live(self):
        if not self.app.low_power:
            return None
        return {"id": "lowpower", "title": "Low-power mode on", "detail": "screen off, camera off, heavy modules paused",
                "href": "#system"}

    # ---- the Cardputer screen PIN ----
    def pin_status(self):
        ok, text = self._ctl("pin status")
        if not ok:
            return None, text
        kv = dict(w.split("=", 1) for w in text.split() if "=" in w)
        try:
            return {"set": kv.get("set") == "1", "idle_min": int(kv.get("idle", 5)), "wait_s": int(kv.get("wait", 0))}, None
        except ValueError:
            return None, "bad reply from jumpboxd"

    async def _pin(self, req):
        body = req.json()
        if not isinstance(body, dict) or body.get("action") not in ("set", "clear", "idle"):
            return Response.json({"err": "action: set, clear or idle"}, 400)
        if not self.app.is_elevated(req):
            return Response.json({"err": "Enter your web password again first", "reauth": True}, 403)
        act = body["action"]
        if act == "set":
            pin = body.get("pin")
            if not isinstance(pin, str) or not _PIN.fullmatch(pin):
                return Response.json({"err": "PIN: 4 to 8 digits"}, 400)
            line, what = "pin set " + pin, "set"
        elif act == "clear":
            line, what = "pin clear", "removed (Forgot PIN reset)"
        else:
            m = body.get("minutes")
            if not isinstance(m, int) or isinstance(m, bool) or not 1 <= m <= 60:
                return Response.json({"err": "minutes: 1 to 60"}, 400)
            line, what = "pin idle %d" % m, "locks after %d min idle" % m
        ok, text = await asyncio.get_running_loop().run_in_executor(None, self._ctl, line)
        self._log(self._who(req), "screen PIN %s: %s" % (what, "ok" if ok else text))
        if not ok:
            return Response.json({"err": text}, 409)
        st, _ = await asyncio.get_running_loop().run_in_executor(None, self.pin_status)
        return Response.json({"ok": True, "pin": st})

    # ---- state ----
    def state_light(self):
        return {"camera_off": self.app.camera_off, "lowpower": self.app.low_power}

    def state(self):
        pin, err = self.pin_status()
        return dict(self.state_light(), power=power_source(read_battery(self.path)), sched=self.sched(), pin=pin,
                    pin_err=err)

    async def _get(self, req):
        return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.state))

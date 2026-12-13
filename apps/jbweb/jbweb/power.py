"""Power page (core, not a module): battery saver, critical-battery power off, device dials, runtime estimate, restart."""
import asyncio
import logging
import os
import time

from .ctl import CtlDown
from .devctl import power_source
from .http import Response
from .modules import DOWN, ActionError, BadReply, Setting
from .modules.health import PATHS, _num, read, read_battery

log = logging.getLogger("jbweb")

SAVER = {
    "saver_enabled": Setting("bool", True, label="Battery saver"),
    "saver_pct": Setting("int", 25, min=5, max=50, label="Start below, %"),
    "saver_mult": Setting("int", 4, min=2, max=10, label="Slow polling by, x"),
}
CRIT = {  # a flat battery browns cp0 out in a reboot loop: power off cleanly first
    "crit_enabled": Setting("bool", True, label="Shut down when the battery is critical"),
    "crit_pct": Setting("choice", "3", choices=["2", "3", "5"], label="Shut down at, %"),
}
CRIT_READINGS, CRIT_HOLD = 3, 120   # low readings in a row, spanning s: one bad reading or a load spike never powers off
CRIT_GRACE = 120   # s after boot: time to plug the charger in
CRIT_ZERO_V = 3.3  # a 0 % reading counts only below this (one cell): a gauge reporting 0 at boot is not a flat battery
DIALS = {  # jumpboxd ctl keys, values as settings.c accepts them
    "screen_timeout": Setting("choice", "60", choices=["30", "60", "120", "300", "0"], label="Screen timeout, s (0 = never)"),
    "wlan_powersave": Setting("bool", True, label="Wi-Fi power save"),
    "cpu_governor": Setting("choice", "ondemand", choices=["powersave", "ondemand", "conservative"], label="CPU governor"),
}
NOT_DISCHARGING = ("Charging", "Full", "Not charging")


def uptime():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None   # unknown: the critical-battery shutdown stays inactive


class Power:
    def __init__(self, app, modules, battery_path=PATHS["battery"], exit_fn=os._exit, restart_delay=0.5,
                 now=time.monotonic, uptime_fn=uptime, alert_wait=5):
        self.app, self.mods, self.path, self.exit, self.delay = app, modules, battery_path, exit_fn, restart_delay
        self.now, self.uptime, self.alert_wait = now, uptime_fn, alert_wait   # alert_wait: let ntfy go out first
        self.low_since, self.low_n = None, 0   # first low reading (discharging, at or below the threshold), how many
        self.powering_off = self.no_uptime = False
        self.stopped = []     # heavy modules the saver switched off
        self.unreadable = False
        app.route("GET", "/api/power", self._get)
        app.route("POST", "/api/power/settings", self._post)
        app.route("POST", "/api/power/resume", self._resume)
        app.route("POST", "/api/restart", self._restart)

    def start(self):
        """Call after Modules.load(): the 60 s check runs on the registry's own hub, even with no browser."""
        self.mods.core.every(lambda: 60, self.evaluate, always=True)

    # ---- battery ----
    def battery(self):
        raw = read_battery(self.path)
        pct, cur = _num(raw["capacity"]), _num(raw["current_now"], 0.001)  # mA, negative = discharging
        if pct is None or cur is None:
            return None
        return {"pct": pct, "current_ma": cur, "status": raw["status"], "source": power_source(raw),
                "discharging": cur < 0 and raw["status"] not in NOT_DISCHARGING, "runtime": self._runtime(raw, pct, cur)}

    @staticmethod
    def _runtime(raw, pct, cur):
        tte = _num(raw["time_to_empty_now"], 1 / 60)
        if cur < 0 and tte and tte > 0:
            return {"kind": "reported", "minutes": round(tte)}
        charge = _num(raw["charge_now"])
        full = _num(raw["charge_full"])
        if charge is None and full is not None:
            charge = full * pct / 100
        if cur < 0 and charge:
            return {"kind": "estimate", "minutes": round(charge / 1000 / -cur * 60)}  # uAh -> mAh, hours -> minutes
        return {"kind": "unknown"}

    def saver_values(self):
        return {k: s.coerce(self.app.store.get("power." + k, s.default)) for k, s in SAVER.items()}

    def crit_values(self):
        return {k: s.coerce(self.app.store.get("power." + k, s.default)) for k, s in CRIT.items()}

    # ---- critical battery ----
    def _crit_low(self, bat):
        v = self.crit_values()
        if not v["crit_enabled"] or bat is None or not bat["discharging"] or bat["source"]["state"] != "battery" \
                or bat["pct"] > int(v["crit_pct"]):
            return False
        if bat["pct"] <= 0:   # trust 0 % only with a low voltage to back it; no voltage: ignore it
            volts = _num(read(self.path + "/voltage_now"), 1e-6)
            return volts is not None and volts < CRIT_ZERO_V
        return True

    def _crit_log(self, text):
        self.app.store.log("power", "jbweb", "critical", text)

    async def critical(self, bat):
        """Power off after CRIT_READINGS low readings spanning CRIT_HOLD s, never in the first CRIT_GRACE s after boot.
        A failed attempt is logged and tried again at the next check."""
        if self.powering_off:
            return
        if not self._crit_low(bat):
            self.low_since, self.low_n = None, 0
            return
        up = self.uptime()
        if up is None:
            if not self.no_uptime:
                self.no_uptime = True
                self._crit_log("/proc/uptime unreadable: critical-battery shutdown inactive")
            return
        self.no_uptime = False
        now = self.now()
        self.low_since = self.low_since if self.low_since is not None else now
        self.low_n += 1
        if self.low_n < CRIT_READINGS or now - self.low_since < CRIT_HOLD or up < CRIT_GRACE:
            return
        self.powering_off = True
        try:
            text = "Battery at %g%%: cp0 is shutting down" % bat["pct"]
            self._crit_log(text)
            log.warning(text)
            alerts = getattr(self.app, "alerts", None)
            if alerts:
                alerts.fire("battery_critical", text)
                await asyncio.sleep(self.alert_wait)
            if not self._crit_low(self.battery()):   # plugged in (or recovered) meanwhile
                self._crit_log("shutdown cancelled: the battery is no longer critical")
                self.low_since, self.low_n = None, 0
                self.powering_off = False
                return
            code, out = await asyncio.get_running_loop().run_in_executor(None, self.app.system._root_verb, "poweroff")
            if code:
                raise RuntimeError(out or "exit %d" % code)
        except Exception as e:
            self._crit_log("power off failed, trying again at the next check: %s" % (str(e) or type(e).__name__)[:120])
            self.powering_off = False

    async def evaluate(self):
        bat = self.battery()
        await self.critical(bat)   # also in low-power mode
        if getattr(self.app, "low_power", False):   # low-power mode (devctl.py) holds the modules paused
            return
        v = self.saver_values()
        if bat is None:
            if not self.unreadable:
                self.unreadable = True
                self._log("battery unreadable: saver does nothing")
            return
        self.unreadable = False
        active = self.app.interval_mult != 1
        if not active and v["saver_enabled"] and bat["discharging"] and bat["pct"] < v["saver_pct"]:
            self._set(True, v, bat)
        elif active and (not v["saver_enabled"] or not bat["discharging"] or bat["pct"] >= v["saver_pct"] + 5):
            self._set(False, v, bat)

    def _set(self, on, v, bat):
        if on:
            self.stopped = [m for m in list(self.mods.live) if self.mods.known[m][1]]
            for m in self.stopped:
                self.mods.disable(m)  # not a user action, and mod.<id>.enabled stays as it was
            self.app.interval_mult = v["saver_mult"]
            self.mods.paused = self.stopped
        else:
            self.app.interval_mult = 1
            for m in self.stopped:
                if self.mods.enabled(m) and m not in self.mods.live:
                    try:
                        self.mods.enable(m)
                    except Exception as e:
                        log.exception("module %s failed to restart", m)
                        self.mods.errors[m] = "%s: %s" % (type(e).__name__, e)
            self.stopped = self.mods.paused = []
        self.mods.reschedule()
        self._log("saver %s at %s%%" % ("on" if on else "off", bat["pct"]))
        self.app.publish("power", {"saver": on, "pct": bat["pct"]})

    def _log(self, text):
        self.app.store.log("power", "jbweb", "saver", text)

    # ---- HTTP ----
    def _dials(self):
        out = {}
        for k in DIALS:
            ok, v = self.app.ctl.cmd("get " + k)
            if ok:
                out[k] = v
        return out

    async def _get(self, req):
        try:
            dials, err = await asyncio.get_running_loop().run_in_executor(None, self._dials), None
        except CtlDown:
            dials, err = None, DOWN
        mods = []
        for mid, (title, heavy, *ui) in self.mods.known.items():
            live = self.mods.live.get(mid)
            iv = live[0].settings.get("interval") if live else None
            m = {"id": mid, "title": title, "heavy": heavy, "enabled": live is not None,
                 "private": bool(ui and ui[0].get("private")), "always": self.mods.always(mid),
                 "interval": iv and {"value": live[0].get_settings()["interval"], "min": iv.min, "max": iv.max}}
            if mid in self.stopped:
                m["paused"] = "saver"
            mods.append(m)
        return Response.json({
            "battery": self.battery(), "critical": {"values": self.crit_values(), "defs": {k: s.to_json() for k, s in CRIT.items()}},
            "saver": {"values": self.saver_values(), "active": self.app.interval_mult != 1,
                                                 "defs": {k: s.to_json() for k, s in SAVER.items()}},
            "dials": dials, "dials_err": err, "dial_defs": {k: s.to_json() for k, s in DIALS.items()},
            "modules": mods, "restart_needed": self.mods.turned_off})

    def _apply(self, body):
        defs = dict(SAVER, **CRIT, **DIALS)
        clean = {}
        for k, v in body.items():
            if k not in defs:
                raise ValueError("unknown setting " + str(k)[:40])
            try:
                clean[k] = defs[k].check(v)
            except ValueError as e:
                raise ValueError("%s: %s" % (k, e))
        applied, failure = [], None
        for k, v in clean.items():
            if k in DIALS and not failure:
                ok, text = self.app.ctl.cmd("set %s %s" % (k, DIALS[k].wire(v)))
                if ok:
                    applied.append(k)
                else:
                    failure = (k, text)
        for k, v in clean.items():  # valid saver settings are kept even when a dial failed
            if k in SAVER or k in CRIT:
                self.app.store.set("power." + k, v)
        if failure:
            raise ActionError(409, failure[1], applied=applied, failed=failure[0])
        return {"ok": True}

    async def _resume(self, req):
        """Resume anyway: run a module the saver paused, until the saver next changes (it stops it again when it comes
        back on). The saver itself stays on; the resume is logged."""
        body = req.json()
        mid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(mid, str) or mid not in self.stopped:
            return Response.json({"err": "That module isn't paused by the battery saver"}, 409)
        try:
            self.mods.enable(mid)   # on the loop, as the saver does: it schedules the module's timers
        except Exception as e:
            log.exception("module %s failed to resume", mid)
            return Response.json({"err": "%s didn't start: %s" % (mid, e)}, 500)
        self.stopped = self.mods.paused = [m for m in self.stopped if m != mid]
        self.mods.reschedule()
        bat = self.battery() or {}
        self._log("%s resumed by hand while the battery saver is on (battery %s%%)" % (self.mods.known[mid][0], bat.get("pct", "?")))
        self.app.publish("power", {"saver": True, "pct": bat.get("pct"), "resumed": mid})
        return Response.json({"ok": True, "id": mid})

    async def _post(self, req):
        body = req.json()
        if not isinstance(body, dict):
            return Response.error(400)
        try:
            res, status = await asyncio.get_running_loop().run_in_executor(None, self._apply, body), 200
        except ActionError as e:
            res, status = dict(e.extra, err=e.err), e.status
        except CtlDown:
            res, status = {"err": DOWN}, 503
        except BadReply:
            res, status = {"err": "bad reply from jumpboxd"}, 502
        except ValueError as e:
            res, status = {"err": str(e)}, 400
        if "saver_mult" in body and self.app.interval_mult != 1:  # active: use the new multiplier now
            self.app.interval_mult = self.saver_values()["saver_mult"]
            self.mods.reschedule()
        self.app.store.log("action", "web", req.peer[0] if req.peer else "?",
                           "power: %s" % ("ok" if status == 200 else res["err"]))
        return Response.json(res, status)

    async def _restart(self, req):
        self.app.store.log("action", "web", req.peer[0] if req.peer else "?", "restart")
        asyncio.get_running_loop().call_later(self.delay, self.exit, 75)  # non-zero: Restart=always restarts it
        return Response.json({"ok": True})

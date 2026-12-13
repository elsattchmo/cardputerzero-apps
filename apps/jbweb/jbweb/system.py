"""System page (core, not a module): memory, CPU, SD card, app versions and states, "Live right now", and the
fixed script allow-list.

Scripts: jbweb runs without root. Root verbs go through the root helper: jbweb starts the oneshot unit
jbweb-script@<verb>.service (polkit lets user jbweb start exactly those units, see 50-jbweb.rules); the helper
/usr/lib/jbweb/jbweb-script re-checks the verb, runs it, and leaves its output and exit code in
/run/jbweb-script/<verb>.out and .code for jbweb to read. Nothing from the page reaches a shell: the verb picks a
fixed entry below and there are no arguments."""
import asyncio
import logging
import os
import re
import socket
import subprocess
import time

from . import __version__
from .http import Response
from .modules import edition

log = logging.getLogger("jbweb")

SYSTEMCTL, DPKG_QUERY, PS = "/usr/bin/systemctl", "/usr/bin/dpkg-query", "/usr/bin/ps"
OUT_DIR = "/run/jbweb-script"
MAX_OUT = 64 * 1024
CACHE_S = 30
# (shown name, package, units: the service, then an optional socket that starts it on demand)
APPS = [("jbweb", "jbweb", ("jbwebd.service",)), ("JumpBox", "jumpbox", ("jumpboxd.service",)),
        ("MeshProbe", "meshprobe", ()), ("LanProbe", "lanprobe", ()), ("LinkProbe", "linkprobe", ()),
        ("Tailscale", "tailscale", ("tailscaled.service",))]
# verb -> title, description, button, confirm text, toast when done, root (through the helper), danger
SCRIPTS = {
    "hdmi-on": ("HDMI on until reboot", "For plugging in a monitor", "Run", "Turn HDMI on until the next reboot?",
                "HDMI on", True, False),
    "tune-status": ("Performance tune: status", "What cp0-tune has changed", "Check", "Read cp0-tune's status?",
                    "Status read", True, False),
    "tune-apply": ("Performance tune: apply", "Frees memory and battery; reboot afterwards", "Apply",
                   "Apply cp0-tune? It saves the current state first, and revert puts it back.", "Tune applied: reboot to finish",
                   True, False),
    "tune-revert": ("Performance tune: revert", "Puts back what apply changed; reboot afterwards", "Revert",
                    "Revert cp0-tune to the saved state?", "Tune reverted: reboot to finish", True, False),
    "mem-report": ("Memory report", "Top processes by memory", "Run", "Show the top processes by memory?", "Report ready",
                   False, False),
    "restart-jbweb": ("Restart web hub", "The page reconnects in about 10 s", "Restart",
                      "Restart jbweb? Open shells, mirrors and calls end.", "Restarting: the page reconnects shortly",
                      False, False),
    "reboot": ("Reboot cp0", "Back in about a minute", "Reboot", "Reboot the Cardputer now? Everything stops until it is back.",
               "Rebooting", True, True),
}
ROOT_TIMEOUT = 300
# Services rows: id -> (name, what it is for). The units behind each id live only in the root helper
# (packaging/jbweb-script, plus an add-on's /usr/lib/jbweb/svc-extra), so the page can never name a unit; the polkit
# rules list the same ids.
SERVICES = {
    "lightdm": ("HDMI desktop", "The desktop on an HDMI monitor (needs HDMI on)"),
    "bluetooth": ("Bluetooth", "Bluetooth radio and pairing"),
    "btaudio": ("Bluetooth audio", "Bluetooth speakers and headsets (bluealsa)"),
    "nfs": ("NFS", "Network file shares (rpcbind, nfs-blkmap)"),
    "udisks2": ("Disk automount", "Mounts USB sticks for the desktop (udisks2)"),
    "accounts": ("Accounts service", "User list for the desktop login (accounts-daemon)"),
    "raspyjack": ("RaspyJack", "RaspyJack device and web UI"),
    "caddy": ("Caddy", "Caddy web server"),
    "gps": ("GPS", "gpsd, for the Location page and other GPS apps"),
    "zeroclaw": ("ZeroClaw", "pi's ZeroClaw app (a user service)"),
}
ENABLED = ("enabled", "enabled-runtime", "static", "alias", "indirect", "linked")


def service_rows(text):
    """svc-status output ('<id> <unit> <is-enabled> <is-active>' per unit) -> [{id, name, desc, state, units}]."""
    units = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) == 4 and f[0] in SERVICES:
            units.setdefault(f[0], []).append({"unit": f[1], "enabled": f[2], "active": f[3]})
    out = []
    for sid, (name, desc) in SERVICES.items():
        us = [u for u in units.get(sid, []) if u["enabled"] not in ("not-found", "unknown")]
        on = [u for u in us if u["active"] in ("active", "activating", "reloading")]
        en = [u for u in us if u["enabled"] in ENABLED]
        state = ("not installed" if not us else "on" if on and len(en) == len(us) else "running but disabled" if on
                 else "off" if not en else "stopped")
        out.append({"id": sid, "name": name, "desc": desc, "state": state, "units": units.get(sid, [])})
    return out
# "Live right now": the modules that stream, and how each says it is streaming
STREAMS = {
    "shell": ("Shell", lambda s: s.get("sessions", 0) > 0 and ("Web shell open", "%d open" % s["sessions"])),
    "screen": ("Screen mirror", lambda s: s.get("viewers", 0) > 0 and (
        "Screen mirror on", "%d watching%s" % (s["viewers"], ", remote control" if s.get("control") else ""))),
    "camera": ("Camera", lambda s: s.get("state") == "live" and ("Camera live", "%d watching" % s.get("viewers", 0))),
    "intercom": ("Intercom", lambda s: {"connected": ("Listening (Camera page)" if s.get("listen") else "Intercom call",
                                                       "%d s" % s.get("seconds", 0)),
                                         "ringing_site": ("Calling the site", ""),
                                         "ringing_user": ("The site is calling", "")}.get(s.get("state"))),
    "serial": ("Serial", lambda s: s.get("sessions", 0) > 0 and ("Serial console open", ", ".join(s.get("open", [])))),
    "usbip": ("USB passthrough", lambda s: bool(s.get("shared")) and ("USB shared", ", ".join(s["shared"]))),
    "subghz": ("Sub-GHz", lambda s: bool(s.get("tool")) and ("Sub-GHz radio on", s["tool"])),
}


def parse_dpkg(text):
    """dpkg-query -W -f '${Package}\\t${Version}\\t${db:Status-Abbrev}\\n' output -> {package: version}, installed only."""
    out = {}
    for line in text.splitlines():
        f = line.split("\t")
        if len(f) >= 3 and f[2][:2] in ("ii", "hi"):
            out[f[0]] = f[1]
    return out


def app_state(units, active):
    """The shown state from systemctl is-active answers ({unit: text}); no units: an app the Cardputer launches."""
    if not units:
        return "app"
    svc = active.get(units[0], "unknown")
    if svc == "active":
        return "running"
    if len(units) > 1 and active.get(units[1]) == "active":
        return "on demand"
    return svc


def mem_report(ps_text, top=12):
    """ps -eo rss=,comm= output -> 'name  NN MB' lines, the biggest first, same names added up."""
    tot = {}
    for line in ps_text.splitlines():
        f = line.split(None, 1)
        if len(f) == 2 and f[0].isdigit():
            tot[f[1].strip()] = tot.get(f[1].strip(), 0) + int(f[0])
    rows = sorted(tot.items(), key=lambda kv: -kv[1])[:top]
    w = max([len(n) for n, _ in rows] + [4])
    return "\n".join("%-*s %5.1f MB" % (w, n, kb / 1024) for n, kb in rows)


class System:
    def __init__(self, app, modules, run=subprocess.run, root="/", out_dir=OUT_DIR, exit_fn=os._exit,
                 restart_delay=0.5, clock=time.time):
        self.app, self.mods, self.run, self.root, self.out_dir = app, modules, run, root, out_dir
        self.exit, self.delay, self.clock = exit_fn, restart_delay, clock
        self.cache = (0.0, None)   # (when, apps)
        self.cpu_last = None       # (idle, total) jiffies at the last call
        self.lock = asyncio.Lock()  # one script at a time
        app.system = self   # the usbip module runs its root verbs through _root_verb
        app.route("GET", "/api/system", self._system)
        app.route("GET", "/api/live", self._live)
        app.route("GET", "/api/scripts", self._scripts)
        app.route("POST", "/api/scripts/run", self._run_script)
        app.route("GET", "/api/services", self._services)
        app.route("POST", "/api/services/set", self._set_service)

    # ---- reading the device (executor) ----
    def _p(self, *parts):
        return os.path.join(self.root, *parts)

    def _read(self, *parts):
        try:
            with open(self._p(*parts)) as f:
                return f.read()
        except OSError:
            return ""

    def _cmd(self, argv, timeout=5):
        try:
            return self.run(argv, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as e:
            return subprocess.CompletedProcess(argv, 127, "", str(e))

    def apps(self):
        """[{name, package, version, state}], cached CACHE_S seconds (dpkg-query and systemctl cost a fork each)."""
        at, cached = self.cache
        if cached is not None and self.clock() - at < CACHE_S:
            return cached
        pkgs = [a[1] for a in APPS]
        vers = parse_dpkg(self._cmd([DPKG_QUERY, "-W", "-f", "${Package}\t${Version}\t${db:Status-Abbrev}\n"] + pkgs).stdout)
        units = [u for a in APPS for u in a[2]]
        answers = self._cmd([SYSTEMCTL, "is-active"] + units).stdout.split()   # one line per unit, in order
        active = dict(zip(units, answers))
        out = []
        for name, pkg, us in APPS:
            ver = __version__ if pkg == "jbweb" else vers.get(pkg)
            out.append({"name": name, "package": pkg, "version": ver,
                        "state": app_state(us, active) if ver or pkg == "jbweb" else "not installed"})
        self.cache = (self.clock(), out)
        return out

    def mem(self):
        kv = dict(re.findall(r"^(\w+):\s+(\d+)", self._read("proc", "meminfo"), re.M))
        mb = lambda k: int(kv[k]) // 1024 if k in kv else None
        return {"total_mb": mb("MemTotal"), "avail_mb": mb("MemAvailable")}

    def cpu(self):
        f = self._read("proc", "stat").split("\n", 1)[0].split()
        pct = None
        if len(f) > 5 and f[0] == "cpu":
            n = [int(x) for x in f[1:]]
            idle, total = n[3] + (n[4] if len(n) > 4 else 0), sum(n)
            last, self.cpu_last = self.cpu_last, (idle, total)
            if last and total > last[1]:   # since the last look; the first look is since boot
                pct = round(100 * (1 - (idle - last[0]) / (total - last[1])))
            elif total:
                pct = round(100 * (1 - idle / total))
        t = self._read("sys", "class", "thermal", "thermal_zone0", "temp").strip()
        return {"pct": pct, "temp_c": round(int(t) / 1000, 1) if t.lstrip("-").isdigit() else None}

    def disk(self):
        try:
            st = os.statvfs(self.root)
        except OSError:
            return {"total_gb": None, "free_gb": None}
        gb = lambda blocks: round(blocks * st.f_frsize / 1e9, 1)
        return {"total_gb": gb(st.f_blocks), "free_gb": gb(st.f_bavail)}

    def info(self):
        rel = dict(re.findall(r'^(\w+)="?([^"\n]*)"?', self._read("etc", "os-release"), re.M))
        up = self._read("proc", "uptime").split()
        return {"host": socket.gethostname(), "os": rel.get("PRETTY_NAME"), "uptime_s": int(float(up[0])) if up else None,
                "mem": self.mem(), "cpu": self.cpu(), "disk": self.disk(), "apps": self.apps(), "version": __version__,
                "edition": edition()}

    # ---- live right now ----
    def live(self):
        """{live: [{id, title, detail, href}], idle: [titles]}: what streams now, from the modules' own statuses."""
        out, idle = [], []
        for mid, (title, says) in STREAMS.items():
            entry = self.mods.live.get(mid)
            if not entry:
                continue
            try:
                hit = says(entry[0].status() or {})
            except Exception:
                log.exception("module %s status failed", mid)
                continue
            if hit:
                out.append({"id": mid, "title": hit[0], "detail": hit[1], "href": "#m/" + mid})
            else:
                idle.append(title)
        fw = getattr(self.app, "fw_live", None)   # a firewall change armed to undo itself (firewall.py)
        hit = fw() if fw else None
        if hit:
            out.insert(0, hit)
        lp = getattr(self.app, "lp_live", None)   # low-power mode (devctl.py)
        hit = lp() if lp else None
        if hit:
            out.insert(0, hit)
        bt = getattr(self.app, "bt_live", None)   # a device connected to cp0 over Bluetooth (bluetooth.py)
        hit = bt() if bt else None
        if hit:
            out.append(hit)
        return {"live": out, "idle": idle}

    # ---- scripts ----
    def _mtime(self, path):
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return None

    def _root_verb(self, verb):
        code_path, out_path = (os.path.join(self.out_dir, verb + ext) for ext in (".code", ".out"))
        before = self._mtime(code_path)   # the helper rewrites .code last: changed means this run's output
        argv = [SYSTEMCTL, "start"] + (["--no-block"] if verb in ("reboot", "poweroff") else []) + ["jbweb-script@%s.service" % verb]
        r = self._cmd(argv, timeout=ROOT_TIMEOUT + 30)
        if verb in ("reboot", "poweroff") and r.returncode == 0:
            return 0, "Rebooting." if verb == "reboot" else "Powering off."
        try:
            now = self._mtime(code_path)
            fresh = now is not None and now != before
            with open(code_path) as f:
                code = int(f.read().strip())
            with open(out_path, errors="replace") as f:
                out = f.read(MAX_OUT)
        except (OSError, ValueError):
            fresh = False
        if not fresh:   # the unit did not run the helper (polkit refused, unit missing): systemctl says why
            return r.returncode or 1, (r.stderr or r.stdout or "the script did not run").strip()
        return code, out

    def run_verb(self, verb):
        if verb == "mem-report":
            r = self._cmd([PS, "-eo", "rss=,comm="])
            return (0, mem_report(r.stdout)) if r.returncode == 0 else (r.returncode, r.stderr.strip())
        if verb == "restart-jbweb":
            return 0, "Restarting jbweb."
        return self._root_verb(verb)

    # ---- HTTP ----
    async def _system(self, req):
        return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.info))

    async def _live(self, req):
        return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.live))

    async def _scripts(self, req):
        return Response.json([{"verb": v, "title": t, "desc": d, "button": b, "confirm": c, "done": done, "danger": dg}
                              for v, (t, d, b, c, done, _root, dg) in SCRIPTS.items()])

    async def _run_script(self, req):
        body = req.json()
        if not isinstance(body, dict) or body.get("verb") not in SCRIPTS:
            return Response.json({"err": "unknown script"}, 400)
        verb = body["verb"]
        if body.get("confirm") is not True:   # the page asks first; a bare POST is refused
            return Response.json({"err": "confirm required"}, 400)
        if self.lock.locked():
            return Response.json({"err": "another script is running"}, 409)
        who = req.peer[0] if req.peer else "?"
        async with self.lock:
            code, out = await asyncio.get_running_loop().run_in_executor(None, self.run_verb, verb)
        self.app.store.log("action", "web", who, "script %s: exit %d" % (verb, code))
        if verb == "restart-jbweb":
            asyncio.get_running_loop().call_later(self.delay, self.exit, 75)  # non-zero: Restart=always restarts it
        return Response.json({"ok": code == 0, "verb": verb, "code": code, "out": out})

    # ---- services: switch back on what cp0-tune turned off (or off again); independent of the tune's state ----
    async def _services(self, req):
        code, out = await asyncio.get_running_loop().run_in_executor(None, self._root_verb, "svc-status")
        if code != 0:
            return Response.json({"err": out or "could not read the services"}, 502)
        return Response.json(service_rows(out))

    async def _set_service(self, req):
        body = req.json()
        if not isinstance(body, dict) or body.get("id") not in SERVICES or not isinstance(body.get("on"), bool):
            return Response.json({"err": "unknown service"}, 400)
        if body.get("confirm") is not True:
            return Response.json({"err": "confirm required"}, 400)
        if self.lock.locked():
            return Response.json({"err": "another script is running"}, 409)
        sid, on = body["id"], body["on"]
        async with self.lock:
            code, out = await asyncio.get_running_loop().run_in_executor(
                None, self._root_verb, "svc-%s-%s" % (sid, "on" if on else "off"))
        self.app.store.log("action", "web", req.peer[0] if req.peer else "?",
                           "service %s %s: exit %d" % (sid, "on" if on else "off", code))
        return Response.json({"ok": code == 0, "id": sid, "code": code, "out": out})

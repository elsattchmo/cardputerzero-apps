import asyncio
import os
import re
import subprocess
import tempfile
import time
import unittest

from jbweb import __version__
from jbweb.modules import Module
from jbweb.system import SCRIPTS, System, app_state, mem_report, parse_dpkg
from tests.test_modules import Base, call, jcall
from tests.util import until

DPKG = ("jbweb\t0.3.0\tii \njumpbox\t0.3.1\tii \nmeshprobe\t0.1.1\tii \n"
        "lanprobe\t0.1.3\trc \ntailscale\t1.104.7\tii \n")
# systemctl is-active, one line per unit in APPS order: jbwebd, jumpboxd, tailscaled
ACTIVE = "active\nactive\nfailed\n"
PS = "  38000 tailscaled\n  18000 python3\n  17000 M5Cardputer\n   9000 python3\n    500 sh\n"


class Fake(Module):
    def __init__(self, mid, st):
        super().__init__()
        self.id, self.st = mid, st

    def status(self):
        return self.st


class SysBase(Base):
    known = {"shell": ("Shell", False), "screen": ("Screen", False), "camera": ("Camera", True), "intercom": ("Intercom", False)}
    statuses = {"shell": {"sessions": 1, "max": 2, "helper": True}, "screen": {"viewers": 0},
                "camera": {"state": "idle", "viewers": 0}, "intercom": {"state": "connected", "seconds": 42}}

    def loader(self, mid):
        return Fake(mid, self.statuses[mid])

    def reply(self, line):
        return b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.root = os.path.join(self.d.name, "root")
        for p, text in (("proc/meminfo", "MemTotal:  424000 kB\nMemFree: 100000 kB\nMemAvailable:  219136 kB\n"),
                        ("proc/stat", "cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 2 3\n"), ("proc/uptime", "2460.5 100\n"),
                        ("sys/class/thermal/thermal_zone0/temp", "48312\n"), ("etc/os-release", 'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\n')):
            os.makedirs(os.path.dirname(os.path.join(self.root, p)), exist_ok=True)
            with open(os.path.join(self.root, p), "w") as f:
                f.write(text)
        self.out = os.path.join(self.d.name, "out")
        os.makedirs(self.out)
        self.runs, self.exits, self.helper = [], [], {}
        self.mods.load()
        self.sys = System(self.app, self.mods, run=self.fake_run, root=self.root, out_dir=self.out,
                          exit_fn=self.exits.append, restart_delay=0.05)

    def fake_run(self, argv, **kw):
        self.runs.append(argv)
        if argv[0].endswith("dpkg-query"):
            return subprocess.CompletedProcess(argv, 1, DPKG, "dpkg-query: no packages found matching linkprobe\n")
        if argv[:2] == ["/usr/bin/systemctl", "is-active"]:
            return subprocess.CompletedProcess(argv, 3, ACTIVE, "")
        if argv[0].endswith("ps"):
            return subprocess.CompletedProcess(argv, 0, PS, "")
        if argv[:2] == ["/usr/bin/systemctl", "start"]:
            verb = argv[-1][len("jbweb-script@"):-len(".service")]
            if verb in self.helper:   # the helper ran: it leaves output and code for jbweb
                code, out = self.helper[verb]
                with open(os.path.join(self.out, verb + ".out"), "w") as f:
                    f.write(out)
                with open(os.path.join(self.out, verb + ".code"), "w") as f:
                    f.write("%d\n" % code)
                return subprocess.CompletedProcess(argv, 0 if code == 0 else 1, "", "")
            return subprocess.CompletedProcess(argv, 4, "", "Failed to start %s: Access denied\n" % argv[-1])
        raise AssertionError(argv)

    def actions(self):
        return [r["text"] for r in self.store.log_get() if r["kind"] == "action"]



class SystemTest(SysBase):
    # ---- parsing ----
    def test_parse_dpkg_installed_only(self):
        self.assertEqual(parse_dpkg(DPKG), {"jbweb": "0.3.0", "jumpbox": "0.3.1",
                                            "meshprobe": "0.1.1", "tailscale": "1.104.7"})

    def test_app_state(self):
        self.assertEqual(app_state(("a.service",), {"a.service": "active"}), "running")
        self.assertEqual(app_state(("a.service", "a.socket"), {"a.service": "inactive", "a.socket": "active"}), "on demand")
        self.assertEqual(app_state(("a.service", "a.socket"), {"a.service": "failed", "a.socket": "inactive"}), "failed")
        self.assertEqual(app_state((), {}), "app")

    def test_mem_report_adds_same_names_biggest_first(self):
        lines = mem_report(PS).splitlines()
        self.assertEqual([ln.split()[0] for ln in lines], ["tailscaled", "python3", "M5Cardputer", "sh"])
        self.assertIn("26.4 MB", lines[1])   # 18000 + 9000 kB

    # ---- /api/system ----
    async def test_system_versions_states_and_device(self):
        st, s = await jcall(self.port, "GET", "/api/system")
        self.assertEqual(st, 200)
        apps = {a["package"]: (a["version"], a["state"]) for a in s["apps"]}
        self.assertEqual(apps, {"jbweb": (__version__, "running"), "jumpbox": ("0.3.1", "running"),
                                "meshprobe": ("0.1.1", "app"),
                                "lanprobe": (None, "not installed"), "linkprobe": (None, "not installed"),
                                "tailscale": ("1.104.7", "failed")})
        self.assertEqual(s["mem"], {"total_mb": 414, "avail_mb": 214})
        self.assertEqual(s["cpu"], {"pct": 20, "temp_c": 48.3})
        self.assertEqual((s["os"], s["uptime_s"]), ("Debian GNU/Linux 13 (trixie)", 2460))
        self.assertIsNotNone(s["disk"]["total_gb"])
        n = len(self.runs)
        await jcall(self.port, "GET", "/api/system")
        self.assertEqual(len(self.runs), n)   # versions and states are cached
        self.sys.cache = (time.time() - 60, self.sys.cache[1])
        await jcall(self.port, "GET", "/api/system")
        self.assertEqual(len(self.runs), n + 2)

    async def test_edition_public_without_the_add_on(self):
        """jbweb without its add-on (or with it hidden): the public edition, in /api/system and /api/status."""
        st, s = await jcall(self.port, "GET", "/api/system")
        self.assertEqual((st, s["edition"], s["version"]), (200, "public", __version__))
        st, s = await jcall(self.port, "GET", "/api/status")
        self.assertEqual((st, s["edition"]), (200, "public"))

    async def test_system_needs_login(self):
        self.app.authenticate = lambda req: None
        self.assertEqual((await call(self.port, "GET", "/api/system"))[0], 401)

    # ---- live right now ----
    async def test_live_right_now(self):
        st, j = await jcall(self.port, "GET", "/api/live")
        self.assertEqual(st, 200)
        self.assertEqual(j["live"], [{"id": "shell", "title": "Web shell open", "detail": "1 open", "href": "#m/shell"},
                                     {"id": "intercom", "title": "Intercom call", "detail": "42 s", "href": "#m/intercom"}])
        self.assertEqual(j["idle"], ["Screen mirror", "Camera"])
        self.statuses["camera"].update(state="live", viewers=2)
        self.statuses["screen"].update(viewers=1, control=True)
        self.mods.disable("intercom")   # off: neither live nor idle
        j = (await jcall(self.port, "GET", "/api/live"))[1]
        self.assertEqual([(x["id"], x["detail"]) for x in j["live"]],
                         [("shell", "1 open"), ("screen", "1 watching, remote control"), ("camera", "2 watching")])
        self.assertEqual(j["idle"], [])

    # ---- scripts ----
    async def test_script_list_is_the_allow_list(self):
        st, j = await jcall(self.port, "GET", "/api/scripts")
        self.assertEqual([s["verb"] for s in j], list(SCRIPTS))
        self.assertEqual({"hdmi-on", "tune-status", "tune-apply", "tune-revert", "mem-report", "restart-jbweb", "reboot"}, set(SCRIPTS))
        self.assertTrue(all(s["confirm"] for s in j))
        self.assertTrue(next(s for s in j if s["verb"] == "reboot")["danger"])

    async def test_unknown_verb_400_and_nothing_runs(self):
        for body in ({"verb": "rm -rf /", "confirm": True}, {"verb": "hdmi-on;reboot", "confirm": True}, {"confirm": True}, ["hdmi-on"]):
            st, j = await jcall(self.port, "POST", "/api/scripts/run", body)
            self.assertEqual(st, 400, body)
        self.assertEqual(self.runs, [])

    async def test_csrf_required(self):
        st, _, _ = await call(self.port, "POST", "/api/scripts/run", {"verb": "mem-report", "confirm": True}, csrf=None)
        self.assertEqual(st, 403)
        self.assertEqual(self.runs, [])

    async def test_confirm_required(self):
        for c in (None, False, "yes", 1):
            body = {"verb": "reboot"} if c is None else {"verb": "reboot", "confirm": c}
            st, j = await jcall(self.port, "POST", "/api/scripts/run", body)
            self.assertEqual((st, j["err"]), (400, "confirm required"))
        self.assertEqual(self.runs, [])

    async def test_mem_report_output_captured_and_logged(self):
        st, j = await jcall(self.port, "POST", "/api/scripts/run", {"verb": "mem-report", "confirm": True})
        self.assertEqual((st, j["ok"], j["code"]), (200, True, 0))
        self.assertIn("tailscaled", j["out"])
        self.assertEqual(self.runs, [["/usr/bin/ps", "-eo", "rss=,comm="]])
        self.assertEqual(self.actions(), ["script mem-report: exit 0"])
        self.assertEqual(self.store.log_get()[0]["src"], "127.0.0.1")   # who

    async def test_root_verb_through_the_helper_unit(self):
        self.helper["tune-status"] = (0, "applied:   no\nHDMI:      on\n")
        st, j = await jcall(self.port, "POST", "/api/scripts/run", {"verb": "tune-status", "confirm": True})
        self.assertEqual(self.runs, [["/usr/bin/systemctl", "start", "jbweb-script@tune-status.service"]])
        self.assertEqual((j["ok"], j["code"], j["out"]), (True, 0, "applied:   no\nHDMI:      on\n"))
        self.helper["tune-apply"] = (1, "already applied: revert first\n")
        j = (await jcall(self.port, "POST", "/api/scripts/run", {"verb": "tune-apply", "confirm": True}))[1]
        self.assertEqual((j["ok"], j["code"], j["out"]), (False, 1, "already applied: revert first\n"))
        self.assertEqual(self.actions(), ["script tune-apply: exit 1", "script tune-status: exit 0"])

    async def test_root_verb_refused_is_not_an_old_output(self):
        with open(os.path.join(self.out, "hdmi-on.out"), "w") as f:
            f.write("an earlier run\n")
        with open(os.path.join(self.out, "hdmi-on.code"), "w") as f:
            f.write("0\n")
        old = time.time() - 3600
        os.utime(os.path.join(self.out, "hdmi-on.code"), (old, old))
        j = (await jcall(self.port, "POST", "/api/scripts/run", {"verb": "hdmi-on", "confirm": True}))[1]
        self.assertEqual((j["ok"], j["code"]), (False, 4))
        self.assertIn("Access denied", j["out"])
        self.assertEqual(self.actions(), ["script hdmi-on: exit 4"])

    async def test_reboot_does_not_wait(self):
        self.helper["reboot"] = (0, "")
        j = (await jcall(self.port, "POST", "/api/scripts/run", {"verb": "reboot", "confirm": True}))[1]
        self.assertEqual(self.runs, [["/usr/bin/systemctl", "start", "--no-block", "jbweb-script@reboot.service"]])
        self.assertTrue(j["ok"])

    def test_poweroff_is_a_helper_verb_not_a_page_script(self):
        self.helper["poweroff"] = (0, "")
        self.runs.clear()
        self.assertEqual(self.sys._root_verb("poweroff"), (0, "Powering off."))
        self.assertEqual(self.runs, [["/usr/bin/systemctl", "start", "--no-block", "jbweb-script@poweroff.service"]])
        self.assertNotIn("poweroff", SCRIPTS)   # power.py's critical battery only
        pk = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging")
        with open(os.path.join(pk, "50-jbweb.rules")) as fh:
            group = re.search(r"/\^jbweb-script@\((.*)\)\\\.service\$/", fh.read()).group(1)
        self.assertIn("poweroff", group.split("|"))   # a whole alternative of the anchored verb group
        with open(os.path.join(pk, "jbweb-script")) as fh:
            sh = fh.read()
        self.assertRegex(sh, r"(?m)^    hdmi-on \|.*\| poweroff \|.*\) ;;$")              # accepted verb
        self.assertRegex(sh, r'(?m)^        poweroff\) echo "powering off"; "\$SYSTEMCTL" poweroff ;;')  # its branch

    async def test_restart_jbweb_exits_75_after_answering(self):
        st, j = await jcall(self.port, "POST", "/api/scripts/run", {"verb": "restart-jbweb", "confirm": True})
        self.assertEqual((st, j["ok"]), (200, True))
        await until(lambda: self.exits)
        self.assertEqual(self.exits, [75])
        self.assertEqual(self.runs, [])
        self.assertEqual(self.actions(), ["script restart-jbweb: exit 0"])

    async def test_one_script_at_a_time(self):
        await self.sys.lock.acquire()
        try:
            st, j = await jcall(self.port, "POST", "/api/scripts/run", {"verb": "mem-report", "confirm": True})
        finally:
            self.sys.lock.release()
        self.assertEqual((st, j["err"]), (409, "another script is running"))


class StatusTest(Base):
    def reply(self, line):
        return b"OK ap=1 routing=1 busy=0 ssid=JB channel=6 clients=0 uplink=wired internet=1 tailscale=on profiles=- clients_list=- err=-\n"

    async def test_status_has_host_and_eth(self):
        eth = os.path.join(self.d.name, "eth0")
        os.makedirs(eth)
        self.app.eth_path = eth
        st, j = await jcall(self.port, "GET", "/api/status")
        self.assertIsNone(j["eth"])                      # no operstate: no Ethernet
        self.assertTrue(j["host"])
        with open(os.path.join(eth, "operstate"), "w") as f:
            f.write("up\n")
        with open(os.path.join(eth, "speed"), "w") as f:
            f.write("100\n")
        self.assertEqual((await jcall(self.port, "GET", "/api/status"))[1]["eth"], {"up": True, "speed": 100})
        with open(os.path.join(eth, "operstate"), "w") as f:
            f.write("down\n")
        with open(os.path.join(eth, "speed"), "w") as f:
            f.write("-1\n")
        self.assertEqual((await jcall(self.port, "GET", "/api/status"))[1]["eth"], {"up": False, "speed": None})


SVC_OUT = ("lightdm lightdm.service disabled inactive\nbluetooth bluetooth.service enabled active\n"
           "btaudio bluealsa.service disabled active\nbtaudio bluealsa-aplay.service disabled inactive\n"
           "nfs rpcbind.socket disabled inactive\nnfs rpcbind.service disabled inactive\nnfs nfs-blkmap.service disabled inactive\n"
           "udisks2 udisks2.service enabled failed\naccounts accounts-daemon.service not-found inactive\n"
           "zeroclaw zeroclaw.service enabled active\nother other.socket enabled active\n")   # not a Services id: ignored


class ServicesTest(SysBase):
    def test_rows_and_states(self):
        from jbweb.system import service_rows
        st = {r["id"]: r["state"] for r in service_rows(SVC_OUT)}
        self.assertEqual(st, {"lightdm": "off", "bluetooth": "on", "btaudio": "running but disabled", "nfs": "off",
                              "udisks2": "stopped", "accounts": "not installed", "raspyjack": "not installed",
                              "caddy": "not installed", "gps": "not installed", "zeroclaw": "on"})
        self.assertIn("needs HDMI on", next(r for r in service_rows("") if r["id"] == "lightdm")["desc"])

    def test_ids_match_the_helper_and_polkit(self):
        from jbweb.system import SERVICES
        pk = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging")
        with open(os.path.join(pk, "jbweb-script")) as f:
            ids = next(ln for ln in f if ln.startswith("SVC_IDS=")).split('"')[1].split()
        self.assertEqual(ids, list(SERVICES))
        with open(os.path.join(pk, "50-jbweb.rules")) as f:
            self.assertIn("svc-(%s)-(on|off)" % "|".join(SERVICES), f.read())

    async def test_list_through_the_helper(self):
        self.helper["svc-status"] = (0, SVC_OUT)
        st, j = await jcall(self.port, "GET", "/api/services")
        self.assertEqual(self.runs, [["/usr/bin/systemctl", "start", "jbweb-script@svc-status.service"]])
        self.assertEqual((st, j[1]["id"], j[1]["state"]), (200, "bluetooth", "on"))
        self.runs.clear()
        del self.helper["svc-status"]
        st, j = await jcall(self.port, "GET", "/api/services")
        self.assertEqual(st, 502)
        self.assertIn("Access denied", j["err"])

    async def test_switch_grouped_row_and_user_unit(self):
        self.helper["svc-btaudio-on"] = (0, "bluealsa.service: active\nbluealsa-aplay.service: active\n")
        self.helper["svc-zeroclaw-off"] = (0, "zeroclaw.service: inactive\n")
        st, j = await jcall(self.port, "POST", "/api/services/set", {"id": "btaudio", "on": True, "confirm": True})
        self.assertEqual((st, j["ok"]), (200, True))
        st, j = await jcall(self.port, "POST", "/api/services/set", {"id": "zeroclaw", "on": False, "confirm": True})
        self.assertEqual(self.runs, [["/usr/bin/systemctl", "start", "jbweb-script@svc-btaudio-on.service"],
                                     ["/usr/bin/systemctl", "start", "jbweb-script@svc-zeroclaw-off.service"]])
        self.assertEqual(self.actions(), ["service zeroclaw off: exit 0", "service btaudio on: exit 0"])

    async def test_unknown_id_400_csrf_and_confirm(self):
        for body in ({"id": "sshd", "on": True, "confirm": True}, {"id": "bluetooth.service", "on": True, "confirm": True},
                     {"id": "bluetooth", "on": "yes", "confirm": True}, {"unit": "bluetooth.service", "on": True, "confirm": True}):
            self.assertEqual((await jcall(self.port, "POST", "/api/services/set", body))[0], 400, body)
        st, j = await jcall(self.port, "POST", "/api/services/set", {"id": "bluetooth", "on": True})
        self.assertEqual((st, j["err"]), (400, "confirm required"))
        st, _, _ = await call(self.port, "POST", "/api/services/set", {"id": "bluetooth", "on": True, "confirm": True}, csrf=None)
        self.assertEqual(st, 403)
        self.assertEqual(self.runs, [])


class SvcExtraTest(unittest.TestCase):
    """The root helper's Services ids: its own list, plus an add-on's svc-extra lines ("<id> <unit>"), none if absent."""
    SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging", "jbweb-script")

    def run_verb(self, verb, extra):
        with tempfile.TemporaryDirectory() as t:
            sc = os.path.join(t, "systemctl")
            with open(sc, "w") as f:
                f.write('#!/bin/sh\necho "$*" >>"%s"\necho active\n' % os.path.join(t, "log"))
            os.chmod(sc, 0o755)
            path = os.path.join(t, "svc-extra")
            if extra is not None:
                with open(path, "w") as f:
                    f.write(extra)
            env = dict(os.environ, JBW_TEST="1", JBW_OUT=os.path.join(t, "out"), JBW_SYSTEMCTL=sc, JBW_SVC_EXTRA=path)
            p = subprocess.run(["sh", self.SCRIPT, verb], env=env, capture_output=True, text=True)
            out = ""
            if os.path.exists(os.path.join(t, "out", verb + ".out")):
                with open(os.path.join(t, "out", verb + ".out")) as f:
                    out = f.read()
            return p.returncode, p.stderr, out

    def test_no_extra_file_no_extra_ids(self):
        rc, err, _ = self.run_verb("svc-addon-on", None)
        self.assertEqual((rc, err.strip()), (2, "jbweb-script: unknown service"))
        rc, _, out = self.run_verb("svc-status", None)
        self.assertEqual(rc, 0)
        self.assertNotIn("addon", out)

    def test_extra_ids_listed_and_switched(self):
        extra = "addon addon-bridge.socket\nbad line here\n"
        rc, _, out = self.run_verb("svc-status", extra)
        self.assertEqual(rc, 0)
        self.assertIn("addon addon-bridge.socket active active", out)
        rc, _, out = self.run_verb("svc-addon-on", extra)
        self.assertEqual((rc, out.splitlines()[-1]), (0, "addon-bridge.socket: active"))
        rc, err, _ = self.run_verb("svc-other-on", extra)
        self.assertEqual(rc, 2)

    def test_bad_extra_lines_are_ignored(self):
        """A unit starting with '-' (an option), with glob or odd characters, or a bad id: never used."""
        extra = "".join(ln + chr(10) for ln in ("evil --now.service", "evil -x.service", "glob *.service", "Bad-Id x.service",
                                                  "q a?b.service", "ok ok.socket"))
        rc, _, out = self.run_verb("svc-status", extra)
        self.assertEqual(rc, 0)
        self.assertIn("ok ok.socket active active", out)
        for bad in ("evil", "glob", "Bad-Id", "q "):
            self.assertNotIn(chr(10) + bad, out)
        for verb in ("svc-evil-on", "svc-glob-on", "svc-q-on"):
            rc, err, _ = self.run_verb(verb, extra)
            self.assertEqual((rc, err.strip()), (2, "jbweb-script: unknown service"), verb)

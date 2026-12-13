"""The service's control socket for jbweb (/run/cydscreen/app.sock), against a fake CYD link.

    python -m unittest discover -s apps/cydscreen/tests -v
"""
import base64
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_cydscreen import DIAG_LINE, NETS, Source, beacon, cz, frame, linked_cyd  # noqa: E402

HERE = os.path.join(os.path.dirname(__file__), "..")


def wait_for(cond, secs=5.0):
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.02)
    return cond()


def app_source():
    """The CYD app's C source: its own main.c and the views it shares with JumpBox."""
    src = ""
    for name in ("main.c", "views.c"):
        with open(os.path.join(HERE, "app", name)) as f:
            src += f.read()
    return src


@unittest.skipUnless(hasattr(socket, "AF_UNIX") and os.name == "posix", "Unix sockets")
class AppSock(unittest.TestCase):
    def setUp(self):
        d = self.d = tempfile.mkdtemp()
        self.saved = (cz.MONITOR_PATH, cz.MONITOR_REQUEST, cz.CAPTURES_DIR, cz.FIRMWARE_DIR, cz.SCAN_PATH, cz.battery,
                      cz.ota)
        cz.MONITOR_PATH, cz.MONITOR_REQUEST = os.path.join(d, "monitor.json"), os.path.join(d, "monitor.request")
        cz.CAPTURES_DIR, cz.SCAN_PATH = os.path.join(d, "captures"), os.path.join(d, "scan.json")
        cz.FIRMWARE_DIR = os.path.join(d, "fw")
        os.makedirs(os.path.join(cz.FIRMWARE_DIR, "cyd2usb"))
        with open(os.path.join(cz.FIRMWARE_DIR, "VERSION"), "w") as f:
            f.write("0.11.0\n")
        with open(os.path.join(cz.FIRMWARE_DIR, "cyd2usb", "firmware.bin"), "wb") as f:
            f.write(b"\xe9" * 5000)
        cz.battery = lambda: None
        svc = self.svc = cz.Service.__new__(cz.Service)
        svc.cfg = cz.Settings(os.path.join(d, "settings.conf"))
        svc.status, svc.mon_check_at = {"state": "searching"}, 0.0
        svc.set_status = lambda **kw: None
        svc.ctl = cz.Control(svc)
        os.mkdir(os.path.join(d, "run"))
        self.path = os.path.join(d, "run", "app.sock")
        self.assertTrue(svc.ctl.start(self.path))
        self.addCleanup(svc.ctl.stop)
        self.loop_stop, self.loop_errors, self.threads = False, [], []

    def tearDown(self):
        self.loop_stop = True
        for t in self.threads:   # done before the paths go back: a late pass would write into the next test's
            t.join(5)
        (cz.MONITOR_PATH, cz.MONITOR_REQUEST, cz.CAPTURES_DIR, cz.FIRMWARE_DIR, cz.SCAN_PATH, cz.battery,
         cz.ota) = self.saved

    def link(self, fw="0.11.0", kind="usb", dev=None):
        """A linked CYD (or dev) and the screen loop's part (the jobs, monitor_tick) running in a thread."""
        svc = self.svc
        cyd, link, info = linked_cyd(fw, dev, on_scan=svc.on_scan, on_ble=svc.on_ble, on_sd=svc.on_sd)
        m = cz.Mirror(link, Source([frame(320, 170)]), info, follow_backlight=False, status=False)
        svc.info, svc.kind = info, kind
        svc.status.update(state="linked", port="/dev/ttyUSB0", fps="12.5")
        svc.live = m

        def loop():
            while not self.loop_stop:
                if svc.live is None:   # between sessions (a Relink): a test links again with svc.live = m
                    time.sleep(0.02)
                    continue
                try:
                    svc.ctl.tick(m)
                    svc.monitor_tick(m, time.monotonic())
                    link.pump(0.02)
                except (cz.Relink, cz.LinkError):   # the session ends, as Service.session does it
                    svc.live = None
                except Exception as e:   # noqa: BLE001: the test reports it
                    self.loop_errors.append(e)
                    time.sleep(0.05)
        self.threads.append(threading.Thread(target=loop, daemon=True))
        self.threads[-1].start()
        return cyd, m

    def client(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(20)
        s.connect(self.path)
        self.addCleanup(s.close)
        return s, s.makefile("rb")

    def ask(self, req, conn=None):
        s, f = conn or self.client()
        s.sendall(json.dumps(req).encode() + b"\n")
        return json.loads(f.readline())

    # ---- status ----
    def test_socket_mode(self):
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o660")

    def test_a_command_keeps_the_cyd_awake_for_a_while(self):
        ctl = self.svc.ctl
        self.assertFalse(ctl.in_use())   # nobody asked yet: the CYD may sleep
        for cmd in ("status", "settings", "frame", "diag", "firmware", "screens"):   # reads: Home's polls let it sleep
            self.ask({"cmd": cmd})
            self.assertFalse(ctl.in_use(), cmd)
        self.ask({"cmd": "status", "use": True})   # the CYD page / the mirror: someone is looking
        self.assertTrue(ctl.in_use())
        ctl.used_at = -cz.IN_USE_S
        self.ask({"cmd": "set", "key": "brightness", "value": "40"})   # a change: use
        self.assertTrue(ctl.in_use())
        self.assertFalse(ctl.in_use(ctl.used_at + cz.IN_USE_S + 0.01))   # + a little: (t + S) - t can round below S
        self.ask({"cmd": "nope"})        # an unknown command doesn't count
        self.assertFalse(ctl.in_use(ctl.used_at + cz.IN_USE_S + 0.01))   # + a little: (t + S) - t can round below S

    def test_status_without_a_link(self):
        r = self.ask({"cmd": "status"})
        self.assertTrue(r["ok"])
        for k in ("version", "link", "port", "fw", "fw_bundled", "board", "screen", "fps", "mode", "busy",
                  "on_battery", "touch", "firmware"):
            self.assertIn(k, r)
        self.assertEqual((r["version"], r["link"], r["port"], r["fw"], r["screen"], r["busy"], r["touch"]),
                         (cz.VERSION, "none", None, None, None, "none", None))
        self.assertEqual((r["fw_bundled"], r["board"], r["mode"], r["on_battery"]),
                         ("0.11.0", "auto", "mirror", None))
        self.assertEqual(r["firmware"]["state"], "idle")

    def test_status_linked(self):
        self.link()
        self.svc.status.update(touch_x=10, touch_y=20, touch_down=1)
        cz.battery = lambda: (70, True, -300)
        r = self.ask({"cmd": "status"})
        self.assertEqual((r["link"], r["port"], r["fw"], r["screen"], r["fps"], r["on_battery"]),
                         ("usb", "/dev/ttyUSB0", "0.11.0", {"w": 320, "h": 240}, 12.5, True))
        self.assertEqual(r["touch"], {"x": 10, "y": 20, "down": True})

    def test_status_has_setup_connected_powered_caps(self):
        r = self.ask({"cmd": "status"})
        self.assertEqual(r["setup"], self.svc.cfg.get("setup"))
        self.assertEqual(r["connected"], {"kind": "none", "text": "not linked", "fps": 0.0})
        self.assertIn(r["powered"]["by"], ("cp0_grove", "cp0_usb", "own"))
        self.assertEqual(r["caps"]["scan"], {"ok": False, "why": "no CYD link"})
        self.link(kind="usb")
        self.svc.status.update(baud="2500000")
        r = self.ask({"cmd": "status"})
        self.assertEqual((r["connected"]["kind"], r["connected"]["text"], r["connected"]["fps"]), ("usb", "USB", 12.5))
        self.assertTrue(r["caps"]["scan"]["ok"])
        fields = self.svc.status_fields()
        self.assertEqual(fields["setup"], r["setup"])
        self.assertIn("scan", fields["can"].split(","))
        self.assertEqual(fields["connected"], "USB")

    def test_status_file_has_the_four_lines(self):
        """The C app shows these keys as they are: Connected, Powered, Can, Can't (and Now from busy)."""
        self.link(kind="usb")
        f = self.svc.status_fields()
        self.assertEqual((f["connected"], f["busy"]), ("USB", "none"))
        self.assertTrue(f["powered"].startswith("by "))
        self.assertTrue({"scan", "monitor", "sleep", "bench"} <= set(f["can"].split(",")))   # comma list of names
        self.svc.ctl.op = "video"
        f = self.svc.status_fields()
        self.assertEqual(f["busy"], "video")
        self.assertEqual(f["can"], "sleep")
        self.assertNotIn("scan", f["can"].split(","))
        self.assertIn("scan: busy: video", f["cant"].split(" | "))   # "name: why", joined by " | "
        self.svc.ctl.op = None

    def test_app_asks_for_caps_the_service_has(self):
        src = app_source()
        asked = set(re.findall(r'cap_ok\(a, "(\w+)"', src)) | set(re.findall(r'tool_row\(a, y, "[^"]+", "(\w+)"', src))
        self.assertEqual(asked, {"firmware", "scan", "monitor", "bench"})
        self.assertLessEqual(asked, set(cz.capabilities("grove", "usb", True, False, None, None, "none")))
        self.assertIn(r'{\"cmd\":\"bench\"', src)
        self.assertIn(r'{\"cmd\":\"firmware-update\"}', src)
        for old in ("--bench-all", "--update-firmware", "systemctl --user stop"):
            self.assertNotIn(old, src.replace("systemctl --user stop \" UNIT", ""))

    def test_video_page_uses_only_service_commands(self):
        src = app_source()
        cmds = set(re.findall(r'\\"cmd\\":\\"([a-z-]+)\\"', src))
        self.assertTrue({"video", "video-stop", "video-state", "video-pause", "video-mute", "video-volume", "videos",
                         "sinks"} <= cmds)
        self.assertTrue(cmds <= set(cz.Control.COMMANDS))
        self.assertIn('"Video"', src)

    def test_screens_page_uses_only_service_commands(self):
        src = app_source()
        cmds = set(re.findall(r'\\"cmd\\":\\"([a-z-]+)\\"', src))
        self.assertTrue({"screens", "screens-keyboard", "screens-close", "screens-open", "screens-move-up", "set"} <= cmds)
        self.assertTrue(cmds <= set(cz.Control.COMMANDS))
        for which in ("cp0", "cyd", "both"):   # the values the service accepts (cmd_screens_close)
            self.assertIn(r'\"which\":\"%s\"' % which, src)
        self.assertIn(r'\"to\":\"toggle\"', src)
        self.assertIn("Press again: unsaved work is lost", src)
        self.assertIn('"Screens"', src)
        tabs = re.search(r'TAB_NAMES\[NPAGES\] = \{([^}]*)\}', src).group(1)
        self.assertEqual(len(re.findall(r'"(\w+)"', tabs)), 8)
        self.assertLessEqual(sum(len(t) * 7 + 5 for t in re.findall(r'"(\w+)"', tabs)), 316)   # one line, 7 px a letter

    def test_views(self):
        """views.c (the pages the CYD app and JumpBox's CYD tab share) against a fake socket: the screens parser on
        real-shaped replies (40 apps with the longest ids and names; a 41st doesn't fit), the "press again" rule,
        set mode, video-stop, screens-close, and a missing service (app/test_views.c, built here with cc)."""
        import shutil
        import subprocess
        import tempfile
        if not shutil.which("cc"):
            self.skipTest("no C compiler")
        lp = os.path.join(HERE, "..", "linkprobe", "src")
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "test_views")
            subprocess.run(["cc", "-I" + lp, "-o", exe, os.path.join(HERE, "app", "test_views.c"),
                            os.path.join(HERE, "app", "views.c")], check=True)
            out = subprocess.run([exe], capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stderr), (0, ""))

    def test_status_while_asleep(self):
        self.svc.status.update(state="asleep")   # as CydSleep leaves it: live is None
        self.svc.kind = "grove"
        r = self.ask({"cmd": "status"})
        self.assertEqual(r["connected"]["text"], "asleep (on Grove)")
        self.assertEqual(r["caps"]["scan"], {"ok": False, "why": "the CYD is asleep (it wakes while this page is open)"})
        self.assertEqual(r["caps"]["firmware"]["why"], "the CYD is asleep (it wakes while this page is open)")
        self.assertTrue(r["caps"]["sleep"]["ok"])

    def test_version_is_the_package_version(self):
        with open(os.path.join(HERE, "app-builder.json")) as f:
            self.assertEqual(json.load(f)["version"], cz.VERSION)

    # ---- settings ----
    def test_schema_is_the_apps_settings(self):
        src = app_source()
        block = src[src.index("static const opt_t OPTS[] = {"):]
        block = block[:block.index("\n};")]
        opts = re.findall(r'\{"(\w+)", "([^"]+)", \{([^}]*)\}, \{([^}]*)\}\}', block)
        self.assertEqual(len(opts), 23)
        self.assertIn(("layout", "Layout", '"auto", "big", "classic"', '"Auto", "Big screen", "Classic"'), opts)
        pages = re.search(r'PAGE_NAMES\[NPAGES\] = \{([^}]*)\}', src).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', pages), ["Status", "Picture", "Connection", "Touch", "Power", "Tools", "Video", "Screens"])
        for key, label, vals, names in opts:
            s = cz.SCHEMA[key]
            self.assertEqual((s["type"], s["label"], s["choices"], s["names"]),
                             ("choice", label, re.findall(r'"([^"]*)"', vals), re.findall(r'"([^"]*)"', names)), key)
        self.assertEqual(set(cz.SCHEMA) - {k for k, *_ in opts}, {"wifi_ssid", "wifi_pass"})
        pic = src[src.index("} PIC[2] = {"):]
        pic = re.findall(r'\{"(\w+)", "([^"]+)", \{([^}]*)\}, \{([^}]*)\}\}', pic[:pic.index("\n};")])
        self.assertEqual(pic, [o for o in opts if o[0] in ("mode", "fill")])   # views.c's Mode and fill rows

    def test_every_setting_has_a_section(self):
        for k, d in cz.SCHEMA.items():
            self.assertIn(d.get("group"), cz.GROUPS, k)
        # sections come out in GROUPS order (jbweb shows them in the schema's order)
        seen = list(dict.fromkeys(d["group"] for d in cz.SCHEMA.values()))
        self.assertEqual(seen, [g for g in cz.GROUPS if g in seen])

    def test_settings_hide_the_password(self):
        r = self.ask({"cmd": "settings"})
        self.assertEqual((r["values"]["quality"], r["values"]["wifi_pass"], r["schema"]["wifi_pass"]["set"]),
                         ("80", "", False))
        self.svc.cfg.save(wifi_ssid="home", wifi_pass="sekrit-pass")
        r = self.ask({"cmd": "settings"})
        self.assertEqual((r["values"]["wifi_ssid"], r["values"]["wifi_pass"], r["schema"]["wifi_pass"]["set"]),
                         ("home", "", True))
        self.assertNotIn("sekrit", json.dumps(r))

    def test_set_round_trip_and_rejects(self):
        r = self.ask({"cmd": "set", "key": "quality", "value": "90"})
        self.assertEqual((r["ok"], r["values"]["quality"]), (True, "90"))
        self.assertIsNone(self.svc.cfg.mtime)   # the screen loop rereads and applies it
        self.assertTrue(self.svc.cfg.load())
        self.assertEqual(self.svc.cfg.get("quality"), "90")
        self.assertTrue(self.ask({"cmd": "set", "key": "quality", "value": 60})["ok"])   # a number as well
        r = self.ask({"cmd": "set", "key": "wifi_pass", "value": "pass word"})
        self.assertEqual((r["ok"], r["values"]["wifi_pass"]), (True, ""))
        with open(self.svc.cfg.path) as f:
            text = f.read()
        self.assertIn("quality=60\n", text)
        self.assertIn("wifi_pass=pass word\n", text)
        for key, value in (("quality", "75"), ("mode", "on"), ("nope", "1"), ("mode", ["mirror"]), ("mode", True),
                           ("wifi_ssid", "x" * 33), ("wifi_ssid", "a\nmode=off"), ("wifi_pass", " lead"), (5, "x")):
            r = self.ask({"cmd": "set", "key": key, "value": value})
            self.assertFalse(r["ok"], (key, value))
            self.assertTrue(r["err"])
        self.svc.cfg.load()
        self.assertEqual(self.svc.cfg.get("mode"), "mirror")

    # ---- scan ----
    def test_scan(self):
        self.assertEqual(self.ask({"cmd": "scan"}), {"ok": False, "err": "no CYD link"})
        cyd, _ = self.link()
        cyd.networks = NETS
        r = self.ask({"cmd": "scan"})
        self.assertTrue(r["ok"], r)
        self.assertEqual([n["rssi"] for n in r["networks"]], [-40, -55, -60, -70, -90])
        self.assertLess(abs(r["at"] - time.time()), 5)
        self.svc.mon_running = True
        self.assertEqual(self.ask({"cmd": "scan"}), {"ok": False, "err": "busy: monitor"})
        self.svc.mon_running = False
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "none")

    def test_ble_scan(self):
        from test_p4 import BLE, RADIO_FEATURES, FakeP4
        self.assertEqual(self.ask({"cmd": "ble-scan"}), {"ok": False, "err": "no CYD link"})
        dev = FakeP4()
        dev.features, dev.ble = RADIO_FEATURES, BLE
        self.link(dev=dev)
        st = self.ask({"cmd": "status"})
        self.assertEqual((st["radio"], st["ble_scan"]), (True, True))
        self.svc.check_radio_board(self.svc.info, "usb")
        self.assertEqual(self.svc.status_fields()["radio"], 1)   # the CYD Screen app shows the radio rows
        for bad in ({"seconds": 0}, {"seconds": 31}, {"seconds": "5"}):
            self.assertFalse(self.ask(dict(bad, cmd="ble-scan"))["ok"], bad)
        r = self.ask({"cmd": "ble-scan", "seconds": 3})
        self.assertTrue(r["ok"], r)
        self.assertLess(abs(r["at"] - time.time()), 5)
        self.assertEqual(r["devices"], [
            {"mac": "00:11:22:33:44:55", "addr_type": "public", "rssi": -48, "company": 76, "name": "phone"},
            {"mac": "a1:b2:c3:d4:e5:f6", "addr_type": "random", "rssi": -70, "company": None, "name": ""}])
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "none")
        dev.radios.append((1, 0))   # Bluetooth switched off
        self.assertEqual(self.ask({"cmd": "ble-scan"}),
                         {"ok": False, "err": "Bluetooth is off or a scan is already running"})

    def test_sd(self):
        """0.26.2: the board's microSD card (CAPS sd): the control socket's sd probes it again, status says it, and
        --sd-info prints it; the CYD Screen app gets its Share row (status file sd=1)."""
        from test_p4 import RADIO_FEATURES, FakeP4
        self.assertEqual(self.ask({"cmd": "sd"}), {"ok": False, "err": "no CYD link"})
        dev = FakeP4()
        dev.features = RADIO_FEATURES + ("sd",)
        self.svc.top = None
        self.link(dev=dev)
        self.assertIsNone(self.ask({"cmd": "status"})["sd"])   # not asked yet this link
        card = {"state": "mounted", "fs": "FAT32", "size": 32 * 10 ** 9, "free": 10 ** 10, "error": ""}
        self.assertEqual(self.ask({"cmd": "sd"}), {"ok": True, "sd": card})
        self.assertEqual(self.ask({"cmd": "status"})["sd"], card)
        self.assertEqual(self.svc.status_fields()["sd"], 1)
        lines = []
        self.assertEqual(cz.sd_cli(out=lines.append, sock=self.path), 0)
        self.assertEqual(lines, ["SD mounted FAT32 32000000000 10000000000 ", "OK microSD 32.0 GB FAT32, 10.0 GB free"])

    def test_sd_on_a_cyd(self):
        self.svc.top = None
        self.link()
        self.assertIsNone(self.ask({"cmd": "status"})["sd"])
        self.assertEqual(self.svc.status_fields()["sd"], 0)
        self.assertEqual(self.ask({"cmd": "sd"}), {"ok": False, "err": "this board has no microSD card slot"})
        lines = []
        self.assertEqual(cz.sd_cli(out=lines.append, sock=self.path), 1)
        self.assertEqual(lines, ["FAIL this board has no microSD card slot"])

    def test_ble_scan_on_a_cyd(self):
        self.link()
        st = self.ask({"cmd": "status"})
        self.assertEqual((st["radio"], st["ble_scan"]), (False, False))
        self.assertEqual(self.svc.status_fields()["radio"], 0)
        self.assertEqual(self.ask({"cmd": "ble-scan"}), {"ok": False, "err": "this board has no Bluetooth scan"})

    def test_scan_old_firmware(self):
        self.link("0.8.0")
        self.assertEqual(self.ask({"cmd": "scan"}), {"ok": False, "err": "firmware older than 0.9"})

    # ---- monitor and captures ----
    def test_monitor_and_captures(self):
        cyd, _ = self.link()
        cyd.air = [(1000, 6, -50, beacon("aa:bb:cc:00:00:01", "home", 6)),
                   (2000, 6, -60, beacon("aa:bb:cc:00:00:02", "cafe", 6))]
        self.assertEqual(self.ask({"cmd": "monitor-state"}), {"ok": True, "running": False})
        for bad in ({"seconds": 5}, {"hop": False, "channel": 14}, {"hop": False}, {"hop": "yes"},
                    {"full": 1}, {"seconds": "60"}):
            self.assertFalse(self.ask(dict(bad, cmd="monitor"))["ok"], bad)
        r = self.ask({"cmd": "monitor", "hop": False, "channel": 6, "seconds": 30, "full": False})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "monitor")
        self.assertTrue(wait_for(lambda: self.ask({"cmd": "monitor-state"}).get("frames") == 2))
        self.assertEqual(self.ask({"cmd": "scan"})["err"], "busy: monitor")
        self.assertEqual(self.ask({"cmd": "bench", "seconds": 1})["err"], "busy: monitor")
        self.assertTrue(self.ask({"cmd": "monitor-stop"})["ok"])
        self.assertTrue(wait_for(lambda: not self.svc.mon_running))
        st = self.ask({"cmd": "monitor-state"})
        self.assertEqual((st["ok"], st["running"], st["ap_count"]), (True, False, 2))
        self.assertEqual(cyd.monitor[:1], b"\x00")   # the CYD's monitor is off again
        self.assertEqual(self.loop_errors, [])

        files = self.ask({"cmd": "captures"})["files"]
        self.assertEqual(len(files), 1)
        name = files[0]["name"]
        self.assertRegex(name, r"^cyd-\d{8}-\d{6}\.pcap$")
        with open(os.path.join(cz.CAPTURES_DIR, name), "rb") as f:
            whole = f.read()
        self.assertEqual(files[0]["size"], len(whole))
        got, off = b"", 0
        while True:
            r = self.ask({"cmd": "capture-read", "name": name, "offset": off, "len": 50})
            self.assertTrue(r["ok"], r)
            got += base64.b64decode(r["data"])
            off += 50
            if r["eof"]:
                break
        self.assertEqual((got, r["size"]), (whole, len(whole)))
        r = self.ask({"cmd": "capture-read", "name": name, "offset": len(whole) + 10})
        self.assertEqual((r["data"], r["eof"]), ("", True))
        for bad in ("../x", "cyd-1.pcap", "../captures/" + name, name + "\n", 5, None):
            for cmd in ("capture-read", "capture-delete"):
                self.assertFalse(self.ask({"cmd": cmd, "name": bad})["ok"], (cmd, bad))
        self.assertFalse(self.ask({"cmd": "capture-read", "name": name, "len": 65537})["ok"])
        self.assertFalse(self.ask({"cmd": "capture-read", "name": name, "offset": -1})["ok"])
        self.assertTrue(self.ask({"cmd": "capture-delete", "name": name})["ok"])
        self.assertEqual(self.ask({"cmd": "captures"})["files"], [])
        self.assertEqual(self.ask({"cmd": "capture-delete", "name": name})["err"], "no such capture")

    def test_monitor_needs_a_cable_and_firmware_0_10(self):
        self.assertEqual(self.ask({"cmd": "monitor", "hop": True}), {"ok": False, "err": "no CYD link"})
        self.link(kind="wifi")
        self.assertIn("cable", self.ask({"cmd": "monitor", "hop": True})["err"])
        self.svc.kind = "usb"
        self.svc.info = dict(self.svc.info, fw="0.9.0")
        self.assertEqual(self.ask({"cmd": "monitor"})["err"], "firmware older than 0.10")
        self.assertFalse(self.svc.mon_running)

    AIR = [(1000, 6, -50, beacon("aa:bb:cc:00:00:01", "home", 6)),
           (2000, 6, -60, beacon("aa:bb:cc:00:00:02", "cafe", 6)),
           (3000, 11, -70, beacon("aa:bb:cc:00:00:03", "shop", 11))]

    def stored(self, seconds, keep=None):
        """Own power + Wi-Fi: a monitor stored on the CYD; returns (cyd, mirror, monitor-state) once it is away."""
        self.svc.cfg.values["setup"] = "wifi"
        cyd, m = self.link("0.12.0", kind="wifi")
        cyd.idle = float("inf")   # a Wi-Fi link has no baud to fall back from while the CYD is away (a slow test)
        cyd.air = self.AIR
        if keep:
            cyd.store_keep = keep
        t0 = time.time()
        r = self.ask({"cmd": "monitor", "hop": True, "seconds": seconds})
        self.assertTrue(r["ok"], r)
        self.assertTrue(wait_for(lambda: self.svc.live is None))   # the CYD left the network: the session ended
        self.assertEqual(cyd.monitors[-1], b"\x01\x00" + cz.struct.pack("<H", cz.MON_DWELL_MS) + b"\x02" +
                         cz.struct.pack("<H", seconds))   # STORE, then the seconds
        st = self.ask({"cmd": "monitor-state"})
        self.assertEqual((st["state"], st["running"]), ("stored", True))
        self.assertAlmostEqual(st["back_at"], t0 + seconds, delta=3)
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "monitor")
        self.start = self.svc.mon_store["start"]
        return cyd, m, st

    def back(self, cyd, m, state=2):
        cyd.store_state = state   # its monitor is done and it rejoined: the run loop links again
        self.svc.live = m
        self.assertTrue(wait_for(lambda: not self.svc.mon_running))
        return self.ask({"cmd": "monitor-state"})

    def test_stored_monitor_on_wifi_fetches_after_return(self):
        cyd, m, st = self.stored(30)
        r = self.ask({"cmd": "monitor-stop"})
        self.assertFalse(r["ok"])
        self.assertIn("off the network until", r["err"])
        self.svc.stored_check(st["back_at"] + 59)   # the run loop, while it is away: not late yet
        self.assertEqual(self.ask({"cmd": "monitor-state"})["state"], "stored")
        self.assertNotIn(cz.MON_FETCH, cyd.log)
        st = self.back(cyd, m)
        self.assertNotIn("state", st)   # a normal finished run
        self.assertNotIn("error", st)
        self.assertEqual((st["running"], st["frames"], st["ap_count"], st["dropped"]), (False, 3, 3, 0))
        self.assertGreaterEqual(cyd.log.count(cz.MON_FETCH), 2)   # 2 records a packet: two packets
        self.assertEqual(self.recs(st), [d for *_, d in self.AIR])
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "none")
        self.assertEqual(self.loop_errors, [])

    def recs(self, st):
        """The one capture file's frames; their times checked against the store's start."""
        files = self.ask({"cmd": "captures"})["files"]
        self.assertEqual([f["name"] for f in files], [os.path.basename(st["file"])])
        from test_cydscreen import read_pcap
        recs = read_pcap(st["file"])[1]
        for r in recs:   # the CYD's clock at the first frame heard is the start, dropped frames or not
            us = next(u for u, *_, d in self.AIR if d == r["data"])
            self.assertAlmostEqual(r["t"], self.start + (us - self.AIR[0][0]) / 1e6, delta=2e-6)
        return [r["data"] for r in recs]

    def test_stored_times_stay_right_when_the_oldest_were_dropped(self):
        cyd, m, st = self.stored(30, keep=2)   # the ring held the newest 2 of 3
        st = self.back(cyd, m)
        self.assertEqual((st["frames"], st["dropped"]), (2, 1))
        self.assertEqual(self.recs(st), [d for *_, d in self.AIR[1:]])

    def test_stored_monitor_from_request_file_is_busy(self):
        self.svc.cfg.values["setup"] = "wifi"
        cyd, m = self.link("0.12.0", kind="wifi")
        cyd.idle = float("inf")   # as in stored()
        cyd.air = self.AIR
        with open(cz.MONITOR_REQUEST, "w") as f:   # as the CYD Screen app asks
            json.dump({"hop": True, "seconds": 30}, f)
        self.assertTrue(wait_for(lambda: self.svc.live is None))
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "monitor")
        st = self.ask({"cmd": "monitor-state"})
        self.assertEqual((st["running"], st["state"]), (True, "stored"))
        self.assertFalse(self.ask({"cmd": "capture-delete", "name": os.path.basename(st["file"])})["ok"])
        self.start = self.svc.mon_store["start"]
        st = self.back(cyd, m)
        self.assertEqual((st["running"], st["frames"]), (False, 3))
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "none")

    def test_stored_fetch_interrupted_after_deadline_resumes(self):
        cyd, m, st = self.stored(30)
        back_at = st["back_at"]
        cyd.fetch_glitch = True   # the link fails after the first packet
        cyd.store_state = 2
        self.svc.live = m
        self.assertTrue(wait_for(lambda: self.svc.live is None))
        self.assertTrue(self.svc.mon_running)
        self.svc.stored_check(back_at + 61)   # past the deadline, but it was back: not given up
        self.assertEqual(self.ask({"cmd": "monitor-state"})["state"], "stored")
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "monitor")
        st = self.back(cyd, m)
        self.assertEqual((st["running"], st["frames"]), (False, 3))
        self.assertNotIn("state", st)
        self.assertEqual(self.recs(st), [d for *_, d in self.AIR])   # the whole file, once

    def test_stored_capture_gone_removes_the_partial_file(self):
        cyd, m, st = self.stored(30)
        cyd.fetch_glitch, cyd.store_state = True, 2
        self.svc.live = m
        self.assertTrue(wait_for(lambda: self.svc.live is None))
        self.assertTrue(os.path.exists(st["file"]))   # half fetched
        st = self.back(cyd, m, state=0)   # it restarted meanwhile: the ring is gone
        self.assertEqual((st["state"], st["running"]), ("lost", False))
        self.assertEqual(self.ask({"cmd": "captures"})["files"], [])

    def test_stored_monitor_cyd_never_returns(self):
        cyd, m, st = self.stored(10)
        self.svc.stored_check(st["back_at"] + 61)
        st = self.ask({"cmd": "monitor-state"})
        self.assertEqual((st["state"], st["msg"], st["running"]), ("lost", "the CYD didn't come back", False))
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "none")
        self.assertTrue(self.ask({"cmd": "monitor-stop"})["ok"])
        self.assertEqual(self.loop_errors, [])

    def test_monitor_on_grove_unchanged(self):
        self.svc.cfg.values["setup"] = "grove"
        cyd, m = self.link("0.12.0", kind="grove")
        cyd.air = self.AIR
        r = self.ask({"cmd": "monitor", "hop": False, "channel": 6, "seconds": 30})
        self.assertTrue(r["ok"], r)
        self.assertTrue(wait_for(lambda: self.ask({"cmd": "monitor-state"}).get("frames") == 3))
        self.assertEqual(cyd.monitors[0], b"\x01\x06" + cz.struct.pack("<H", cz.MON_DWELL_MS) + b"\x00")
        self.assertTrue(self.ask({"cmd": "monitor-stop"})["ok"])
        self.assertTrue(wait_for(lambda: not self.svc.mon_running))
        self.assertNotIn("state", self.ask({"cmd": "monitor-state"}))
        self.assertNotIn(cz.MON_FETCH, cyd.log)
        self.assertIs(self.svc.live, m)   # streamed over the cable: the session went on
        self.assertEqual(self.loop_errors, [])

    # ---- firmware ----
    def test_firmware_refusals_and_update(self):
        r = self.ask({"cmd": "firmware"})
        self.assertEqual((r["can_update"], r["why"], r["fw"], r["fw_bundled"]), (False, "no CYD link", None, "0.11.0"))
        self.assertEqual(self.ask({"cmd": "firmware-update"})["err"], "no CYD link")
        self.link()
        r = self.ask({"cmd": "firmware"})
        self.assertEqual((r["fw"], r["board"], r["can_update"]), ("0.11.0", "cyd2usb", False))
        self.assertIn("already", r["why"])
        self.assertIn("already", self.ask({"cmd": "firmware-update"})["err"])
        cz.battery = lambda: (50, True, -400)
        self.assertIn("battery", self.ask({"cmd": "firmware-update", "force": True})["err"])
        cz.battery = lambda: (50, False, 400)
        self.svc.kind = "wifi"
        self.assertIn("Wi-Fi", self.ask({"cmd": "firmware-update", "force": True})["err"])
        self.svc.kind = "usb"
        self.assertFalse(self.ask({"cmd": "firmware-update", "force": "yes"})["ok"])
        sent = []

        def fake_ota(link, image, progress=None):
            progress(50)
            time.sleep(0.3)
            sent.append(len(image))
        cz.ota = fake_ota
        r = self.ask({"cmd": "firmware-update", "force": True})
        self.assertTrue(r["ok"], r)   # at once
        self.assertTrue(wait_for(lambda: self.ask({"cmd": "status"})["firmware"]["state"] == "done"))
        self.assertEqual(sent, [5000])
        self.assertEqual(self.ask({"cmd": "status"})["busy"], "none")

    # ---- bench ----
    def test_bench(self):
        self.assertEqual(self.ask({"cmd": "bench", "seconds": 1}), {"ok": False, "err": "no CYD link"})
        self.link()
        r = self.ask({"cmd": "bench", "seconds": 1})
        self.assertTrue(r["ok"], r)
        self.assertGreater(r["fps"], 0)
        self.assertGreater(r["kbits"], 0)
        self.assertGreaterEqual(r["ping_ms"], 0)
        self.assertEqual(r["link"], "usb")
        for s in (0, 11, "3", None):
            self.assertFalse(self.ask({"cmd": "bench", "seconds": s})["ok"], s)

    # ---- diagnostics (firmware 0.12.1) ----
    def test_diag(self):
        self.assertEqual(self.ask({"cmd": "diag"}), {"ok": False, "err": "no CYD link"})
        self.link("0.12.1")
        r = self.ask({"cmd": "diag"})
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["diag"]["reset"], r["diag"]["boots"], r["diag"]["max_loop_tag"]), ("brownout", 7, "mdns"))
        out = []   # --diag with the service running: through this socket
        self.assertEqual(cz.diag_cli(self.svc.cfg, out=out.append, sock=self.path), 0)
        self.assertEqual(out[-1], "OK " + DIAG_LINE)
        self.assertIn("uptime_s 41.5", out)

    def test_diag_old_firmware_and_no_service(self):
        self.link("0.12.0")
        self.assertEqual(self.ask({"cmd": "diag"}), {"ok": False, "err": "firmware older than 0.12.1"})
        out = []   # no service, no CYD on the port
        self.assertEqual(cz.diag_cli(self.svc.cfg, port=os.path.join(self.d, "nope"), out=out.append,
                                     sock=os.path.join(self.d, "none.sock")), 1)
        self.assertEqual(out, ["FAIL no CYD answered"])

    # ---- the protocol ----
    def test_bad_requests_and_order(self):
        conn = self.client()
        s, f = conn
        s.sendall(b'nope\n[1]\n{"cmd": "key", "name": "up"}\n{"cmd": 5}\n\xff\xfe\n' + b"x" * 5000 +
                  b'\n{"cmd": "status"}\n')
        replies = [json.loads(f.readline()) for _ in range(7)]
        self.assertEqual([r["ok"] for r in replies], [False] * 6 + [True])
        self.assertEqual([r["err"] for r in replies[:6]], ["bad JSON", "a request is one JSON object",
                                                           "unknown command", "unknown command", "bad JSON",
                                                           "request over 4 KB"])
        self.assertEqual(replies[6]["version"], cz.VERSION)
        big = json.dumps({"cmd": "status", "pad": "x" * 4000}).encode()   # under 4 KB: fine
        s.sendall(big + b"\n")
        self.assertTrue(json.loads(f.readline())["ok"])

    def test_two_clients_at_once(self):
        self.link()
        a, b = self.client(), self.client()
        a[0].sendall(b'{"cmd": "bench", "seconds": 2}\n')
        self.assertTrue(wait_for(lambda: self.svc.ctl.busy() == "bench"))
        # answered while the bench still runs, so not behind it (no wall-clock bound: under load a status took
        # over 1 s here)
        self.assertEqual(self.ask({"cmd": "status"}, b)["busy"], "bench")
        self.assertTrue(json.loads(a[1].readline())["ok"])

    def test_service_without_the_run_directory(self):
        ctl = cz.Control(self.svc)
        path = os.path.join(self.d, "missing", "app.sock")
        self.assertFalse(ctl.start(path))
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()

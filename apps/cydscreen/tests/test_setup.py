"""The setup setting and its migration from link / grove_power / wifi."""
import functools
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_cydscreen import FakeCYD, FakePort, TcpCYD, cz  # noqa: E402


class Setup(unittest.TestCase):
    def test_migrate_usb(self):
        self.assertEqual(cz.migrate({"link": "usb"}, False), {"setup": "usb"})

    def test_migrate_auto_on_usb(self):
        self.assertEqual(cz.migrate({"link": "auto"}, True), {"setup": "usb"})

    def test_migrate_auto_with_wifi_on_is_grove_and_keeps_network(self):
        v = {"link": "auto", "wifi": "on", "wifi_ssid": "The Wifi", "wifi_pass": "x"}
        self.assertEqual(cz.migrate(v, False), {"setup": "grove"})

    def test_no_migration_once_set(self):
        self.assertIsNone(cz.migrate({"setup": "wifi", "link": "usb"}, True))

    def _load(self, text, usb=False):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "settings.conf")
        with open(path, "w") as f:
            f.write(text)
        saved, cz.usb_present = cz.usb_present, lambda: usb
        try:
            cfg = cz.Settings(path)
            cfg.load()
        finally:
            cz.usb_present = saved
        with open(path) as f:
            return cfg, f.read()

    def test_load_writes_setup_once(self):
        cfg, text = self._load("link=grove\nwifi_ssid=net\n")
        self.assertEqual(cfg.get("setup"), "grove")
        self.assertIn("setup=grove", text)
        self.assertIn("wifi_ssid=net", text)

    def test_load_keeps_a_chosen_setup(self):
        cfg, text = self._load("setup=wifi\nlink=usb\n", usb=True)
        self.assertEqual(cfg.get("setup"), "wifi")
        self.assertEqual(text.count("setup="), 1)

    def test_an_unknown_setup_falls_back_to_the_default(self):
        cfg, _ = self._load("setup=bogus\n")
        self.assertEqual(cfg.get("setup"), "grove")

    def test_schema_setup_has_help_for_each_option(self):
        s = cz.SCHEMA["setup"]
        self.assertIn("p4_auto", s["choices"])
        self.assertIn("p4_uart", s["choices"])
        self.assertEqual(s["group"], "Connection")
        self.assertEqual(len(s["help"]), len(s["choices"]))
        for k in ("wifi_radio", "bt_radio"):   # 0.26.0: a CYD ignores them; the help says so
            self.assertEqual(len(cz.SCHEMA[k]["help"]), 2)
            self.assertIn("CYD ignores", cz.SCHEMA[k]["help"][1])
        self.assertEqual(len(cz.SCHEMA["sd_mode"]["help"]), 3)   # 0.26.4: board, cp0, off
        self.assertIn("CYD ignores", cz.SCHEMA["sd_mode"]["help"][2])
        for k in ("link", "grove_power", "wifi"):
            self.assertNotIn(k, cz.SCHEMA)
        self.assertIn("setup", cz.RELINK)


class Stop(Exception):
    pass


def wait_for(cond, secs=10.0):
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.02)
    return cond()


class GroveWifi(unittest.TestCase):
    """The service's loop against one fake CYD reachable by Grove (FakePort) and by Wi-Fi (TcpCYD)."""
    TOKEN = "ab" * 16

    def setUp(self):
        d = tempfile.mkdtemp()
        self.saved = (cz.Serial, cz.battery, cz.ota, cz.FIRMWARE_DIR, cz.video_why, cz.monitor, cz.SCAN_REQUEST,
                      cz.SCAN_PATH, cz.MONITOR_REQUEST, cz.MONITOR_PATH, cz.CAPTURES_DIR)
        # the request files and results in this test's own directory, never the user's ~/.cache
        cz.SCAN_REQUEST, cz.SCAN_PATH = os.path.join(d, "scan.request"), os.path.join(d, "scan.json")
        cz.MONITOR_REQUEST, cz.MONITOR_PATH = os.path.join(d, "monitor.request"), os.path.join(d, "monitor.json")
        cz.CAPTURES_DIR = os.path.join(d, "captures")
        cz.battery = lambda: None
        cz.video_why = lambda which: None   # ffmpeg isn't needed here (and may not be installed)
        svc = self.svc = cz.Service(types.SimpleNamespace(fb="/nonexistent/fb"))
        svc.fb = None
        svc.cfg = cz.Settings(os.path.join(d, "settings.conf"))
        svc.cfg.save(setup="grove_wifi", wifi_ssid="home", wifi_pass="pw", wifi_token=self.TOKEN, board="cyd")
        svc.cfg.load()
        svc.set_status = lambda **kw: svc.status.update(kw)
        self.cyd = FakeCYD(fw="0.12.0")
        self.server = TcpCYD(self.cyd, bytes.fromhex(self.TOKEN))
        self.events, self.stop_when, self.errors = [], lambda: False, []
        test = self

        class Grove(FakePort):
            def __init__(self, port):
                super().__init__(test.cyd)
                test.events.append("grove")

            def close(self):
                test.events.append("grove closed")
        cz.Serial = Grove

        def open_wifi(port):
            self.events.append("wifi")
            p = cz.TcpPort("127.0.0.1", bytes.fromhex(self.TOKEN), self.server.port)
            close = p.close
            p.close = lambda: (self.events.append("wifi closed"), close())
            return p
        svc.open_wifi = open_wifi
        hook = svc.hook

        def stopping_hook(m):
            if self.stop_when():
                raise Stop()
            hook(m)
        svc.hook = stopping_hook

    def tearDown(self):
        self.stop_when = lambda: True
        if getattr(self, "thread", None):
            self.thread.join(10)
        self.server.close()
        (cz.Serial, cz.battery, cz.ota, cz.FIRMWARE_DIR, cz.video_why, cz.monitor, cz.SCAN_REQUEST, cz.SCAN_PATH,
         cz.MONITOR_REQUEST, cz.MONITOR_PATH, cz.CAPTURES_DIR) = self.saved

    def start(self):
        def loop():
            try:
                while True:
                    self.svc.link_once()
                    time.sleep(0.05)
            except Stop:
                pass
            except Exception as e:   # noqa: BLE001: the test reports it
                self.errors.append(e)
        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()

    def opened(self):
        return [e for e in self.events if e in ("grove", "wifi")]

    def linked(self, kind):
        return wait_for(lambda: self.svc.live is not None and self.svc.kind == kind)

    def test_grove_wifi_links_grove_then_wifi(self):
        self.stop_when = lambda: self.svc.kind == "wifi"
        self.start()
        self.thread.join(15)
        self.assertEqual(self.errors, [])
        self.assertEqual(self.events[:3], ["grove", "grove closed", "wifi"])   # one link at a time
        self.assertEqual(self.cyd.wifi_sets, [(("home", "pw", bytes.fromhex(self.TOKEN)), False)])   # handed over once
        self.assertEqual(self.svc.cfg.get("cyd_ip"), "192.0.2.7")

    def firmware(self):
        """A bundled firmware 0.12.1 for the board "cyd"; the kinds of link ota() was called on."""
        d = cz.FIRMWARE_DIR = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "cyd"))
        with open(os.path.join(d, "VERSION"), "w") as f:
            f.write("0.12.1\n")
        with open(os.path.join(d, "cyd", "firmware.bin"), "wb") as f:
            f.write(b"\xe9" * 100)
        flashed_on = []
        cz.ota = lambda link, image, progress=None: flashed_on.append(self.svc.kind)
        return flashed_on

    def test_firmware_update_on_grove_wifi_borrows_grove(self):
        flashed_on = self.firmware()
        self.stop_when = lambda: self.opened().count("wifi") >= 2 and self.svc.kind == "wifi"
        self.start()
        self.assertTrue(self.linked("wifi"))
        self.assertTrue(self.svc.summary()["caps"]["firmware"]["ok"])
        texts = []
        watch = threading.Thread(target=lambda: wait_for(lambda: texts.append(self.svc.summary()["connected"]["text"])
                                                         and False, 3), daemon=True)
        watch.start()
        r = self.svc.ctl.cmd_firmware_update({})
        self.assertEqual(r, {"ok": True})
        self.assertTrue(wait_for(lambda: self.svc.ctl.fw["state"] == "done"))
        self.thread.join(15)
        watch.join()
        self.assertEqual(self.errors, [])
        self.assertEqual(flashed_on, ["grove"])
        self.assertEqual(self.opened(), ["grove", "wifi", "grove", "wifi"])
        self.assertIn("on Grove for the firmware update", texts)
        self.assertIsNone(self.svc.want_grove_for)

    def wired(self, setup="grove"):
        self.svc.cfg.save(setup=setup)
        self.start()
        self.assertTrue(self.linked("grove"))
        self.assertTrue(wait_for(lambda: getattr(self.cyd, "wifi_off", False)))   # grove: radio off, network kept
        self.svc.ctl.check_join = functools.partial(self.svc.ctl.check_join, timeout=0.5)

    def test_switch_to_wifi_that_never_joins_keeps_the_setup(self):
        self.wired()
        self.cyd.join_state = 1   # stays "connecting"
        r = self.svc.ctl.cmd_set({"cmd": "set", "key": "setup", "value": "wifi"})
        self.assertEqual(r, {"ok": False, "err": "didn't join home: wrong password or out of range"})
        self.assertEqual(self.svc.cfg.get("setup"), "grove")
        self.assertTrue(wait_for(lambda: self.cyd.wifi_off))   # grove again: its radio off
        self.assertEqual(self.opened(), ["grove"])

    def test_switch_to_wifi_that_joins_saves_the_setup(self):
        self.wired()
        self.svc.cfg.save(cyd_ip="")
        r = self.svc.ctl.cmd_set({"cmd": "set", "key": "setup", "value": "wifi"})
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.svc.cfg.get("setup"), self.svc.cfg.get("cyd_ip")), ("wifi", "192.0.2.7"))
        self.assertEqual(self.cyd.wifi_sets[-1][1], False)   # handed over with the radio on

    def test_switch_to_wifi_without_a_cable_is_refused(self):
        self.svc.cfg.save(setup="grove")
        for target in ("wifi", "grove_wifi"):
            r = self.svc.ctl.cmd_set({"cmd": "set", "key": "setup", "value": target})
            self.assertEqual(r, {"ok": False, "err": "plug the CYD in by Grove or USB to give it the network first"})
        self.assertEqual(self.svc.cfg.get("setup"), "grove")

    def test_grove_wifi_an_open_page_keeps_the_cyd_awake(self):
        """jbweb's page asks every few seconds, but its requests can be more than 10 s apart: within IN_USE_S the CYD
        stays awake on grove_wifi; once the page has been quiet longer, it sleeps."""
        svc, cfg = self.svc, self.svc.cfg
        self.start()
        self.assertTrue(wait_for(lambda: svc.live is not None))
        stop = threading.Event()

        def page(ago):
            while not stop.is_set():
                svc.ctl.used_at = time.monotonic() - ago
                time.sleep(0.05)
        t = threading.Thread(target=page, args=(15.0,), daemon=True)   # last asked 15 s ago, again and again
        t.start()
        cfg.values.update(mode="off", sleep_after="1")
        self.assertFalse(wait_for(lambda: svc.status.get("state") == "asleep", 3.0))
        stop.set()
        t.join()
        svc.ctl.used_at = time.monotonic() - cz.IN_USE_S - 1   # the page closed
        self.assertTrue(wait_for(lambda: svc.status.get("state") == "asleep"))
        self.assertGreater(cz.IN_USE_S, 30)
        self.stop_when = lambda: True
        cfg.values.update(mode="mirror", sleep_after="0")
        svc.ctl.used_at = time.monotonic()   # wake it so the loop thread can stop
        self.thread.join(15)
        self.assertEqual(self.errors, [])

    def test_grove_wifi_sleep_wakes_over_grove(self):
        svc, cfg = self.svc, self.svc.cfg
        self.stop_when = lambda: self.opened().count("wifi") >= 2 and svc.kind == "wifi"
        self.start()
        self.assertTrue(self.linked("wifi"))
        cfg.values.update(mode="off", sleep_after="1")   # dark: asleep after 1 s, from the Wi-Fi link
        self.assertTrue(wait_for(lambda: svc.status.get("state") == "asleep"))
        self.assertEqual(svc.summary()["connected"]["text"], "asleep (on Wi-Fi)")
        cfg.values.update(mode="mirror", sleep_after="0")
        svc.ctl.used_at = time.monotonic()   # jbweb's CYD page opened: wake it
        self.thread.join(15)
        self.assertEqual(self.errors, [])
        self.assertTrue(hasattr(self.cyd, "slept"))
        self.assertEqual(self.opened(), ["grove", "wifi", "grove", "wifi"])   # woken by a Grove session

    def test_join_check_marks_the_cyd_busy(self):
        self.wired()
        self.cyd.join_state = 1
        self.svc.ctl.check_join = functools.partial(self.svc.ctl.check_join.func, timeout=1.5)
        out = []
        t = threading.Thread(target=lambda: out.append(self.svc.ctl.cmd_set(
            {"cmd": "set", "key": "setup", "value": "wifi"})), daemon=True)
        t.start()
        self.assertTrue(wait_for(lambda: self.svc.ctl.busy() == "join"))
        caps = self.svc.summary()["caps"]
        for n in ("scan", "monitor", "bench", "video"):   # firmware: its own reasons come first
            self.assertEqual(caps[n], {"ok": False, "why": "busy: join"}, n)
        self.assertEqual(self.svc.ctl.cmd_scan({}), {"ok": False, "err": "busy: join"})
        for k in ("setup", "wifi_ssid", "wifi_pass"):   # not changed under the check
            self.assertEqual(self.svc.ctl.cmd_set({"cmd": "set", "key": k, "value": "usb" if k == "setup" else "x"}),
                             {"ok": False, "err": "busy: join"}, k)
        t.join(10)
        self.assertFalse(out[0]["ok"])
        self.assertEqual(self.svc.ctl.busy(), "none")

    # ---- without the service's thread: wifi_tick with an injected clock, the CYD over a FakePort ----
    def on_grove(self, join_state):
        self.cyd.join_state = join_state
        link = cz.Link(FakePort(self.cyd))
        info, _ = cz.handshake(link, first_wait=2.0)
        svc = self.svc
        svc.info, svc.kind, svc.wifi_at, svc.wifi_net = info, "grove", 0.0, None
        svc.live = types.SimpleNamespace(link=link, settle=lambda: None)   # as a Mirror with nothing in flight
        return svc.live

    def text(self):
        return self.svc.summary()["connected"]["text"]

    def test_grove_wifi_that_never_joins_stays_on_grove_and_says_why(self):
        svc, m = self.svc, self.on_grove(1)   # stays "connecting"
        svc.wifi_tick(m, 0.0)                  # handed over, the join window opens
        self.assertEqual(len(self.cyd.wifi_sets), 1)
        svc.wifi_tick(m, 1.0)
        self.assertEqual((svc.join_failed, self.text()), (None, "moving to Wi-Fi\u2026"))
        svc.wifi_tick(m, cz.JOIN_S)
        self.assertEqual(self.text(), "on Grove: didn't join home: wrong password or out of range")
        asked = self.cyd.log.count(cz.WIFI_GET)
        for now in (30.0, 60.0):                # asked again only 60 s after the last ask (at 1 s)
            svc.wifi_tick(m, now)
        self.assertEqual(self.cyd.log.count(cz.WIFI_GET), asked)
        self.assertFalse(svc.wifi_ready)
        self.assertEqual(svc.candidates(), [(cz.GROVE_PORT, "grove")])   # the picture stays on Grove
        self.cyd.join_state = 2                 # it joined meanwhile
        svc.wifi_tick(m, 61.0)
        self.assertEqual(self.cyd.log.count(cz.WIFI_GET), asked + 1)
        self.assertTrue(svc.wifi_ready)
        self.assertEqual(svc.candidates(), [("wifi:192.0.2.7", "wifi")])
        self.assertEqual(len(self.cyd.wifi_sets), 1)   # never handed over twice

    def test_grove_wifi_handover_restarts_into_the_wifi_profile_then_links_wifi(self):
        self.cyd.fw = "0.13.0"   # boots in the cable profile: the radio-on handover makes it restart
        self.stop_when = lambda: self.svc.kind == "wifi"
        self.start()
        self.thread.join(20)
        self.assertEqual(self.errors, [])
        self.assertEqual(getattr(self.cyd, "restarts", 0), 1)
        self.assertTrue(self.cyd.wifi_profile)
        self.assertEqual(self.opened(), ["grove", "grove", "wifi"])   # linked again over Grove after the restart
        self.assertEqual(len(self.cyd.wifi_sets), 1)   # handed over once: the second Grove session only waits

    def test_profile_change_ends_the_session_the_same_profile_does_not(self):
        svc = self.svc
        self.cyd.fw = "0.13.0"
        m = self.on_grove(1)
        svc.restart_at = None
        with self.assertLogs(cz.log, "INFO") as logs, self.assertRaises(cz.Relink):
            svc.wifi_tick(m, 0.0)   # radio on: into the Wi-Fi profile
        self.assertIn("restarts into its Wi-Fi memory layout", "\n".join(logs.output))
        m = self.on_grove(2)   # linked again: now in the Wi-Fi profile
        svc.restart_at = None
        self.assertTrue(svc.info["wifi_profile"])
        svc.wifi_tick(m, 1.0)   # nothing to change: no WIFI_SET, no restart
        self.assertEqual((len(self.cyd.wifi_sets), self.cyd.restarts, svc.restart_at), (1, 1, None))
        svc.cfg.values["setup"], svc.wifi_net = "grove", None   # a cable setup: radio off, back to the cable profile
        with self.assertRaises(cz.Relink):
            svc.wifi_tick(m, 2.0)
        self.assertEqual((self.cyd.wifi_sets[-1][1], self.cyd.wifi_profile, self.cyd.restarts), (True, False, 2))

    def test_switch_to_wifi_waits_for_the_restart(self):
        self.cyd.fw = "0.13.0"
        self.wired()
        self.assertFalse(getattr(self.cyd, "wifi_profile", False))   # grove: KEEP_OFF, the cable profile
        self.svc.cfg.save(cyd_ip="")
        r = self.svc.ctl.cmd_set({"cmd": "set", "key": "setup", "value": "wifi"})
        self.assertTrue(r["ok"], r)   # timeout 0.5 s here: the restart's own allowance carried it
        self.assertEqual(self.cyd.restarts, 1)
        self.assertEqual(self.svc.cfg.get("setup"), "wifi")
        self.assertEqual(self.opened()[:2], ["grove", "grove"])

    def test_a_new_grove_session_gets_a_new_join_window(self):
        svc, m = self.svc, self.on_grove(1)
        svc.hand_since = -100.0   # the last session's handover, long ago
        with self.assertLogs(cz.log, "INFO") as logs:   # handed over, not "didn't join ... within 20 s" at once
            svc.wifi_tick(m, 0.0)
        self.assertEqual([r for r in logs.output if "didn't join" in r], [])
        self.assertIsNone(svc.join_failed)
        svc.wifi_tick(m, cz.JOIN_S - 1)
        self.assertIsNone(svc.join_failed)
        svc.wifi_tick(m, cz.JOIN_S)   # 20 s from this session's handover
        self.assertEqual(svc.join_failed, "home")

    def check_unreachable(self, ip):
        svc = self.svc
        self.assertFalse(svc.wifi_ready)
        _, got = svc.wifi_unreachable
        self.assertEqual(got, ip)
        at = 1000.0   # a whole number: (at + 61) - (at + 1) is exactly 60 (a monotonic reading can round below)
        svc.wifi_unreachable = (at, got)
        m = self.on_grove(2)   # the CYD says it is joined, with an address
        svc.wifi_tick(m, at + 1)
        self.assertFalse(svc.wifi_ready)
        self.assertEqual(self.text(), "on Grove: the CYD's Wi-Fi didn't answer at %s" % ip)
        asked = self.cyd.log.count(cz.WIFI_GET)
        svc.wifi_tick(m, at + 30)   # past JOIN_S: still this reason, not "didn't join"
        self.assertEqual((self.cyd.log.count(cz.WIFI_GET), svc.wifi_ready), (asked, False))
        self.assertEqual(self.text(), "on Grove: the CYD's Wi-Fi didn't answer at %s" % ip)
        svc.wifi_tick(m, at + 61)   # 60 s on: Wi-Fi tried again
        self.assertTrue(svc.wifi_ready)
        self.assertIsNone(svc.wifi_unreachable)

    def test_wifi_that_does_not_open_keeps_grove_for_60_s(self):
        def refused(port):
            raise ConnectionRefusedError("refused")
        self.svc.open_wifi, self.svc.wifi_ready = refused, True
        self.svc.session("wifi:192.0.2.7", "wifi")
        self.check_unreachable("192.0.2.7")

    def test_wifi_that_does_not_handshake_keeps_grove_for_60_s(self):
        self.svc.open_wifi = lambda port: cz.TcpPort("127.0.0.1", b"\xff" * 16, self.server.port)   # wrong token
        self.svc.wifi_ready = True
        self.svc.session("wifi:192.0.2.7", "wifi")
        self.assertEqual(self.server.refused, 1)
        self.check_unreachable("192.0.2.7")

    def test_a_borrowed_op_that_lands_on_wifi_is_refused(self):
        flashed_on = self.firmware()
        svc, m = self.svc, self.on_grove(2)
        svc.kind = "wifi"   # the Grove session went back to Wi-Fi as the op borrowed it
        svc.ctl.borrow = lambda op: None
        self.assertEqual(svc.ctl.cmd_firmware_update({}), {"ok": True})   # queued
        svc.ctl.tick(m)
        self.assertEqual(flashed_on, [])
        self.assertEqual((svc.ctl.fw["state"], svc.ctl.fw["msg"]), ("error", "the Grove link went: try again"))
        self.assertEqual((svc.ctl.busy(), svc.want_grove_for), ("none", None))

    def test_a_setup_change_hands_over_again(self):
        svc = self.svc
        svc.session = lambda port, kind: None
        svc.link_once()
        svc.wifi_ready = True
        svc.link_once()
        self.assertTrue(svc.wifi_ready)   # same setup: kept
        svc.cfg.save(setup="wifi")
        svc.link_once()
        self.assertFalse(svc.wifi_ready)

    # ---- the CYD Screen app's request files on grove_wifi: over Grove, as the socket's ops ----
    def back_on_wifi(self):
        self.stop_when = lambda: self.opened().count("wifi") >= 2 and self.svc.kind == "wifi"
        self.start()
        self.assertTrue(self.linked("wifi"))

    def finish(self):
        self.thread.join(15)
        self.assertEqual(self.errors, [])
        self.assertEqual(self.opened(), ["grove", "wifi", "grove", "wifi"])
        self.assertIsNone(self.svc.want_grove_for)

    def test_monitor_request_file_borrows_grove(self):
        on = []
        cz.monitor = lambda link, *a, **kw: (on.append(self.svc.kind), ([], {}))[1]
        self.back_on_wifi()
        with open(cz.MONITOR_REQUEST, "w") as f:   # as the CYD Screen app asks
            f.write('{"hop": true, "seconds": 10}\n')
        self.finish()
        self.assertEqual(on, ["grove"])
        self.assertFalse(self.svc.mon_running)
        with open(cz.MONITOR_PATH) as f:
            self.assertNotIn("error", json.load(f))

    def test_scan_request_file_borrows_grove(self):
        self.cyd.networks = [("aa:bb:cc:dd:ee:ff", -50, 6, 3, "Lab")]
        on, got = [], self.svc.on_scan
        self.svc.on_scan = lambda what, nets: (on.append(self.svc.kind), got(what, nets))
        self.back_on_wifi()
        with open(cz.SCAN_REQUEST, "w"):
            pass
        self.finish()
        self.assertEqual(on, ["grove"])
        with open(cz.SCAN_PATH) as f:
            self.assertEqual([n["ssid"] for n in json.load(f)["networks"]], ["Lab"])

    def test_request_files_give_grove_back_when_it_does_not_link(self):
        svc, m = self.svc, self.on_grove(2)
        svc.kind = "wifi"
        with open(cz.MONITOR_REQUEST, "w") as f:
            f.write('{"hop": true, "seconds": 10}\n')
        with open(cz.SCAN_REQUEST, "w"):
            pass
        svc.monitor_tick(m, 100.0)
        self.assertEqual((svc.want_grove_for, svc.mon_running, svc.ctl.busy()), ("monitor", True, "monitor"))
        self.assertFalse(os.path.exists(cz.MONITOR_REQUEST))   # taken: kept by the service for the Grove session
        svc.monitor_tick(m, 100.0 + cz.GROVE_WAIT_S + 1)         # Grove never came
        self.assertEqual((svc.want_grove_for, svc.mon_running), (None, False))
        with open(cz.MONITOR_PATH) as f:
            self.assertEqual(json.load(f)["error"], "the CYD did not link over Grove for the monitor")
        svc.scan_tick(m, 200.0)
        self.assertEqual(svc.want_grove_for, "scan")
        svc.scan_tick(m, 200.0 + cz.GROVE_WAIT_S + 1)
        self.assertIsNone(svc.want_grove_for)
        with open(cz.SCAN_PATH) as f:
            self.assertEqual(json.load(f)["error"], "the CYD did not link over Grove for the scan")
        self.assertNotIn(cz.MONITOR, self.cyd.log)
        self.assertNotIn(cz.SCAN, self.cyd.log)

    # ---- a new network ----
    def test_a_new_network_on_grove_wifi_goes_back_to_grove_to_hand_it_over(self):
        self.back_on_wifi()
        self.assertEqual(self.svc.ctl.cmd_set({"cmd": "set", "key": "wifi_ssid", "value": "lab"})["ok"], True)
        self.finish()
        self.assertEqual(self.cyd.wifi_sets[-1][0][0], "lab")
        self.assertEqual(self.svc.status["wifi_ssid"], "lab")   # what the CYD says it joined

    def test_connected_names_the_network_the_cyd_is_on(self):
        svc, m = self.svc, self.on_grove(2)
        self.cyd.wifi = ("home", "pw", bytes.fromhex(self.TOKEN))
        svc.kind = "wifi"
        svc.cfg.save(wifi_ssid="lab")   # not handed over yet
        svc.wifi_tick(m, 10.0)   # its 10 s ask
        self.assertEqual(self.text(), 'Wi-Fi "home", -58 dBm, 192.0.2.7')

    def test_own_power_wifi_refuses_a_new_network(self):
        cfg = self.svc.cfg
        cfg.save(setup="wifi")
        for k in ("wifi_ssid", "wifi_pass"):
            self.assertEqual(self.svc.ctl.cmd_set({"cmd": "set", "key": k, "value": "new"}),
                             {"ok": False, "err": "plug the CYD in by Grove or USB to give it the new network"}, k)
        self.assertEqual(self.svc.ctl.cmd_set({"cmd": "set", "key": "wifi_ssid", "value": "home"})["ok"], True)   # same
        self.assertEqual((cfg.get("wifi_ssid"), cfg.get("wifi_pass")), ("home", "pw"))
        cfg.save(setup="grove")   # with a cable first, it can
        self.assertEqual(self.svc.ctl.cmd_set({"cmd": "set", "key": "wifi_ssid", "value": "new"})["ok"], True)

    def test_asleep_over_wifi_the_lost_link_is_no_error(self):
        class Gone:
            def set_baud(self, b):
                pass

            def read(self, timeout):
                raise cz.LinkError("the CYD closed the Wi-Fi link")

        def request(*a, **kw):
            raise cz.LinkError("no reply")
        self.svc.ctl.used_at = time.monotonic()   # wakes it on the first pass
        self.svc.sleep(Gone(), types.SimpleNamespace(request=request, parser=cz.Parser()), "wifi")
        self.assertEqual(self.svc.status["state"], "asleep")


if __name__ == "__main__":
    unittest.main()

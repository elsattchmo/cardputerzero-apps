"""jbweb-btd (jbweb/btd.py) on a fake BlueZ and a fake clock: the pairing window, numeric comparison, who may connect,
the Bluetooth network's bridge and DHCP, the serial console's pump, the BLE explorer's ops, and the socket protocol
(JSON lines, SO_PEERCRED). No radio, no D-Bus."""
import json
import os
import select
import socket
import subprocess
import tempfile
import tty
import unittest
from unittest import mock

from jbweb import btd
from jbweb.btd import Btd, Server

AD = "/org/bluez/hci0"
PHONE = AD + "/dev_AA_BB_CC_DD_EE_01"
SENSOR = AD + "/dev_C0_FF_EE_00_00_01"


class Handle:
    def __init__(self, loop, item):
        self.loop, self.item = loop, item

    def cancel(self):
        if isinstance(self.item, list):
            if self.item in self.loop.timers:
                self.loop.timers.remove(self.item)
        else:
            self.loop.watches.pop(self.item, None)


class FakeLoop:
    """later() on a clock the test moves; watch() on real fds, run by pump() (select)."""

    def __init__(self):
        self.t, self.timers, self.watches = 1000.0, [], {}

    def now(self):
        return self.t

    def later(self, secs, fn):
        item = [self.t + secs, fn]
        self.timers.append(item)
        return Handle(self, item)

    def advance(self, secs):
        end = self.t + secs
        while True:
            due = sorted((x for x in self.timers if x[0] <= end), key=lambda x: x[0])
            if not due:
                break
            self.timers.remove(due[0])
            self.t = max(self.t, due[0][0])
            due[0][1]()
        self.t = end

    def watch(self, fd, fn):
        key = object()
        self.watches[key] = (fd, fn)
        return Handle(self, key)

    def child(self, pid, fn):
        return self.watch(-1, fn)   # never ready: a child that never exits here

    def pump(self, timeout=0.5):
        fds = {fd: fn for fd, fn in self.watches.values() if fd >= 0}
        r, _, _ = select.select(list(fds), [], [], timeout)
        for fd in r:
            fds[fd]()
        return bool(r)


class FakeBus:
    """org.bluez as a dict of objects; calls answer from self.answers (method -> value or Exception), else None."""

    def __init__(self, adapter=True):
        self.objs = {AD: {btd.ADAPTER: {"Address": "D8:3A:DD:00:00:01", "Alias": "cp0", "Powered": True}}} if adapter else {}
        self.sets, self.calls, self.writes, self.answers, self.agent_on, self.profile_on = [], [], [], {}, False, None

    def objects(self):
        return self.objs

    def set(self, path, iface, name, value):
        self.sets.append((path, name, value))
        self.objs.setdefault(path, {}).setdefault(iface, {})[name] = value

    def agent(self):
        self.agent_on = True

    def profile(self, on):
        self.profile_on = on
        return True

    def call(self, path, iface, method, args, ok, err):
        self.calls.append((path, method, args))
        a = self.answers.get(method)
        if isinstance(a, Exception):
            return err and err(str(a))
        if callable(a):
            a = a(path)
        if ok:
            ok(a)

    def write(self, path, iface, data, response, ok, err):
        self.writes.append((path, data, response))
        ok(None)


def done(r):
    return subprocess.CompletedProcess([], 0, "", "")


class BtdBase(unittest.TestCase):
    def setUp(self):
        mock.patch.object(btd, "print", create=True).start()   # its journal lines
        self.addCleanup(mock.patch.stopall)
        self.d = tempfile.TemporaryDirectory()
        self.bus, self.loop, self.runs, self.popens = FakeBus(), FakeLoop(), [], []
        self.settings = os.path.join(self.d.name, "settings.json")
        with open(self.settings, "w") as f:
            json.dump({"pan": False, "spp": False}, f)
        self.b = self.make()
        self.evs = []
        self.b.watchers.add(self.evs.append)

    def make(self):
        def run(argv):
            self.runs.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        def popen(argv, **kw):
            self.popens.append(argv)
            return type("P", (), {"terminate": lambda s: None, "wait": lambda s, t=None: 0, "kill": lambda s: None})()
        return Btd(self.bus, self.loop, settings_path=self.settings, run=run, sys_net=os.path.join(self.d.name, "net"), popen=popen,
                    rfkill=os.path.join(self.d.name, "rfkill"))

    def tearDown(self):
        self.d.cleanup()

    def ask(self, req):
        out = []
        self.b.handle(req, out.append)
        return out[-1] if out else None

    def logs(self):
        return [e["text"] for e in self.evs if e.get("ev") == "log"]


class BlockedTest(BtdBase):
    def block(self, soft):
        for n, (t, v) in {"rfkill0": ("wlan", "1"), "rfkill1": ("bluetooth", soft)}.items():
            os.makedirs(os.path.join(self.d.name, "rfkill", n), exist_ok=True)
            for f, x in (("type", t), ("soft", v)):
                with open(os.path.join(self.d.name, "rfkill", n, f), "w") as fh:
                    fh.write(x + "\n")

    def test_blocked_refuses_and_never_powers(self):
        self.b.start()
        self.block("1")
        n = len(self.bus.sets)
        self.assertTrue(self.b.state()["blocked"])
        for req in ({"op": "discoverable"}, {"op": "ble_scan", "secs": 2}, {"op": "ble_connect", "mac": "AA:BB:CC:DD:EE:01"},
                    {"op": "set", "pan": True}):
            self.assertEqual(self.ask(req), {"ok": False, "err": "Bluetooth is off"}, req)
        self.assertEqual(len(self.bus.sets), n)   # Powered never set
        self.assertEqual(self.ask({"op": "set", "pan": False})["ok"], True)

    def test_unblocked_and_no_rfkill_behave_as_before(self):
        self.b.start()
        self.assertFalse(self.b.state()["blocked"])   # no rfkill dir
        self.block("0")
        self.assertFalse(self.b.state()["blocked"])
        self.assertEqual(self.ask({"op": "discoverable"}), {"ok": True, "left": 120})


class PairingTest(BtdBase):
    def test_start_waits_for_the_adapter_then_closes_pairing(self):
        bus = self.bus
        self.bus.objs = {}
        self.b.start()
        self.assertIsNone(self.b.adapter)
        self.assertFalse(bus.agent_on)
        bus.objs = FakeBus().objs
        self.loop.advance(5)
        self.assertEqual(self.b.adapter, AD)
        self.assertTrue(bus.agent_on)
        self.assertEqual(bus.sets[:2], [(AD, "Discoverable", False), (AD, "Pairable", False)])
        self.assertIn("Bluetooth ready (D8:3A:DD:00:00:01)", self.logs())

    def test_window_opens_for_120_s_then_closes(self):
        self.b.start()
        self.assertEqual(self.ask({"op": "discoverable"}), {"ok": True, "left": 120})
        self.assertEqual([s[1:] for s in self.bus.sets[-4:]], [("Powered", True), ("Pairable", True),
                                                               ("DiscoverableTimeout", 120), ("Discoverable", True)])
        self.loop.advance(119)
        self.assertEqual(self.b.state()["discoverable"], 1)
        self.loop.advance(1)
        self.assertEqual(self.b.state()["discoverable"], 0)
        self.assertEqual([s[1:] for s in self.bus.sets[-2:]], [("Discoverable", False), ("Pairable", False)])
        self.assertEqual(self.logs()[-2:], ["Discoverable and pairable for 120 s", "No longer discoverable"])

    def test_pressing_again_restarts_the_window(self):
        self.b.start()
        self.ask({"op": "discoverable"})
        self.loop.advance(100)
        self.ask({"op": "discoverable"})
        self.loop.advance(100)
        self.assertEqual(self.b.state()["discoverable"], 20)
        self.assertEqual(len([t for t in self.loop.timers if t[1] == self.b.close_window]), 1)

    def test_numeric_comparison_needs_the_window_and_a_yes(self):
        self.b.start()
        self.bus.objs[PHONE] = {btd.DEV: {"Alias": "Pixel 7"}}
        res = []
        self.b.agent_confirm(PHONE, 123456, lambda: res.append("ok"), lambda: res.append("no"))
        self.assertEqual(res, ["no"])   # not discoverable
        self.ask({"op": "discoverable"})
        self.b.agent_confirm(PHONE, 1234, lambda: res.append("ok"), lambda: res.append("no"))
        self.assertEqual(self.b.state()["pairing"], {"mac": "AA:BB:CC:DD:EE:01", "name": "Pixel 7", "code": "001234"})
        self.b.agent_confirm(SENSOR, 5, lambda: res.append("ok2"), lambda: res.append("no2"))
        self.assertEqual(res, ["no", "no2"])   # one pairing at a time
        self.assertEqual(self.ask({"op": "confirm", "accept": "yes"})["ok"], False)
        self.assertEqual(self.ask({"op": "confirm", "accept": True}), {"ok": True})
        self.assertEqual(res, ["no", "no2", "ok"])
        self.assertIsNone(self.b.state()["pairing"])
        self.assertEqual(self.ask({"op": "confirm", "accept": True}), {"ok": False, "err": "no pairing is waiting"})
        # paired: trusted now, so it may use the network and the console
        self.b.props_changed(PHONE, btd.DEV, {"Paired": True})
        self.assertIn((PHONE, "Trusted", True), self.bus.sets)
        self.assertIn("Paired and trusted: Pixel 7 (AA:BB:CC:DD:EE:01)", self.logs())
        self.assertIn("Pairing request from Pixel 7 (AA:BB:CC:DD:EE:01): code 001234", self.logs())

    def test_a_pairing_nobody_answers_is_rejected_after_60_s(self):
        self.b.start()
        self.ask({"op": "discoverable"})
        res = []
        self.b.agent_confirm(PHONE, 999999, lambda: res.append("ok"), lambda: res.append("no"))
        self.loop.advance(60)
        self.assertEqual(res, ["no"])
        self.assertTrue(self.logs()[-1].endswith("rejected: no answer"))
        self.b.props_changed(PHONE, btd.DEV, {"Paired": True})   # a pairing that was not confirmed is never trusted
        self.assertNotIn((PHONE, "Trusted", True), self.bus.sets)

    def test_the_device_cancels(self):
        self.b.start()
        self.ask({"op": "discoverable"})
        self.b.agent_confirm(PHONE, 1, lambda: None, lambda: None)
        self.b.agent_cancel()
        self.assertIsNone(self.b.state()["pairing"])
        self.loop.advance(60)   # the timer went with it
        self.assertTrue(self.logs()[-1].endswith("cancelled by the device"))

    def test_only_paired_and_trusted_devices_get_services(self):
        self.b.start()
        res = []
        self.bus.objs[PHONE] = {btd.DEV: {"Paired": True, "Trusted": False}}
        self.b.agent_authorize(PHONE, btd.UUID_SPP, lambda: res.append("ok"), lambda: res.append("no"))
        self.bus.objs[PHONE][btd.DEV]["Trusted"] = True
        self.b.agent_authorize(PHONE, btd.UUID_SPP, lambda: res.append("ok"), lambda: res.append("no"))
        self.b.agent_authorize(PHONE, None, lambda: res.append("ok"), lambda: res.append("no"))   # just-works pairing
        self.assertEqual(res, ["no", "ok", "no"])
        self.assertIn("only numeric-comparison pairing is accepted", self.logs()[-1])

    def test_settings_persist_and_bad_ones_are_refused(self):
        self.b.start()
        self.assertEqual(self.ask({"op": "set", "spp": True}), {"ok": True, "settings": {"pan": False, "spp": True}})
        self.assertIs(self.bus.profile_on, True)
        with open(self.settings) as f:
            self.assertEqual(json.load(f), {"pan": False, "spp": True})
        self.assertTrue(self.make().settings["spp"])
        for bad in ({"op": "set"}, {"op": "set", "spp": 1}, {"op": "nope"}, {"op": "set", "pan": "on"}, [1], None):
            self.assertFalse(self.ask(bad)["ok"], bad)
        self.assertEqual(self.ask({"op": "set", "spp": False})["settings"]["spp"], False)
        self.assertIs(self.bus.profile_on, False)

    def test_not_ready(self):
        self.assertEqual(self.ask({"op": "discoverable"}), {"ok": False, "err": "Bluetooth is not ready"})
        st = self.ask({"op": "status"})
        self.assertEqual((st["ok"], st["ready"], st["discoverable"]), (True, False, 0))


class PanTest(BtdBase):
    def test_bridge_dhcp_and_nap(self):
        self.b.settings["pan"] = True
        self.b.start()
        self.assertEqual(self.runs, [["ip", "link", "add", "pan0", "type", "bridge"], ["ip", "addr", "replace", "10.78.0.1/24", "dev", "pan0"],
                                     ["ip", "link", "set", "pan0", "up"]])
        dn = self.popens[0]
        for a in ("--interface=pan0", "--bind-interfaces", "--port=0", "--dhcp-range=10.78.0.10,10.78.0.60,255.255.255.0,12h",
                  "--dhcp-option=3", "--dhcp-option=6", "--conf-file=/dev/null"):
            self.assertIn(a, dn)   # no DNS, no router: the client keeps its own internet
        self.assertIn((AD, "Register", ["nap", "pan0"]), self.bus.calls)
        self.assertEqual(self.b.state()["pan"]["on"], True)
        # a client on the bridge, named by the trusted connected device
        os.makedirs(os.path.join(self.d.name, "net/pan0/brif/bnep0"))
        self.bus.objs[PHONE] = {btd.DEV: {"Alias": "Laptop", "Connected": True, "Trusted": True, "UUIDs": []}}
        self.bus.objs[SENSOR] = {btd.DEV: {"Alias": "Tag", "Connected": True, "Trusted": False}}
        self.assertEqual(self.b.state()["pan"]["clients"], [{"mac": "AA:BB:CC:DD:EE:01", "name": "Laptop"}])
        self.ask({"op": "set", "pan": False})
        self.assertIn((AD, "Unregister", ["nap"]), self.bus.calls)
        self.assertEqual(self.runs[-1], ["ip", "link", "del", "pan0"])
        self.assertFalse(self.b.state()["pan"]["on"])

    def test_bridge_failure_is_logged_and_nothing_registered(self):
        self.b.run = lambda argv: subprocess.CompletedProcess(argv, 2, "", "RTNETLINK answers: Operation not permitted\n")
        self.b.settings["pan"] = True
        self.b.start()
        self.assertFalse(self.b.pan_up)
        self.assertFalse([c for c in self.bus.calls if c[1] == "Register"])
        self.assertIn("Operation not permitted", self.logs()[0])


class ConsoleTest(BtdBase):
    def test_trusted_device_gets_a_login_pty_and_bytes_flow_both_ways(self):
        spawned = []
        self.b.spawn = lambda tty: spawned.append(tty) or type("P", (), {"pid": 999999999})()
        self.b.settings["spp"] = True
        self.b.start()
        a, cp = socket.socketpair()
        self.bus.objs[PHONE] = {btd.DEV: {"Alias": "Laptop", "Paired": True, "Trusted": True}}
        self.b.console_new(PHONE, os.dup(cp.fileno()))
        cp.close()
        con = self.b.consoles["AA:BB:CC:DD:EE:01"]
        self.assertTrue(spawned[0].startswith("pts/"))
        tty.setraw(con.slave)   # as agetty would: no echo, no line editing
        a.sendall(b"pi\r")
        self.assertTrue(self.loop.pump(2))
        self.assertEqual(os.read(con.slave, 100), b"pi\r")   # what agetty reads
        os.write(con.slave, b"Password: ")
        self.loop.pump()
        self.assertEqual(a.recv(100), b"Password: ")
        self.assertEqual(self.b.state()["spp"]["clients"], [{"mac": "AA:BB:CC:DD:EE:01", "name": "Laptop"}])
        a.close()   # the laptop hangs up
        self.loop.pump()
        self.assertEqual(self.b.consoles, {})
        self.assertTrue(self.logs()[-1].endswith("closed: the connection closed"))

    def test_refused_when_off_untrusted_or_already_open(self):
        self.b.start()
        a, cp = socket.socketpair()
        self.bus.objs[PHONE] = {btd.DEV: {"Paired": True, "Trusted": True}}
        fd = os.dup(cp.fileno())
        self.b.console_new(PHONE, fd)   # the console is off
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertIn("the console is off", self.logs()[-1])
        self.b.profile_up = True
        self.bus.objs[PHONE][btd.DEV]["Trusted"] = False
        self.b.console_new(PHONE, os.dup(cp.fileno()))
        self.assertIn("not paired and trusted", self.logs()[-1])
        self.assertEqual(self.b.consoles, {})
        a.close()
        cp.close()


class BleTest(BtdBase):
    def setUp(self):
        super().setUp()
        self.b.start()
        self.bus.objs[SENSOR] = {btd.DEV: {"Name": "Thermo", "RSSI": -48, "UUIDs": ["0000181A-0000-1000-8000-00805F9B34FB"],
                                          "ManufacturerData": {89: b"\x01\x02"}, "AddressType": "random"}}
        self.bus.objs[PHONE] = {btd.DEV: {"Name": "Far", "RSSI": -90}}
        self.bus.objs[AD + "/dev_00_00_00_00_00_09"] = {btd.DEV: {"Name": "Remembered"}}   # no RSSI: not heard now
        g = SENSOR + "/service000a"
        self.bus.objs[g] = {btd.SVC: {"UUID": "0000181a-0000-1000-8000-00805f9b34fb", "Primary": True}}
        self.bus.objs[g + "/char000b"] = {btd.CHR: {"UUID": "00002a6e-0000-1000-8000-00805f9b34fb", "Flags": ["read", "notify"]}}
        self.bus.objs[g + "/char000b/desc000d"] = {btd.DSC: {"UUID": "00002902-0000-1000-8000-00805f9b34fb"}}
        self.bus.objs[g + "/char000e"] = {btd.CHR: {"UUID": "00002a6f-0000-1000-8000-00805f9b34fb", "Flags": ["write"]}}

    def connect(self):
        self.bus.answers["Connect"] = lambda p: self.bus.objs[SENSOR][btd.DEV].update(ServicesResolved=True)
        return self.ask({"op": "ble_connect", "mac": "c0:ff:ee:00:00:01"})

    def test_scan_lists_what_was_heard_strongest_first(self):
        self.assertIsNone(self.ask({"op": "ble_scan", "secs": 3}))   # answers when the scan ends
        self.assertEqual(self.ask({"op": "ble_scan", "secs": 3}), {"ok": False, "err": "a BLE scan or connect is running"})
        self.loop.advance(3)
        r = []
        self.b.handle({"op": "ble_scan", "secs": 1}, r.append)
        self.loop.advance(1)
        devs = r[0]["devices"]
        self.assertEqual([d["mac"] for d in devs], ["C0:FF:EE:00:00:01", "AA:BB:CC:DD:EE:01"])
        self.assertEqual((devs[0]["name"], devs[0]["rssi"], devs[0]["uuids"], devs[0]["mfr"], devs[0]["type"]),
                         ("Thermo", -48, ["0000181a-0000-1000-8000-00805f9b34fb"], {"0059": "0102"}, "random"))
        self.assertIn((AD, "SetDiscoveryFilter", [{"Transport": "le"}]), self.bus.calls)
        self.assertEqual(self.bus.calls[-1][1], "StopDiscovery")
        for secs in (0, 31, "8", 2.5):
            self.assertFalse(self.ask({"op": "ble_scan", "secs": secs})["ok"], secs)

    def test_connect_tree_read_write_notify_disconnect(self):
        r = self.connect()
        self.assertTrue(r["ok"])
        self.assertEqual(r["tree"], [{"id": "service000a", "uuid": "0000181a-0000-1000-8000-00805f9b34fb", "primary": True, "chars": [
            {"id": "service000a/char000b", "uuid": "00002a6e-0000-1000-8000-00805f9b34fb", "flags": ["read", "notify"],
             "descs": [{"id": "service000a/char000b/desc000d", "uuid": "00002902-0000-1000-8000-00805f9b34fb"}]},
            {"id": "service000a/char000e", "uuid": "00002a6f-0000-1000-8000-00805f9b34fb", "flags": ["write"], "descs": []}]}])
        self.assertEqual(self.ask({"op": "ble_connect", "mac": "AA:BB:CC:DD:EE:01"})["ok"], False)   # one at a time
        self.bus.answers["ReadValue"] = b"\x2c\x01"
        self.assertEqual(self.ask({"op": "ble_read", "id": "service000a/char000b"}), {"ok": True, "id": "service000a/char000b", "hex": "2c01"})
        self.assertEqual(self.ask({"op": "ble_write", "id": "service000a/char000e", "hex": "0aFF", "response": False}), {"ok": True})
        self.assertEqual(self.bus.writes, [(SENSOR + "/service000a/char000e", b"\x0a\xff", False)])
        self.assertIn("BLE: wrote 2 bytes to service000a/char000e on C0:FF:EE:00:00:01 (no response)", self.logs())
        self.assertEqual(self.ask({"op": "ble_notify", "id": "service000a/char000b", "on": True}), {"ok": True})
        self.b.props_changed(SENSOR + "/service000a/char000b", btd.CHR, {"Value": b"\x2d\x01"})
        self.b.props_changed(SENSOR + "/service000a/char000e", btd.CHR, {"Value": b"\x00"})   # not subscribed: not passed on
        n = [e for e in self.evs if e.get("ev") == "notify"]
        self.assertEqual([(e["id"], e["hex"]) for e in n], [("service000a/char000b", "2d01")])
        self.assertEqual(self.ask({"op": "ble_stop_notify"}), {"ok": True})   # the page went away
        self.assertEqual(self.bus.calls[-1][:2], (SENSOR + "/service000a/char000b", "StopNotify"))
        self.assertEqual(self.b.state()["ble"]["notify"], [])
        self.assertEqual(self.ask({"op": "ble_disconnect"}), {"ok": True})
        self.assertIsNone(self.b.ble)
        self.assertIn("BLE: connected to Thermo (C0:FF:EE:00:00:01)", self.logs())

    def test_device_drops_the_link(self):
        self.connect()
        self.b.props_changed(SENSOR, btd.DEV, {"Connected": False})
        self.assertIsNone(self.b.ble)
        self.assertIn({"ev": "ble", "connected": False}, self.evs)

    def test_services_never_resolve(self):
        self.bus.answers["Connect"] = None
        out = []
        self.b.handle({"op": "ble_connect", "mac": "C0:FF:EE:00:00:01"}, out.append)
        self.assertEqual(out, [])
        self.loop.advance(15)
        self.assertEqual(out, [{"ok": False, "err": "connected, but the device never listed its services"}])
        self.assertEqual(self.bus.calls[-1][1], "Disconnect")
        self.assertFalse(self.b.ble_busy)

    def test_nothing_but_a_checked_id_or_mac_reaches_the_bus(self):
        self.connect()
        n = len(self.bus.calls)
        for req in ({"op": "ble_connect", "mac": "C0:FF:EE:00:00"}, {"op": "ble_connect", "mac": 5},
                    {"op": "ble_connect", "mac": "00:00:00:00:00:77"},   # never seen
                    {"op": "ble_read", "id": "service000a"}, {"op": "ble_read", "id": "service000a/char000b/../../x"},
                    {"op": "ble_read", "id": "service000a/char00ff"}, {"op": "ble_read", "id": ["x"]},
                    {"op": "ble_write", "id": "service000a/char000e", "hex": "0", "response": True},
                    {"op": "ble_write", "id": "service000a/char000e", "hex": "zz", "response": True},
                    {"op": "ble_write", "id": "service000a/char000e", "hex": "00" * 513, "response": True},
                    {"op": "ble_write", "id": "service000a/char000e", "hex": "", "response": True},
                    {"op": "ble_write", "id": "service000a/char000e", "hex": "00", "response": "yes"},
                    {"op": "ble_notify", "id": "service000a/char000b/desc000d", "on": True},
                    {"op": "ble_notify", "id": "service000a/char000b", "on": 1}):
            self.assertFalse(self.ask(req)["ok"], req)
        self.assertEqual(self.bus.calls[n:], [])
        self.assertEqual(self.bus.writes, [])


class ServerTest(unittest.TestCase):
    """The socket: one JSON line each way, watch streams events, only allowed uids, a bad line never kills it."""

    def setUp(self):
        mock.patch.object(btd, "print", create=True).start()
        self.addCleanup(mock.patch.stopall)
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "ctl")
        self.loop, self.bus, self.bufs = FakeLoop(), FakeBus(), {}
        s = os.path.join(self.d.name, "s.json")
        with open(s, "w") as f:
            json.dump({"pan": False}, f)
        self.b = Btd(self.bus, self.loop, settings_path=s, run=done)
        self.b.start()

    def tearDown(self):
        self.d.cleanup()

    def client(self, line):
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.connect(self.path)
        c.sendall(line)
        c.settimeout(2)
        return c

    def reply(self, c):
        """The next line from c (None if it closed), pumping the server meanwhile."""
        buf = self.bufs.get(c, b"")
        c.setblocking(False)
        for _ in range(50):
            if b"\n" in buf:
                line, self.bufs[c] = buf.split(b"\n", 1)
                return json.loads(line)
            self.loop.pump(0.05)
            try:
                d = c.recv(65536)
            except BlockingIOError:
                continue
            except ConnectionResetError:
                d = b""
            if not d:
                return None
            buf += d
        return None

    def test_requests_and_watch(self):
        Server(self.b, self.loop, self.path, {os.getuid()})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o666)
        c = self.client(b'{"op": "status"}\n')
        r = self.reply(c)
        self.assertEqual((r["ok"], r["ready"], r["address"]), (True, True, "D8:3A:DD:00:00:01"))
        c.close()
        c = self.client(b"not json\n")
        self.assertEqual(self.reply(c), {"ok": False, "err": "unknown op"})
        w = self.client(b'{"op": "watch"}\n')
        self.assertEqual(self.reply(w)["ev"], "state")
        d = self.client(b'{"op": "discoverable"}\n')
        self.assertTrue(self.reply(d)["ok"])
        evs = [self.reply(w) for _ in range(2)]
        self.assertEqual([e["ev"] for e in evs], ["log", "state"])
        self.assertEqual(evs[1]["discoverable"], 120)
        for s in (c, w, d):
            s.close()

    def test_other_users_are_turned_away(self):
        Server(self.b, self.loop, self.path, {os.getuid() + 12345})
        c = self.client(b'{"op": "status"}\n')
        self.assertIsNone(self.reply(c))
        c.close()


if __name__ == "__main__":
    unittest.main()


NAP = "00001116-0000-1000-8000-00805f9b34fb"


class DiagTest(BtdBase):
    def why(self):
        return [r["why"] for r in self.ask({"op": "diag"})["last_refusals"]]

    def test_each_refusal_path_is_recorded_and_logged(self):
        self.b.start()
        self.bus.objs[PHONE] = {btd.DEV: {"Alias": "Pixel 7"}}
        no = lambda: None
        self.b.agent_confirm(PHONE, 1, no, no)                       # window closed
        self.ask({"op": "discoverable"})
        self.b.agent_confirm(PHONE, 123456, no, no)
        self.b.agent_confirm(SENSOR, 2, no, no)                      # another pairing pending
        self.b.answer(False, "rejected by the user")                 # rejected
        self.b.agent_confirm(PHONE, 3, no, no)
        self.loop.advance(60)                                        # timed out
        for kind in ("RequestPinCode", "RequestPasskey", "DisplayPinCode"):
            self.b.agent_no_code(PHONE, kind)
        self.assertEqual(self.why(), ["window closed", "another pairing pending", "rejected", "timed out",
                                      "no code method", "no code method", "no code method"])
        r = self.ask({"op": "diag"})["last_refusals"][0]
        self.assertEqual(set(r), {"t", "mac", "why"})
        self.assertEqual(r["mac"], "AA:BB:CC:DD:EE:01")
        self.assertNotIn("123456", json.dumps(self.ask({"op": "diag"})))
        self.assertTrue(any("cp0 is not discoverable" in t for t in self.logs()))
        self.assertTrue(any("RequestPinCode" in t for t in self.logs()))

    def test_bluez_failures_and_last_ten(self):
        self.b.start()
        self.ask({"op": "discoverable"})
        self.b.agent_confirm(PHONE, 1, lambda: None, lambda: None)
        self.b.agent_cancel()                                        # the device gave up mid-pairing
        self.b.agent_cancel()                                        # bluez cancelled with nothing waiting
        self.b.agent_confirm(PHONE, 1, lambda: None, lambda: None)
        self.b.answer(True)
        self.b.props_changed(PHONE, btd.DEV, {"Connected": False})   # confirmed, never paired
        self.assertEqual(self.why(), ["failed: cancelled by the device", "failed: cancelled by bluez",
                                      "failed: disconnected before pairing finished"])
        for _ in range(12):
            self.b.agent_no_code(PHONE, "RequestPasskey")
        self.assertEqual(len(self.why()), 10)

    def test_diag_shape_and_tether(self):
        self.assertFalse(self.ask({"op": "diag"})["adapter"]["powered"])   # not ready: still answers
        self.b.start()
        self.bus.objs[AD][btd.ADAPTER].update({"Pairable": True, "Discoverable": True, "Class": 0x6c0000})
        self.bus.objs[PHONE] = {btd.DEV: {"Alias": "Pixel 7", "Paired": True, "Trusted": True, "Connected": False,
                                          "UUIDs": [NAP.upper(), btd.UUID_PANU]}}
        self.bus.objs[SENSOR] = {btd.DEV: {"Alias": "Tag", "Paired": False}}
        d = self.ask({"op": "diag"})
        self.assertEqual(d["adapter"], {"powered": True, "pairable": True, "discoverable": True, "class": 0x6c0000})
        self.assertEqual(d["agent"], {"registered_at_start": True})
        self.assertEqual((d["window_left"], d["pending"], d["last_refusals"]), (0, None, []))
        self.assertEqual(d["paired"], [{"mac": "AA:BB:CC:DD:EE:01", "name": "Pixel 7", "trusted": True, "connected": False,
                                        "uuids": [NAP, btd.UUID_PANU], "can_tether": True, "panu": True}])
        self.ask({"op": "discoverable"})
        self.b.agent_confirm(PHONE, 424242, lambda: None, lambda: None)
        d = self.ask({"op": "diag"})
        self.assertEqual(d["pending"], {"mac": "AA:BB:CC:DD:EE:01", "name": "Pixel 7"})
        self.assertEqual(d["window_left"], 120)

    def test_disconnect_then_reconnect_still_ends_trusted(self):
        self.b.start()
        self.ask({"op": "discoverable"})
        self.b.agent_confirm(PHONE, 1, lambda: None, lambda: None)
        self.b.answer(True)
        self.b.props_changed(PHONE, btd.DEV, {"Connected": False})
        self.b.props_changed(PHONE, btd.DEV, {"Connected": True})
        self.b.props_changed(PHONE, btd.DEV, {"Paired": True})
        self.assertIn((PHONE, "Trusted", True), self.bus.sets)
        self.assertEqual(self.why(), ["failed: disconnected before pairing finished"])

    def test_names_lose_control_characters(self):
        self.b.start()
        bad = "Evil" + chr(10) + "Paired and trusted: x" + chr(127) + chr(27)
        self.bus.objs[PHONE] = {btd.DEV: {"Alias": bad}}
        self.ask({"op": "discoverable"})
        self.b.agent_confirm(PHONE, 1, lambda: None, lambda: None)
        self.assertEqual(self.b.state()["pairing"]["name"], "EvilPaired and trusted: x")
        self.assertFalse([t for t in self.logs() if chr(10) in t or chr(27) in t])

    def test_service_refusals_do_not_push_out_pairing_refusals(self):
        self.b.start()
        self.b.agent_no_code(PHONE, "RequestPinCode")
        self.bus.objs[SENSOR] = {btd.DEV: {"Paired": False}}
        for _ in range(8):
            self.b.agent_authorize(SENSOR, btd.UUID_SPP, lambda: None, lambda: None)
        d = self.ask({"op": "diag"})
        self.assertEqual([r["why"] for r in d["last_refusals"]], ["no code method"])
        self.assertEqual(len(d["last_authorize_refusals"]), 5)

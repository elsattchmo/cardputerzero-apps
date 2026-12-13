"""Bluetooth: jbweb's routes over the root helper's fixed verbs (a fake helper), and the helper's bt verbs themselves
against a fake bluetoothctl and systemctl (the MAC re-checked, off when bluetooth.service is)."""
import asyncio
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from jbweb.bluetooth import Bluetooth, parse
from tests.test_modules import call, jcall
from tests.test_system import SysBase

LIST = ("dev AA:BB:CC:DD:EE:01 1 1 1 -60 audio-card 0 JBL Flip 5\n"
        "dev AA:BB:CC:DD:EE:02 0 0 0 -71 input-keyboard 0 Keys\n"
        "dev nonsense\n"
        "dev AA:BB:CC:DD:EE:04 1 1 0 -55 - 1 HC-05\n"
        "dev AA:BB:CC:DD:EE:03 1 0 0 - - 0 \n")


class BluetoothTest(SysBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        Bluetooth(self.app)

    def test_parse(self):
        d = parse(LIST)
        self.assertEqual([x["mac"] for x in d], ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:04", "AA:BB:CC:DD:EE:03", "AA:BB:CC:DD:EE:02"])
        self.assertEqual(d[0], {"mac": "AA:BB:CC:DD:EE:01", "paired": True, "trusted": True, "connected": True, "rssi": -60,
                                "kind": "audio-card", "serial": False, "name": "JBL Flip 5"})
        self.assertEqual((d[1]["serial"], d[1]["name"]), (True, "HC-05"))
        self.assertEqual((d[2]["rssi"], d[2]["kind"], d[2]["name"]), (None, "", ""))

    async def test_list_scan_and_off(self):
        self.helper["bt-list"] = (0, LIST)
        st, j = await jcall(self.port, "GET", "/api/bluetooth")
        self.assertEqual((st, len(j["devices"])), (200, 4))
        self.helper["bt-scan"] = (4, "Bluetooth is off: turn it on in Services\n")
        st, j = await jcall(self.port, "POST", "/api/bluetooth/scan", {})
        self.assertEqual((st, j["code"]), (409, "bt_off"))
        self.assertIn("turn it on in Services", j["err"])
        self.assertEqual(self.runs[-1], ["/usr/bin/systemctl", "start", "jbweb-script@bt-scan.service"])

    async def test_ops_send_only_a_checked_mac_and_are_logged(self):
        self.helper["bt-pair-aabbccddee02"] = (0, "Pairing successful\n")
        self.helper["bt-remove-aabbccddee01"] = (1, "Failed to remove device\n")
        st, j = await jcall(self.port, "POST", "/api/bluetooth/pair", {"mac": "aa:bb:cc:dd:ee:02"})
        self.assertEqual((st, j["ok"]), (200, True))
        st, j = await jcall(self.port, "POST", "/api/bluetooth/remove", {"mac": "AA:BB:CC:DD:EE:01"})
        self.assertEqual(st, 502)
        self.assertIn("Failed to remove", j["err"])
        for bad in ({"mac": "AA:BB:CC:DD:EE"}, {"mac": "AA:BB:CC:DD:EE:01; reboot"}, {"mac": 5}, {}):
            st, _ = await jcall(self.port, "POST", "/api/bluetooth/connect", bad)
            self.assertEqual(st, 400, bad)
        st, _, _ = await call(self.port, "POST", "/api/bluetooth/trust", {"mac": "AA:BB:CC:DD:EE:01"}, csrf=None)
        self.assertEqual(st, 403)
        self.assertEqual([r[-1] for r in self.runs], ["jbweb-script@bt-pair-aabbccddee02.service", "jbweb-script@bt-remove-aabbccddee01.service"])
        self.assertEqual(self.actions(), ["bluetooth remove AA:BB:CC:DD:EE:01: exit 1", "bluetooth pair AA:BB:CC:DD:EE:02: exit 0"])

    def test_polkit_allows_exactly_the_bt_verbs(self):
        pk = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging", "50-jbweb.rules")
        with open(pk) as f:
            self.assertIn("bt-(list|scan)|bt-(pair|connect|disconnect|trust|remove|rfbind|rfrelease)-[0-9a-f]{12}", f.read())


APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(APP, "packaging", "jbweb-script")


@unittest.skipUnless(shutil.which("sh") and shutil.which("sed"), "needs a POSIX shell")
class BtHelperTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        T = self.t.name
        self.out, self.log, b = os.path.join(T, "out"), os.path.join(T, "log"), os.path.join(T, "bin")
        os.makedirs(b)
        logw = 'echo "$(basename "$0") $*" >>"%s"\n' % self.log
        self.btctl = os.path.join(b, "bluetoothctl")
        with open(self.btctl, "w") as f:
            f.write("#!/bin/sh\n" + logw + 'for a; do last=$a; done\n'
                    'case "$*" in devices) printf "Device AA:BB:CC:DD:EE:01 JBL Flip 5\\nDevice bogus x\\n";;\n'
                    '  "info AA:BB:CC:DD:EE:01") printf "\\tName: JBL Flip 5\\n\\tIcon: audio-card\\n\\tPaired: yes\\n\\tTrusted: no\\n'
                    '\\tConnected: yes\\n\\tRSSI: 0xffffffc4 (-60)\\n";;\n'
                    '  *pair*) echo "Failed to pair: org.bluez.Error.AuthenticationFailed"; exit 1;;\n'
                    '  *) echo "Successful";;\nesac\n')
        self.sysctl = os.path.join(b, "systemctl")
        with open(self.sysctl, "w") as f:
            f.write("#!/bin/sh\n" + logw + 'exit "${FAKE_BT_OFF:-0}"\n')
        for p in (self.btctl, self.sysctl):
            os.chmod(p, 0o755)

    def tearDown(self):
        self.t.cleanup()

    def run_verb(self, verb, off=False):
        env = dict(os.environ, JBW_TEST="1", JBW_OUT=self.out, JBW_BTCTL=self.btctl, JBW_SYSTEMCTL=self.sysctl,
                   FAKE_BT_OFF="3" if off else "0")
        r = subprocess.run(["sh", SCRIPT, verb], env=env, capture_output=True, text=True)
        out = open(os.path.join(self.out, verb + ".out")).read() if os.path.exists(os.path.join(self.out, verb + ".out")) else ""
        return r.returncode, out, r.stderr

    def calls(self):
        return open(self.log).read().splitlines() if os.path.exists(self.log) else []

    def test_list(self):
        code, out, _ = self.run_verb("bt-list")
        self.assertEqual((code, out), (0, "dev AA:BB:CC:DD:EE:01 1 0 1 -60 audio-card 0 JBL Flip 5\n"))

    def test_off_is_exit_4_and_bluetoothctl_never_runs(self):
        code, out, _ = self.run_verb("bt-scan", off=True)
        self.assertEqual(code, 4)
        self.assertIn("turn it on in Services", out)
        self.assertFalse([c for c in self.calls() if c.startswith("bluetoothctl")])

    def test_ops_get_the_mac_from_the_verb(self):
        code, out, _ = self.run_verb("bt-connect-aabbccddee01")
        self.assertEqual(code, 0)
        self.assertIn("bluetoothctl --timeout 25 connect AA:BB:CC:DD:EE:01", self.calls())
        code, out, _ = self.run_verb("bt-pair-aabbccddee01")
        self.assertEqual(code, 1)
        self.assertIn("AuthenticationFailed", out)
        self.assertIn("bluetoothctl --agent NoInputNoOutput --timeout 25 pair AA:BB:CC:DD:EE:01", self.calls())

    def test_bad_macs_and_ops_are_refused_before_anything_runs(self):
        for verb in ("bt-connect-aabbccddee0", "bt-connect-AABBCCDDEE01", "bt-connect-aabbccddee01x", "bt-unpair-aabbccddee01",
                     "bt-connect-aabbcc;ddee01"):
            code, _, err = self.run_verb(verb)
            self.assertEqual(code, 2, verb)
        self.assertEqual(self.calls(), [])

    # ---- the serial port (RFCOMM): the channel comes from the device's SDP record, never from jbweb ----
    def rf(self, verb, ch="3", off=False):
        b = os.path.dirname(self.btctl)
        state = os.path.join(self.t.name, "rfcomm.state")
        logw = 'echo "$(basename "$0") $*" >>"%s"\n' % self.log
        with open(os.path.join(b, "rfcomm"), "w") as f:
            f.write("#!/bin/sh\n" + logw + 'touch "%s"\ncase "$1" in -a) cat "%s";;\n'
                    '  bind) echo "rfcomm$2: $3 channel $4 clean " >>"%s";;\n'
                    '  release) grep -v "^rfcomm$2:" "%s" >"%s.n"; mv "%s.n" "%s";;\nesac\n' % ((state,) * 2 + (state,) + (state,) * 4))
        with open(os.path.join(b, "sdptool"), "w") as f:
            f.write("#!/bin/sh\n" + logw + '[ -n "$FAKE_CH" ] || exit 0\nprintf \'Searching for SP on %s ...\\nService Name: Serial Port\\n'
                    '  "RFCOMM" (0x0003)\\n    Channel: %s\\n\' "$3" "$FAKE_CH"\n')
        for n in ("rfcomm", "sdptool"):
            os.chmod(os.path.join(b, n), 0o755)
        env = dict(os.environ, JBW_TEST="1", JBW_OUT=self.out, JBW_BTCTL=self.btctl, JBW_SYSTEMCTL=self.sysctl,
                   JBW_RFCOMM=os.path.join(b, "rfcomm"), JBW_SDPTOOL=os.path.join(b, "sdptool"), FAKE_CH=ch,
                   FAKE_BT_OFF="3" if off else "0")
        r = subprocess.run(["sh", SCRIPT, verb], env=env, capture_output=True, text=True)
        p = os.path.join(self.out, verb + ".out")
        return r.returncode, open(p).read() if os.path.exists(p) else ""

    def test_rfbind_takes_the_channel_from_sdp_and_reuses_a_binding(self):
        self.assertEqual(self.rf("bt-rfbind-aabbccddee04"), (0, "rfcomm0 AA:BB:CC:DD:EE:04 3\n"))
        self.assertIn("sdptool search --bdaddr AA:BB:CC:DD:EE:04 SP", self.calls())
        self.assertIn("rfcomm bind 0 AA:BB:CC:DD:EE:04 3", self.calls())
        self.assertEqual(self.rf("bt-rfbind-aabbccddee04"), (0, "rfcomm0 AA:BB:CC:DD:EE:04 3\n"))   # already bound: the same
        self.assertEqual(self.rf("bt-rfbind-aabbccddee05", ch="1"), (0, "rfcomm1 AA:BB:CC:DD:EE:05 1\n"))   # the next free one
        self.assertEqual(self.rf("bt-rfrelease-aabbccddee04"), (0, "rfcomm0 released\n"))
        self.assertIn("rfcomm release 0", self.calls())
        code, out = self.rf("bt-disconnect-aabbccddee05")   # Disconnect releases it too
        self.assertEqual(code, 0)
        self.assertIn("rfcomm release 1", self.calls())

    def test_rfbind_refuses_without_a_serial_port_or_with_a_bad_channel(self):
        for ch, why in (("", "offers no Serial Port"), ("31", "bad RFCOMM channel"), ("0", "bad RFCOMM channel"), ("1;x", "offers no Serial Port")):
            code, out = self.rf("bt-rfbind-aabbccddee04", ch=ch)
            self.assertEqual(code, 3, ch)
            self.assertIn(why, out)
        self.assertFalse([c for c in self.calls() if c.startswith("rfcomm bind")])
        code, out = self.rf("bt-rfbind-aabbccddee04", off=True)
        self.assertEqual(code, 4)
        open(self.log, "w").close()
        for verb in ("bt-rfbind-aabbccddee0", "bt-rfbind-AABBCCDDEE04", "bt-rfrelease-aabbccddee04;x"):
            self.assertEqual(self.rf(verb)[0], 2, verb)
        self.assertFalse([c for c in self.calls() if c.startswith("sdptool")])


class FakeBtd:
    """jbweb-btd's socket: records each request; replies from answer(req); a watch gets the events in self.events."""

    def __init__(self, path, answer):
        self.path, self.answer, self.got, self.events = path, answer, [], []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(8)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            req = json.loads(c.makefile().readline())
            self.got.append(req)
            if req.get("op") == "watch":
                for ev in self.events:
                    c.sendall((json.dumps(ev) + "\n").encode())
            else:
                c.sendall((json.dumps(self.answer(req)) + "\n").encode())
            c.close()

    def close(self):
        self.sock.close()


STATE = {"ready": True, "powered": True, "name": "cp0", "address": "D8:3A:DD:00:00:01", "discoverable": 0, "pairing": None,
         "settings": {"pan": True, "spp": False}, "pan": {"on": True, "address": "10.78.0.1", "clients": []},
         "spp": {"on": False, "clients": []}, "ble": None}


class BtdRoutesTest(SysBase):
    """jbweb's side of jbweb-btd: every field checked before it goes, logs, CSRF, and "off" when it is not there."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sock = os.path.join(self.d.name, "btd")
        self.answers = {}
        self.btd = FakeBtd(self.sock, lambda r: self.answers.get(r["op"], {"ok": True}))
        self.bt = Bluetooth(self.app, btd_sock=self.sock)

    async def asyncTearDown(self):
        self.btd.close()
        await super().asyncTearDown()

    def sent(self):
        return [r for r in self.btd.got if r["op"] != "watch"]

    async def test_state_discoverable_confirm_settings(self):
        self.answers["status"] = dict(STATE, ok=True, blocked=True)
        st, j = await jcall(self.port, "GET", "/api/bluetooth/state")
        self.assertEqual((st, j["ok"], j["pan"]["address"], j["blocked"]), (200, True, "10.78.0.1", True))
        self.answers["discoverable"] = {"ok": True, "left": 120}
        st, j = await jcall(self.port, "POST", "/api/bluetooth/discoverable", {})
        self.assertEqual((st, j["left"]), (200, 120))
        st, j = await jcall(self.port, "POST", "/api/bluetooth/confirm", {"accept": True})
        self.assertEqual(st, 200)
        self.answers["confirm"] = {"ok": False, "err": "no pairing is waiting"}
        st, j = await jcall(self.port, "POST", "/api/bluetooth/confirm", {"accept": False})
        self.assertEqual((st, j["err"]), (409, "no pairing is waiting"))
        st, j = await jcall(self.port, "POST", "/api/bluetooth/settings", {"spp": True})
        self.assertEqual(st, 200)
        for path, bad in (("confirm", {"accept": "yes"}), ("confirm", {}), ("settings", {}), ("settings", {"spp": 1}),
                          ("settings", {"spp": True, "op": "ble_write"}), ("settings", [True])):
            st, _ = await jcall(self.port, "POST", "/api/bluetooth/" + path, bad)
            self.assertEqual(st, 400, bad)
        st, _, _ = await call(self.port, "POST", "/api/bluetooth/discoverable", {}, csrf=None)
        self.assertEqual(st, 403)
        self.assertEqual([r["op"] for r in self.sent()], ["status", "discoverable", "confirm", "confirm", "set"])
        self.assertEqual(self.sent()[-1], {"op": "set", "spp": True})
        self.assertEqual(self.actions(), ["bluetooth settings: serial console on", "bluetooth pairing accepted",
                                          "bluetooth: made discoverable"])

    async def test_ble_ops_are_checked_and_logged(self):
        self.answers["ble_connect"] = {"ok": True, "tree": []}
        self.answers["ble_write"] = {"ok": True}
        st, j = await jcall(self.port, "POST", "/api/ble/scan", {"secs": 5})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/ble/connect", {"mac": "c0:ff:ee:00:00:01"})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/ble/read", {"id": "service000a/char000b"})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/ble/write", {"id": "service000a/char000e", "hex": "0AFF", "response": True, "confirm": True})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/ble/notify", {"id": "service000a/char000b", "on": True})
        self.assertEqual(st, 200)
        st, _ = await jcall(self.port, "POST", "/api/ble/stop", {})
        self.assertEqual(st, 200)
        n = len(self.sent())
        for op, bad in (("scan", {"secs": 0}), ("scan", {"secs": "8"}), ("connect", {"mac": "C0:FF:EE:00:00"}),
                        ("connect", {"mac": "C0:FF:EE:00:00:01/../x"}), ("read", {"id": "service000a"}),
                        ("read", {"id": "/org/bluez/hci0"}), ("read", {"id": "service000a/char000b/../../x"}),
                        ("write", {"id": "service000a/char000e", "hex": "0aff", "response": True}),   # not confirmed
                        ("write", {"id": "service000a/char000e", "hex": "0g", "response": True, "confirm": True}),
                        ("write", {"id": "service000a/char000e", "hex": "00" * 513, "response": True, "confirm": True}),
                        ("write", {"id": "service000a/char000e", "hex": "00", "response": "yes", "confirm": True}),
                        ("notify", {"id": "service000a/char000b", "on": "yes"}), ("read", [1])):
            st, _ = await jcall(self.port, "POST", "/api/ble/" + op, bad)
            self.assertEqual(st, 400, (op, bad))
        self.assertEqual(len(self.sent()), n)   # none of them reached jbweb-btd
        st, _, _ = await call(self.port, "POST", "/api/ble/write", {"id": "service000a/char000e", "hex": "00", "response": True,
                                                                    "confirm": True}, csrf=None)
        self.assertEqual(st, 403)
        self.assertEqual(self.sent()[:4], [{"op": "ble_scan", "secs": 5}, {"op": "ble_connect", "mac": "C0:FF:EE:00:00:01"},
                                           {"op": "ble_read", "id": "service000a/char000b"},
                                           {"op": "ble_write", "id": "service000a/char000e", "hex": "0aff", "response": True}])
        self.assertEqual(self.sent()[-1], {"op": "ble_stop_notify"})
        self.assertEqual(self.actions(), ["BLE write 2 bytes to service000a/char000e: ok", "BLE connect C0:FF:EE:00:00:01: ok"])

    async def test_diag_route_ctl_line_and_can_tether(self):
        diag = {"ok": True, "adapter": {"powered": True, "pairable": True, "discoverable": False, "class": 0},
                "agent": {"registered": True, "default": True}, "window_left": 42, "pending": None,
                "last_refusals": [{"t": 1, "mac": "AA:BB:CC:DD:EE:01", "why": "no code method"}],
                "paired": [{"mac": "AA:BB:CC:DD:EE:01", "name": "JBL Flip 5", "trusted": True, "connected": True,
                            "uuids": [], "can_tether": True, "panu": False}]}
        self.answers["diag"] = diag
        st, j = await jcall(self.port, "GET", "/api/bluetooth/diag")
        self.assertEqual((st, j["window_left"], j["last_refusals"][0]["why"]), (200, 42, "no code method"))
        self.assertEqual(self.bt.ctl_line("diag"), "OK 1 1 42 0 no_code_method")
        self.answers["diag"] = dict(diag, last_refusals=[], pending={"mac": "x", "name": "y"}, window_left=0)
        self.assertEqual(self.bt.ctl_line("diag"), "OK 1 1 0 1 -")
        self.helper["bt-list"] = (0, LIST)
        st, j = await jcall(self.port, "GET", "/api/bluetooth")
        self.assertEqual({d["mac"]: d["can_tether"] for d in j["devices"]}["AA:BB:CC:DD:EE:01"], True)
        self.assertEqual(sum(d["can_tether"] for d in j["devices"]), 1)   # only the one btd says can
        self.answers["diag"] = {"ok": False, "err": "Bluetooth is not ready"}
        self.assertEqual(self.bt.ctl_line("diag"), "ERR Bluetooth is not ready")

    async def test_list_survives_a_hung_or_odd_btd(self):
        self.helper["bt-list"] = (0, LIST)
        self.answers["diag"] = {"ok": True, "paired": "garbage"}
        st, j = await jcall(self.port, "GET", "/api/bluetooth")
        self.assertEqual((st, sum(d["can_tether"] for d in j["devices"])), (200, 0))
        real = self.bt._ask

        async def hung(obj, timeout=10.0):
            self.assertLessEqual(timeout, 2.0)
            return await real(obj, timeout)
        self.bt._ask = hung
        st, j = await jcall(self.port, "GET", "/api/bluetooth")
        self.assertEqual(st, 200)

    async def test_btd_not_running_is_bluetooth_off(self):
        self.btd.close()
        os.unlink(self.sock)
        for method, path, body in (("GET", "/api/bluetooth/state", None), ("POST", "/api/bluetooth/discoverable", {}),
                                   ("GET", "/api/ble/tree", None)):
            st, j = await jcall(self.port, method, path, body)
            self.assertEqual((st, j["code"]), (409, "bt_off"), path)
        self.assertEqual(self.bt.ctl_line("discoverable"), "ERR Bluetooth is off: turn it on in Services")

    async def test_events_state_logs_live_and_the_cardputer(self):
        self.assertEqual(self.bt.ctl_line("status"), "OK off 0 - -")   # nothing heard yet
        self.btd.events = [dict(STATE, ev="state", discoverable=88, pairing={"mac": "AA:BB:CC:DD:EE:01", "name": "Pixel 7", "code": "042042"}),
                           {"ev": "log", "seq": 1, "t": 1, "text": "Pairing request from Pixel 7 (AA:BB:CC:DD:EE:01): code 042042"}]
        seen, link = [], self.bt.link
        link.on_event = lambda ev: (seen.append(dict(ev)), setattr(link, "stopped", ev.get("ev") == "down"), self.bt._event(ev))
        with mock.patch("jbweb.bluetooth.RETRY", 0):   # one pass: the stream ends, "down", stop
            await asyncio.get_running_loop().run_in_executor(None, link.watch)
        self.assertEqual([e["ev"] for e in seen], ["state", "log", "down"])
        self.assertEqual(self.btd.got[0], {"op": "watch"})
        self.assertIsNone(self.bt.state)   # the stream ended: down again
        self.bt._event(dict(self.btd.events[0]))
        self.assertEqual(self.bt.ctl_line("status"), "OK on 88 042042 Pixel_7")
        logs = [r["text"] for r in self.store.log_get(kind="bluetooth")]
        self.assertEqual(logs, ["Pairing request from Pixel 7 (AA:BB:CC:DD:EE:01): code 042042"])
        self.assertIsNone(self.bt.live())
        self.bt._event(dict(STATE, ev="state", pan={"on": True, "clients": [{"mac": "AA:BB:CC:DD:EE:01", "name": "Laptop"}]},
                            spp={"on": True, "clients": [{"mac": "AA:BB:CC:DD:EE:02", "name": "Phone"}]}))
        self.assertEqual(self.bt.ctl_line("status"), "OK client 0 - Laptop")
        self.assertEqual(self.bt.live(), {"id": "bluetooth", "title": "Bluetooth: Laptop connected (network)",
                                          "detail": "Phone (serial console)", "href": "#system"})
        st, j = await jcall(self.port, "GET", "/api/live")
        self.assertIn("Bluetooth: Laptop connected (network)", [x["title"] for x in j["live"]])
        self.answers["confirm"] = {"ok": True}
        self.assertEqual(self.bt.ctl_line("confirm 1"), "OK")
        self.assertEqual(self.sent()[-1], {"op": "confirm", "accept": True})
        self.assertEqual(self.bt.ctl_line("confirm 2"), "ERR unknown bt command")
        self.assertEqual(self.actions(), ["bluetooth confirm 1"])

    async def test_serial_port_bind_marks_the_device_and_disconnect_releases(self):
        self.helper["bt-list"] = (0, LIST)
        self.helper["bt-rfbind-aabbccddee04"] = (0, "rfcomm0 AA:BB:CC:DD:EE:04 3\n")
        st, j = await jcall(self.port, "POST", "/api/bluetooth/serial", {"mac": "AA:BB:CC:DD:EE:04", "on": True, "name": "HC-05"})
        self.assertEqual((st, j["port"]), (200, "rfcomm0"))
        self.assertEqual(self.store.get("bt.rfcomm"), {"rfcomm0": {"mac": "AA:BB:CC:DD:EE:04", "name": "HC-05", "channel": 3}})
        st, j = await jcall(self.port, "GET", "/api/bluetooth")
        self.assertEqual({d["mac"]: d["port"] for d in j["devices"]}["AA:BB:CC:DD:EE:04"], "rfcomm0")
        self.helper["bt-disconnect-aabbccddee04"] = (0, "rfcomm0 released\nSuccessful disconnected\n")
        st, _ = await jcall(self.port, "POST", "/api/bluetooth/disconnect", {"mac": "AA:BB:CC:DD:EE:04"})
        self.assertEqual((st, self.store.get("bt.rfcomm")), (200, {}))
        for bad in ({"mac": "AA:BB:CC:DD:EE:04"}, {"mac": "AA:BB:CC:DD:EE:04", "on": "yes"}, {"mac": "x", "on": True}):
            st, _ = await jcall(self.port, "POST", "/api/bluetooth/serial", bad)
            self.assertEqual(st, 400, bad)
        self.helper["bt-rfbind-aabbccddee04"] = (3, "refused: AA:BB:CC:DD:EE:04 offers no Serial Port\n")
        st, j = await jcall(self.port, "POST", "/api/bluetooth/serial", {"mac": "AA:BB:CC:DD:EE:04", "on": True})
        self.assertEqual(st, 502)
        self.assertIn("offers no Serial Port", j["err"])
        self.assertEqual(self.actions()[0], "bluetooth serial port bind AA:BB:CC:DD:EE:04: exit 3")

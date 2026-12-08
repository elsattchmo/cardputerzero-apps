"""USB passthrough: the device list from a fake sysfs, the deny list, bus id checks, share/unshare through a fake root
helper, the idle auto-unshare and the remote flag."""
import os
import types

from jbweb.auth import Auth
from jbweb.modules.usbip import BUSID_RE, Usbip, scan
from tests.test_modules import Base, jcall

# busid -> (vid, pid, class, product, interface driver)
DEVS = {"1-1": ("05e3", "0610", "09", "USB2.0 Hub", "hub"), "1-1.1": ("0fe6", "9900", "00", "USB 10/100 LAN", "sr9700"),
        "1-1.2": ("0403", "6001", "00", "FT232R USB UART", "ftdi_sio"), "1-1.3": ("1a40", "0101", "09", "Hub", "hub"),
        "1-1.3.1": ("0781", "5567", "00", "Cruzer Blade", "usb-storage")}


def make_sys(root):
    base = os.path.join(root, "bus/usb/devices")
    drv = os.path.join(root, "bus/usb/drivers")
    for d in ("usb", "usbip-host", "ftdi_sio", "hub", "sr9700", "usb-storage"):
        os.makedirs(os.path.join(drv, d), exist_ok=True)
    os.makedirs(os.path.join(base, "usb1"))
    for b, (v, p, c, prod, ifd) in DEVS.items():
        d = os.path.join(base, b)
        os.makedirs(os.path.join(d, b + ":1.0"))
        for k, val in (("idVendor", v), ("idProduct", p), ("bDeviceClass", c), ("product", prod)):
            with open(os.path.join(d, k), "w") as f:
                f.write(val + "\n")
        os.symlink(os.path.join(drv, "usb"), os.path.join(d, "driver"))
        os.symlink(os.path.join(drv, ifd), os.path.join(d, b + ":1.0", "driver"))


class UsbipTest(Base):
    known = {"usbip": ("USB passthrough", False)}
    fw_answer = b"OK\n"

    def reply(self, line):
        """jumpboxd: the fw verbs the module sends."""
        return self.fw_answer

    def loader(self, mid):
        self.mod = Usbip(self.sysroot, root_verb=self.verb, clock=lambda: self.now)
        return self.mod

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sysroot, self.now, self.verbs, self.verb_fails = os.path.join(self.d.name, "sys"), 1000.0, [], False
        make_sys(self.sysroot)
        self.app.auth = types.SimpleNamespace(remote={})
        self.mods.load()

    def bind(self, b, on):
        d = os.path.join(self.sysroot, "bus/usb/devices", b)
        os.unlink(os.path.join(d, "driver"))
        os.symlink(os.path.join(self.sysroot, "bus/usb/drivers", "usbip-host" if on else "usb"), os.path.join(d, "driver"))
        st = os.path.join(d, "usbip_status")
        if on:
            with open(st, "w") as f:
                f.write("1\n")
        elif os.path.exists(st):
            os.unlink(st)

    def verb(self, v):
        """The root helper: binds/unbinds in the fake sysfs."""
        self.verbs.append(v)
        if self.verb_fails:
            return 1, "usbip: error: bind failed"
        on = v.startswith("usb-share-")
        b = v[len("usb-share-"):] if on else v[len("usb-unshare-"):]
        if os.path.exists(os.path.join(self.sysroot, "bus/usb/devices", b)):
            self.bind(b, on)
        return 0, "ok"

    def logs(self):
        return [r["text"] for r in self.store.log_get(kind="usbip")][::-1]

    def test_scan_by_socket_with_ids_names_drivers(self):
        d = {x["busid"]: x for x in scan(self.sysroot)}
        self.assertNotIn("usb1", d)
        self.assertEqual((d["1-1.2"]["socket"], d["1-1.2"]["id"], d["1-1.2"]["product"], d["1-1.2"]["driver"]),
                         ("USB-A", "0403:6001", "FT232R USB UART", "ftdi_sio"))
        self.assertEqual(d["1-1.3.1"]["socket"], "USB-C 1")   # behind a user's hub on USB-C 1
        self.assertEqual(d["1-1"]["deny"], "the Cardputer's internal USB hub")
        self.assertEqual(d["1-1.1"]["deny"], "the Cardputer's Ethernet adapter")
        self.assertEqual(d["1-1.3"]["deny"], "a USB hub")
        self.assertIsNone(d["1-1.3.1"]["deny"])

    async def test_status_never_offers_the_hub_or_ethernet(self):
        st, j = await jcall(self.port, "GET", "/api/m/usbip/status")
        self.assertEqual(st, 200)
        self.assertEqual([x["busid"] for x in j["devices"]], ["1-1.2", "1-1.3.1"])

    def test_busid_pattern(self):
        for ok in ("1-1.2", "1-1.3.1", "12-4"):
            self.assertTrue(BUSID_RE.fullmatch(ok))
        for bad in ("usb1", "1-1.2;reboot", "1-1.2\n", "../1-1", "1-", "-1", "1-1 2", ""):
            self.assertFalse(BUSID_RE.fullmatch(bad), bad)

    async def test_bad_busid_and_denied_refused_without_the_helper(self):
        for b, want in (("1-1.2;reboot", 400), ("1-1.2\n", 400), (12, 400), ("1-1", 403), ("1-1.1", 403), ("1-1.3", 403),
                        ("1-1.4", 404)):
            st, j = await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": b})
            self.assertEqual(st, want, b)
        self.assertEqual(self.verbs, [])

    async def test_share_unshare_through_the_helper_with_remote_flag_and_log(self):
        auth = Auth.__new__(Auth)
        auth.call_handler, auth.remote = None, self.app.auth.remote
        self.assertEqual(auth.handle("remote status"), "OK -")
        st, j = await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.2"})
        self.assertEqual((st, j), (200, {"ok": True, "busid": "1-1.2"}))
        self.assertEqual(self.verbs, ["usb-share-1-1.2"])
        self.assertEqual(auth.handle("remote status"), "OK usb")
        st, j = await jcall(self.port, "GET", "/api/m/usbip/status")
        dev = next(x for x in j["devices"] if x["busid"] == "1-1.2")
        self.assertTrue(dev["shared"])
        self.assertEqual(dev["idle_left_s"], 3600)
        self.assertEqual(j["shared"], ["1-1.2"])
        self.assertEqual((await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.2"}))[0], 409)
        self.now += 125
        st, j = await jcall(self.port, "POST", "/api/m/usbip/unshare", {"busid": "1-1.2"})
        self.assertEqual(st, 200)
        self.assertEqual(self.verbs[-1], "usb-unshare-1-1.2")
        self.assertEqual(auth.handle("remote status"), "OK -")
        self.assertEqual(self.logs(), ["USB 1-1.2 FT232R USB UART (0403:6001) on USB-A shared by 127.0.0.1",
                                       "USB 1-1.2 FT232R USB UART (0403:6001) on USB-A shared by 127.0.0.1, stopped after 125s: "
                                       "stopped by 127.0.0.1"])
        self.assertEqual((await jcall(self.port, "POST", "/api/m/usbip/unshare", {"busid": "1-1.2"}))[0], 409)

    async def test_firewall_follows_the_shares(self):
        await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.2"})
        await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.3.1"})
        await jcall(self.port, "POST", "/api/m/usbip/unshare", {"busid": "1-1.2"})   # one still shared: stays open
        self.assertEqual(self.lines(), ["fw open usbip", "fw open usbip"])
        self.fw_answer = b"ERR firewall guard not loaded\n"
        st, j = await jcall(self.port, "POST", "/api/m/usbip/unshare", {"busid": "1-1.3.1"})
        self.assertEqual((st, j), (200, {"ok": True, "fw_err": "Stopped sharing, but the firewall didn't close USB/IP: firewall guard not loaded"}))
        self.assertEqual(self.lines()[-1], "fw close usbip")
        st, j = await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.2"})
        self.assertEqual((st, j["ok"], j["fw_err"]), (200, True, "Shared, but the firewall didn't open USB/IP: firewall guard not loaded"))
        self.assertIn("The firewall didn't open USB/IP: firewall guard not loaded", self.logs())
        self.fw_answer = b"OK\n"
        self.now += 3601   # the idle auto-unshare closes it too
        self.mod.tick()
        self.assertEqual(self.lines()[-1], "fw close usbip")

    async def test_helper_failure_is_shown_and_nothing_recorded(self):
        self.verb_fails = True
        st, j = await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.2"})
        self.assertEqual((st, j["err"]), (502, "usbip: error: bind failed"))
        self.assertEqual(self.mod.shared, {})

    async def test_csrf(self):
        st, _ = await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.2"}, csrf="no")
        self.assertEqual(st, 403)
        self.assertEqual(self.verbs, [])

    async def test_idle_auto_unshare_from_the_last_attach(self):
        await jcall(self.port, "POST", "/api/m/usbip/share", {"busid": "1-1.2"})
        st = os.path.join(self.sysroot, "bus/usb/devices/1-1.2/usbip_status")
        self.now += 50 * 60
        with open(st, "w") as f:
            f.write("2\n")   # a PC attached
        self.mod.tick()
        self.now += 50 * 60   # 100 min after the share, but attached until 50 min ago
        with open(st, "w") as f:
            f.write("1\n")
        self.mod.tick()
        self.assertIn("1-1.2", self.mod.shared)
        self.now += 10 * 60
        self.mod.tick()
        self.assertNotIn("1-1.2", self.mod.shared)
        self.assertEqual(self.verbs[-1], "usb-unshare-1-1.2")
        self.assertRegex(self.logs()[-1], r"stopped after 6600s: no PC attached for 60 min$")

    async def test_restart_adopts_a_share_and_a_gone_device_closes(self):
        self.bind("1-1.3.1", True)   # shared before jbweb started
        self.mod.tick()
        self.assertEqual(sorted(self.mod.shared), ["1-1.3.1"])
        self.bind("1-1.3.1", False)  # unplugged (or unbound by hand)
        self.mod.tick()
        self.assertEqual(self.mod.shared, {})
        self.assertEqual(self.verbs, ["usb-unshare-1-1.3.1"])   # the helper stops usbipd with the last share
        self.assertRegex(self.logs()[-1], r"^USB 1-1.3.1 .* stopped after 0s: the device went away$")

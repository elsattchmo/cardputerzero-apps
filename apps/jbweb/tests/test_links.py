"""Links (Cambium): the stdlib SNMP client against a fake agent, the
alignment math, and the module: credentials (never returned or logged, 0600, fresh login, CSRF), detection, the radio
view, alignment (page and Cardputer), and the color code change (preview, backup, confirm, read back, log)."""
import json
import os
import socket
import stat
import threading
import time
import unittest

from jbweb import snmp as S
from jbweb.align import Align, PEAK_HOLD, bar_pct, tone_hz
from jbweb.modules import links as L
from tests.test_modules import Base, call, jcall
from tests.util import until

SM, BOX = "1.3.6.1.4.1.161.19.3.2.2.", "1.3.6.1.4.1.161.19.3.3."


def sm_mib(cc=12):
    """A PMP 450 SM registered to an AP with color code 12: OID -> (tag, value)."""
    o = lambda v: (S.OCTETS, v.encode())
    return {"1.3.6.1.2.1.1.1.0": o("CANOPY 20.0.1 SM"), "1.3.6.1.2.1.1.2.0": (S.OID, "1.3.6.1.4.1.161.19.250.256"),
            "1.3.6.1.2.1.1.5.0": o("Tower3-SM7"), BOX + "1.1.0": o("CANOPY 20.0.1 SM-DES"),
            BOX + "1.3.0": (S.OCTETS, bytes.fromhex("0a003e112233")), BOX + "1.6.0": o("5 GHz MU-MIMO OFDM - Subscriber Module"),
            BOX + "2.2.0": (S.INT, cc), SM + "1.0": o("REGISTERED"), SM + "3.0": (S.GAUGE32, 2), SM + "8.0": o("-63.4"),
            SM + "9.0": (S.OCTETS, bytes.fromhex("0a003eaabbcc")), SM + "21.0": (S.INT, -63), SM + "23.0": (S.INT, 25),
            SM + "65.0": (S.INT, 12), SM + "67.0": (S.GAUGE32, 5745000), SM + "95.0": (S.INT, 28), SM + "106.0": (S.INT, 26),
            "1.3.6.1.4.1.161.19.3.2.1.97.0": (S.INT, 0), "1.3.6.1.4.1.161.19.3.2.1.99.0": (S.INT, 40),
            "1.3.6.1.2.1.4.20.1.3.127.0.0.1": (S.IPADDR, "255.0.0.0"), "1.3.6.1.2.1.4.20.1.3.169.254.1.1": (S.IPADDR, "255.255.0.0"),
            "1.3.6.1.2.1.4.21.1.7.0.0.0.0": (S.IPADDR, "169.254.0.1"), BOX + "2.37.0": o("255.255.0.0"),
            "1.3.6.1.4.1.161.19.3.3.3.4.0": (S.INT, 0)}


def enc(tag, v):
    if tag in (S.INT,):
        return S.enc_int(v)
    if tag in (S.GAUGE32, S.COUNTER32, S.TICKS):
        return S.tlv(tag, v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big"))
    if tag == S.OID:
        return S.enc_oid(v)
    if tag == S.IPADDR:
        return S.tlv(S.IPADDR, bytes(int(x) for x in v.split(".")))
    return S.tlv(tag, v)


def okey(o):
    return [int(x) for x in o.split(".")]


class FakeAgent:
    """An SNMP v2c agent on 127.0.0.1: GET, GETNEXT, SET (write community only); a wrong community gets silence."""

    def __init__(self, mib, community="Canopy", write="Private", drop=0):
        self.mib, self.community, self.write, self.drop = mib, community, write, drop
        self.got, self.sets = [], []
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", 0))
        self.port = self.s.getsockname()[1]
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        while True:
            try:
                data, peer = self.s.recvfrom(65535)
            except OSError:
                return
            _, comm, tag, rid, _, _, binds = S.parse_message(data)
            self.got.append((tag, comm, [b[0] for b in binds]))
            if self.drop:
                self.drop -= 1
                continue
            comm = comm.decode()
            if comm not in (self.community, self.write) or (tag == S.SET and comm != self.write):
                continue
            out, err = [], 0
            for i, (oid, t, b) in enumerate(binds):
                if tag == S.GET:
                    v = self.mib.get(oid)
                    out.append((oid, enc(*v) if v else S.tlv(S.NO_OBJECT, b"")))
                elif tag == S.GETNEXT:
                    nxt = sorted((k for k in self.mib if okey(k) > okey(oid)), key=okey)
                    out.append((nxt[0], enc(*self.mib[nxt[0]])) if nxt else (oid, S.tlv(S.END_OF_MIB, b"")))
                elif tag == S.SET:
                    if oid not in self.mib:
                        err = 17
                    else:
                        self.mib[oid] = (S.INT, S.value(t, b))
                        self.sets.append((oid, S.value(t, b)))
                    out.append((oid, S.tlv(t, b)))
            vb = b"".join(S.tlv(S.SEQ, S.enc_oid(o) + v) for o, v in out)
            pdu = S.tlv(S.RESPONSE, S.enc_int(rid) + S.enc_int(err) + S.enc_int(1 if err else 0) + S.tlv(S.SEQ, vb))
            self.s.sendto(S.tlv(S.SEQ, S.enc_int(1) + S.tlv(S.OCTETS, comm.encode()) + pdu), peer)

    def close(self):
        self.s.close()


class SnmpTest(unittest.TestCase):
    def setUp(self):
        self.a = FakeAgent(sm_mib())

    def tearDown(self):
        self.a.close()

    def agent(self, community="Canopy", **kw):
        return S.Snmp("127.0.0.1", community, port=self.a.port, timeout=kw.pop("timeout", 0.5), **kw)

    def test_ber_matches_a_known_get(self):
        # the classic GetRequest for sysDescr.0, community "public", request id 1
        want = bytes.fromhex("302602010104067075626c6963a019020101020100020100300e300c06082b060102010101000500")
        self.assertEqual(S.message("public", S.GET, 1, [("1.3.6.1.2.1.1.1.0", None)]), want)
        self.assertEqual(S.dec_oid(S.enc_oid("1.3.6.1.4.1.161.19.3.2.2.117.0")[2:]), "1.3.6.1.4.1.161.19.3.2.2.117.0")
        self.assertEqual(S.value(S.INT, S.enc_int(-63)[2:]), -63)
        self.assertEqual(S.value(S.INT, S.enc_int(128)[2:]), 128)
        with self.assertRaises(ValueError):
            S.enc_oid("1")
        with self.assertRaises(S.SnmpError):
            S.parse_message(b"\x30\x05\x02\x01")

    def test_get_getnext_walk_set(self):
        r = self.agent().get([SM + "21.0", SM + "1.0", "1.3.6.1.9.9.0"])
        self.assertEqual((r[SM + "21.0"], S.text(r[SM + "1.0"]), r["1.3.6.1.9.9.0"]), (-63, "REGISTERED", None))
        self.assertEqual(self.agent().getnext("1.3.6.1.2.1.1.1.0")[0], "1.3.6.1.2.1.1.2.0")
        masks = self.agent().walk("1.3.6.1.2.1.4.20.1.3")
        self.assertEqual(masks, [("1.3.6.1.2.1.4.20.1.3.127.0.0.1", "255.0.0.0"), ("1.3.6.1.2.1.4.20.1.3.169.254.1.1", "255.255.0.0")])
        self.assertEqual(S.Snmp("127.0.0.1", "Private", port=self.a.port).set_int(BOX + "2.2.0", 27), 27)
        self.assertEqual(self.agent().get([BOX + "2.2.0"])[BOX + "2.2.0"], 27)
        with self.assertRaises(S.SnmpTimeout):   # SET with the read community: agents stay silent
            self.agent(timeout=0.2, retries=0).set_int(BOX + "2.2.0", 1)
        with self.assertRaises(S.SnmpError):
            S.Snmp("127.0.0.1", "Private", port=self.a.port).set_int("1.3.6.1.9.9.0", 1)   # notWritable

    def test_wrong_community_times_out_and_retries(self):
        t0 = time.monotonic()
        with self.assertRaises(S.SnmpTimeout):
            self.agent("public", timeout=0.2, retries=1).get([SM + "1.0"])
        self.assertGreaterEqual(time.monotonic() - t0, 0.35)
        self.a.drop = 1   # the first try is lost: the retry answers
        self.assertEqual(self.agent(timeout=0.3, retries=1).get([SM + "21.0"])[SM + "21.0"], -63)

    def test_value_helpers(self):
        self.assertEqual((S.number(b"-63.5"), S.number(b"-63 dBm"), S.number(-71), S.number(b"n/a"), S.number(None)),
                         (-63.5, -63.0, -71.0, None, None))
        self.assertEqual((S.mac(bytes.fromhex("0a003e112233")), S.mac(b"0A-00-3E"), S.text(b"\x01\x02")),
                         ("0a:00:3e:11:22:33", "0a-00-3e", None))


class AlignMathTest(unittest.TestCase):
    def test_peak_hold_best_and_trend(self):
        a = Align()
        a.add(0.0, rx=-70)
        a.add(0.2, rx=-60)
        a.add(0.4, rx=-66)
        s = a.snapshot(0.4)
        self.assertEqual((s["rx"], s["peak"], s["best"]), (-66, -60, -60))   # the peak holds
        a.add(0.2 + PEAK_HOLD + 0.1, rx=-68)
        s = a.snapshot(3.5)
        self.assertEqual((s["peak"], s["best"]), (-68, -60))   # held 3 s, then it follows; best stays
        a.add(3.7, state="no_answer")
        s = a.snapshot(3.7)
        self.assertEqual((s["rx"], s["misses"], s["samples"], s["trend"]), (None, 1, 5, [-70, -60, -66, -68]))
        for i in range(400):
            a.add(4 + i, rx=-50)
        self.assertEqual(len(a.snapshot(500)["trend"]), 150)
        a.reset()
        self.assertEqual(a.snapshot(1)["best"], None)

    def test_bar_and_tone(self):
        self.assertEqual((bar_pct(None), bar_pct(-100), bar_pct(-95), bar_pct(-70), bar_pct(-45), bar_pct(-30)), (0, 0, 0, 50, 100, 100))
        self.assertEqual((tone_hz(None), tone_hz(-95), tone_hz(-45)), (None, 300, 1800))
        self.assertLess(tone_hz(-80), tone_hz(-60))


class LinksTest(Base):
    known = {"links": ("Links", False)}
    elevated = True

    def loader(self, mid):
        self.agent = FakeAgent(sm_mib())
        self.arp = os.path.join(self.d.name, "arp")
        with open(self.arp, "w") as f:
            f.write("IP address       HW type     Flags       HW address            Mask     Device\n"
                    "192.0.2.5      0x1         0x2         0a:00:3e:11:22:33     *        eth0\n"
                    "10.77.0.9        0x1         0x2         aa:bb:cc:dd:ee:ff     *        ap0\n")
        self.backups = os.path.join(self.d.name, "srv", "cambium")
        os.makedirs(os.path.dirname(self.backups))
        self.asked = []

        def factory(host, community, timeout=1.0, retries=1):
            self.asked.append(host)
            return S.Snmp("127.0.0.1", community, port=self.agent.port, timeout=min(timeout, 0.5), retries=retries)

        self.m = L.Links(snmp_factory=factory, paths={
            "arp": self.arp, "route": os.path.join(self.d.name, "none"), "carrier": os.path.join(self.d.name, "none"),
            "backups": (self.backups,)}, **self.addon())
        return self.m

    def addon(self):
        return {}   # the jbweb-private add-on's tests pass its factory here

    def reply(self, line):
        self.ctl_lines = getattr(self, "ctl_lines", []) + [line]
        return b"OK on 1800\n" if line == "linklocal on" else b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.app.is_elevated = lambda r: self.elevated
        self.mods.load()

    async def asyncTearDown(self):
        self.m._align_stop(None)
        await super().asyncTearDown()
        self.agent.close()

    async def save(self, body, elevated=True):
        self.elevated = elevated
        return await jcall(self.port, "POST", "/api/m/links/creds_save", body)

    async def creds(self):
        await self.save({"kind": "radio", "name": "Site PMP", "username": "admin", "password": "pw-Hunter2",
                         "community": "Canopy", "write_community": "Private"})

    def secrets_absent(self, text):
        for s in ("pw-Hunter2", "Private", "s3cret", "Canopy"):
            self.assertNotIn(s, text)

    async def test_creds_need_a_fresh_login_and_never_come_back(self):
        st, j = await self.save({"kind": "radio", "name": "Site PMP", "password": "pw-Hunter2"}, elevated=False)
        self.assertEqual(st, 403)
        self.assertFalse(os.path.exists(os.path.join(self.d.name, "links-creds.json")))
        st, _, _ = await call(self.port, "POST", "/api/m/links/creds_save", {"kind": "radio", "name": "x"}, csrf=None)
        self.assertEqual(st, 403)   # CSRF
        await self.creds()
        path = os.path.join(self.d.name, "links-creds.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path) as f:
            self.assertEqual(json.load(f)["radios"]["Site PMP"]["write_community"], "Private")
        st, j = await jcall(self.port, "POST", "/api/m/links/creds_get", {})
        self.assertEqual(st, 200)
        self.secrets_absent(json.dumps(j))
        r = j["radios"][0]
        self.assertEqual((r["name"], r["username"], r["password_set"], r["community_set"], r["write_set"]), ("Site PMP", "admin", True, True, True))
        # blank keeps the stored secret; clear_write drops the write community
        await self.save({"kind": "radio", "name": "Site PMP", "password": "", "community": "", "clear_write": True})
        with open(path) as f:
            r = json.load(f)["radios"]["Site PMP"]
        self.assertEqual((r["password"], r["community"], "write_community" in r), ("pw-Hunter2", "Canopy", False))
        for bad in ({"kind": "radio", "name": "bad/name"}, {"kind": "radio", "name": "a", "password": "x\n"},
                    {"kind": "nope"},
                    {"kind": "radio", "name": "a", "snmp": "v1"}):
            self.assertEqual((await self.save(bad))[0], 400, bad)
        st, j = await self.save({"kind": "radio", "name": "Site PMP", "delete": True})
        self.assertEqual((st, j["radios"]), (200, []))
        logs = json.dumps(self.store.log_get())
        self.secrets_absent(logs)
        self.assertIn("radio credentials 'Site PMP' saved", logs)

    async def test_links_public_has_no_cn_keys(self):
        """Without the jbweb-private add-on: no cn setting, status key, credential entry or action, and a stray stored
        entry is neither shown nor lost."""
        if L.Addon.kinds:
            self.skipTest("jbweb-private is installed")
        path = os.path.join(self.d.name, "links-creds.json")
        with open(path, "w") as f:
            json.dump({"radios": {}, "stray": {"client_secret": "s3cret"}}, f)
        self.m.creds = self.m._load()
        await self.creds()
        st, j = await jcall(self.port, "POST", "/api/m/links/creds_get", {})
        self.assertEqual((st, set(j)), (200, {"radios"}))
        self.secrets_absent(json.dumps(j))
        self.assertEqual(set(self.m.status()), {"radios", "align"})
        self.assertEqual(set(L.Links.settings), {"align_hz"})
        self.assertEqual(set(self.m.actions()) & {"test_cn", "cn_data", "cn_refresh"}, set())
        st, j = await self.save({"kind": "nope"})
        self.assertEqual((st, j["err"]), (400, "kind must be radio"))
        with open(path) as f:
            self.assertEqual(json.load(f)["stray"], {"client_secret": "s3cret"})

    async def test_linklocal_switch(self):
        ll = {"linklocal on": b"OK on 1800\n", "linklocal off": b"OK off 0\n", "linklocal status": b"OK on 1234\n"}
        self.reply = lambda line: ll.get(line, b"OK\n")
        for body, want in (({"set": "on"}, {"on": True, "left_s": 1800}), ({"set": "off"}, {"on": False, "left_s": 0}),
                           ({}, {"on": True, "left_s": 1234})):
            self.assertEqual(await jcall(self.port, "POST", "/api/m/links/linklocal", body), (200, want), body)
        self.assertEqual((await jcall(self.port, "POST", "/api/m/links/linklocal", {"set": "up; reboot"}))[0], 400)
        ll["linklocal on"] = b"ERR RTNETLINK answers: Operation not permitted\n"
        st, j = await jcall(self.port, "POST", "/api/m/links/linklocal", {"set": "on"})
        self.assertEqual((st, j["err"]), (409, "RTNETLINK answers: Operation not permitted"))

    async def test_detect_and_read_the_radio(self):
        await self.creds()
        st, j = await jcall(self.port, "POST", "/api/m/links/detect", {"cred": "Site PMP"})
        self.assertEqual(st, 200)
        self.assertIn("linklocal on", self.ctl_lines)   # the 169.254 address first, through jumpboxd
        self.assertEqual(j["tried"], ["192.0.2.5", "169.254.1.1"])   # eth0's ARP, not ap0's; then the factory SM
        self.assertEqual(j["radios"][0], {"ip": "192.0.2.5", "name": "Tower3-SM7", "model": "5 GHz MU-MIMO OFDM - Subscriber Module",
                                          "firmware": "CANOPY 20.0.1 SM-DES", "mac": "0a:00:3e:11:22:33"})
        st, j = await jcall(self.port, "POST", "/api/m/links/radio_info", {"ip": "169.254.1.1", "cred": "Site PMP"})
        self.assertEqual(st, 200)
        self.assertEqual((j["role"], j["color_code"], j["ap_color_code"], j["color_codes_extra"], j["freq_mhz"], j["rx_dbm"]),
                         ("SM", 12, 12, [40], 5745.0, -63.0))
        self.assertEqual((j["addresses"], j["gateway"], j["registered_to"]),
                         ([{"ip": "169.254.1.1", "mask": "255.255.0.0"}], "169.254.0.1", "0a:00:3e:aa:bb:cc"))
        st, j = await jcall(self.port, "POST", "/api/m/links/radio_info", {"ip": "169.254.1.1; reboot", "cred": "Site PMP"})
        self.assertEqual(st, 400)
        st, j = await jcall(self.port, "POST", "/api/m/links/radio_info", {"ip": "169.254.1.1", "cred": "nope"})
        self.assertEqual(st, 409)
        self.agent.community = "other"   # a wrong community: no answer, said plainly
        st, j = await jcall(self.port, "POST", "/api/m/links/test_radio", {"ip": "169.254.1.1", "cred": "Site PMP"})
        self.assertEqual(st, 504)
        self.assertIn("community", j["err"])

    async def test_alignment_page_and_cardputer(self):
        await self.creds()
        st, j = await jcall(self.port, "POST", "/api/m/links/align_start", {"ip": "169.254.1.1", "cred": "Site PMP"})
        self.assertEqual((st, j["on"]), (200, True))
        await until(lambda: self.m.al.n >= 3)
        st, j = await jcall(self.port, "POST", "/api/m/links/align_get", {})
        self.assertEqual((j["rx"], j["snr_v"], j["snr_h"], j["state"], j["peak"], j["best"], j["bar"]), (-63.0, 28.0, 26.0, "registered", -63.0, -63.0, 64))
        self.assertEqual(self.m.screen_line("status"), "OK on -630 28 26 -630 -630 registered 0")
        self.assertEqual(self.m.screen_line("beep 1").split()[-1], "1")
        self.assertTrue(self.m.screen_line("nonsense").startswith("ERR"))
        self.agent.mib[SM + "21.0"] = (S.INT, -58)
        await until(lambda: self.m.al.best == -58)
        self.assertEqual(self.m.screen_line("watch").split()[2], "-580")
        self.assertEqual(self.m.screen_line("stop").split()[:2], ["OK", "off"])
        self.assertIsNone(self.m.al_thread)
        self.assertEqual(self.m.screen_line("start").split()[:2], ["OK", "on"])   # the Cardputer: the last radio read
        self.m._align_stop(None)
        # the auth socket routes "align ..." here (the Cardputer's jbweb ctl channel)
        from jbweb.auth import Auth
        a = Auth(self.app, self.store, self.cfg)
        self.assertEqual(a.handle("align status"), "ERR links off")
        a.align_handler = self.m.screen_line
        self.assertTrue(a.handle("align status").startswith("OK off "))

    async def test_alignment_stops_when_nobody_watches(self):
        await self.creds()
        old = L.IDLE_STOP
        L.IDLE_STOP = 0.3
        try:
            await jcall(self.port, "POST", "/api/m/links/align_start", {"ip": "169.254.1.1", "cred": "Site PMP"})
            await until(lambda: self.m.al_thread is None, timeout=5)
            self.assertIn("nobody watching", self.m.align_get(watch=False)["why"])
        finally:
            L.IDLE_STOP = old
        self.assertEqual(L.Links().screen_line("start"), "ERR no radio yet: find one on the Links page first")

    async def test_color_code_preview_apply_backup_readback_log(self):
        await self.creds()
        body = {"ip": "169.254.1.1", "cred": "Site PMP"}
        for bad in (255, -1, "27", True, 2.5):
            st, j = await jcall(self.port, "POST", "/api/m/links/cc_preview", dict(body, new=bad))
            self.assertEqual(st, 400, bad)
        st, j = await jcall(self.port, "POST", "/api/m/links/cc_preview", dict(body, new=27))
        self.assertEqual(st, 200)
        self.assertEqual(j["summary"], "Color code 12 → 27 on SM Tower3-SM7: the SM will re-register (and may reboot)")
        self.assertTrue(j["writable"] and j["changes"])
        self.assertIn("AP with color code 12", j["warnings"][0])
        st, j = await jcall(self.port, "POST", "/api/m/links/cc_preview", dict(body, new=40))
        self.assertEqual(j["warnings"], [])   # 40 is in its list already: it still finds the AP
        self.assertEqual(self.agent.sets, [])   # a preview writes nothing
        # apply: a fresh login, the current value the preview showed, then backup -> set -> read back -> reboot-if-required
        self.elevated = False
        st, j = await jcall(self.port, "POST", "/api/m/links/cc_apply", dict(body, new=27, current=12))
        self.assertEqual(st, 403)
        self.elevated = True
        st, j = await jcall(self.port, "POST", "/api/m/links/cc_apply", dict(body, new=27, current=11))
        self.assertEqual(st, 409)   # it changed since the preview
        self.assertEqual(self.agent.sets, [])
        st, j = await jcall(self.port, "POST", "/api/m/links/cc_apply", dict(body, new=27, current=12))
        self.assertEqual(st, 200, j)
        self.assertEqual((j["old"], j["new"], j["readback"], j["rebooted"]), (12, 27, 27, True))
        self.assertEqual(self.agent.sets, [(BOX + "2.2.0", 27), ("1.3.6.1.4.1.161.19.3.3.3.4.0", 1)])
        with open(os.path.join(self.backups, j["backup"])) as f:
            doc = json.load(f)
        self.assertEqual((doc["kind"], doc["oids"][BOX + "2.2.0"], doc["mac"]), ("cambium-snmp-config", 12, "0a:00:3e:11:22:33"))
        logs = json.dumps(self.store.log_get())
        self.assertIn("color code 12 -> 27 on SM Tower3-SM7", logs)
        self.assertIn(j["backup"], logs)
        self.secrets_absent(logs)
        # no write community: refused before anything is sent
        await self.save({"kind": "radio", "name": "Site PMP", "clear_write": True})
        self.agent.sets.clear()
        st, j = await jcall(self.port, "POST", "/api/m/links/cc_apply", dict(body, new=30, current=27))
        self.assertEqual(st, 409)
        self.assertIn("write", j["err"])
        self.assertEqual(self.agent.sets, [])


if __name__ == "__main__":
    unittest.main()

"""Firewall page: the fw status adapter (jbweb/fwstatus.py) on jumpboxd's replies, /api/firewall's shape, the unban and
FTP-over-Tailscale actions with CSRF, the header shield, and the alert thresholds."""
import unittest

from jbweb import fwstatus
from jbweb.firewall import (FAIL_WINDOW, Firewall, addresses, badge, blocked_view, connection_of, lease_names, neighbours,
                             uploads)
from tests.test_backups import IP_JSON, ModuleBase, make_hash
from tests.test_modules import call, jcall

RULES = ("wifi/ssh/tcp/22/limited/0,wifi/mdns/udp/5353/open/0,eth/ssh/tcp/22/limited/0,eth/sftp/tcp/2222/limited/0,"
         "eth/ftp/tcp/21/{ftp}/{left},eth/ftp-data/tcp/50000-50009/{ftp}/{left},hotspot/ssh/tcp/22/limited/0,"
         "hotspot/sftp/tcp/2222/limited/0,hotspot/jbweb/tcp/8780/open/0,hotspot/jbweb-tls/tcp/8443/open/0,"
         "hotspot/usbip/tcp/3240/{usbip}/0,hotspot/ftp/tcp/21/{ftp}/{left},hotspot/ftp-data/tcp/50000-50009/{ftp}/{left},"
         "hotspot/dhcp/udp/67/open/0,hotspot/dns/udp/53/open/0,hotspot/dns/tcp/53/open/0,hotspot/mdns/udp/5353/open/0,"
         "tailscale/ssh/tcp/22/limited/0,tailscale/sftp/tcp/2222/limited/0,tailscale/usbip/tcp/3240/{usbip}/0,"
         "tailscale/ftp/tcp/21/{ts}/{tsleft},tailscale/ftp-data/tcp/50000-50009/{ts}/{tsleft},other/ssh/tcp/22/limited/0")
ZONES = "wifi/wlan0,eth/eth0+eth0.*,hotspot/ap0,tailscale/tailscale0,other/*"


def reply(guard=1, armed=0, ftp=0, ts=0, usbip=0, banned="-", bans=None, fails="-", events="-", drops="wifi/12,eth/130,hotspot/0,tailscale/0,other/0"):
    """A fw status reply as jumpbox 0.3.6's fw_status_format writes it."""
    rules = RULES.format(ftp="timed" if ftp else "closed", left=ftp, usbip="open" if usbip else "closed",
                         ts="timed" if ftp and ts else "closed", tsleft=ftp if ftp and ts else 0)
    nb = bans if bans is not None else (0 if banned == "-" else banned.count(",") + 1)
    return ("guard=%d armed=%d reverted=0 ftp=%d ftp_tailscale=%d usbip=%d zones=%s rules=%s drops=%s bans=%d banned=%s fails=%s events=%s"
            % (guard, armed, ftp, ts, usbip, ZONES, rules, drops, nb, banned, fails, events))


def chips(fw, zone):
    z = next(z for z in fw["zones"] if z["id"] == zone)
    return [(s["name"], s["state"], s["left_s"]) for s in z["services"]]


class AdapterTest(unittest.TestCase):
    def test_protected_with_ftp_open_and_a_ban(self):
        fw = fwstatus.parse(True, reply(ftp=1320, banned="10.20.4.91/660", fails="10.20.4.91/9/22/40,10.20.4.7/1/2222/3000",
                                        events="40/ban/eth/tcp/10.20.4.91/22,90/drop/wifi/udp/198.51.100.3/137"))
        self.assertEqual((fw["guard"], fw["reason"], fw["ftp_left"], fw["ftp_tailscale"], fw["usbip"]), (True, None, 1320, False, False))
        self.assertEqual([z["id"] for z in fw["zones"]], ["eth", "hotspot", "tailscale", "wifi", "other"])
        self.assertEqual(chips(fw, "eth"), [("SSH", "limited", None), ("Backup SFTP", "limited", None), ("FTP", "timed", 1320)])
        self.assertEqual(chips(fw, "hotspot"), [("SSH", "limited", None), ("Backup SFTP", "limited", None), ("Web", "open", None),
                                                ("USB/IP", "closed", None), ("FTP", "timed", 1320)])   # dns/dhcp/mdns: details only
        self.assertEqual(chips(fw, "tailscale"), [("SSH", "limited", None), ("Backup SFTP", "limited", None),
                                                  ("USB/IP", "closed", None), ("FTP", "off", None)])   # not allowed: off here
        self.assertEqual(chips(fw, "wifi"), [("SSH", "limited", None)])
        eth = fw["zones"][0]
        self.assertEqual((eth["name"], eth["patterns"], eth["blocked"]), ("Ethernet + VLANs", ["eth0", "eth0.*"], 130))
        self.assertEqual(fw["zones"][-1]["patterns"], [])   # other: anything else
        self.assertEqual(len(fw["rules"]), 23)
        self.assertEqual(fw["rules"][5], {"zone": "eth", "service": "ftp-data", "proto": "tcp", "ports": "50000-50009",
                                          "state": "timed", "left_s": 1320})
        self.assertEqual(fw["blocked_total"], 142)
        self.assertEqual(fw["bans"], [{"addr": "10.20.4.91", "left_s": 660, "zone": "eth", "zone_name": "Ethernet + VLANs",
                                       "why": "over 6 SSH tries a minute, 9 failed logins"}])
        self.assertEqual(fw["fails"][1], {"addr": "10.20.4.7", "count": 1, "service": "Backup SFTP", "age_s": 3000})
        self.assertEqual(fw["events"][1], {"age_s": 90, "kind": "drop", "zone": "wifi", "proto": "udp", "src": "198.51.100.3", "dport": 137})
        self.assertEqual(badge(fw), "temp")

    def test_quiet_tailscale_allowed_and_usbip_shared(self):
        fw = fwstatus.parse(True, reply())
        self.assertEqual((fw["bans"], fw["fails"], fw["events"], badge(fw)), ([], [], [], "ok"))
        self.assertEqual(chips(fw, "eth")[2], ("FTP", "closed", None))
        fw = fwstatus.parse(True, reply(ftp=600, ts=1, usbip=1))
        self.assertEqual(chips(fw, "tailscale")[2:], [("USB/IP", "timed", None), ("FTP", "timed", 600)])
        fw = fwstatus.parse(True, reply(ts=1, usbip=1))
        self.assertEqual(chips(fw, "tailscale")[3], ("FTP", "closed", None))   # allowed, but FTP itself is closed
        self.assertEqual(badge(fw), "temp")   # USB/IP open while shared

    def test_armed(self):
        fw = fwstatus.parse(True, reply(armed=272, ftp=600))
        self.assertEqual((fw["armed_s"], fw["reverted"], badge(fw)), (272, 0, "armed"))
        self.assertEqual(fwstatus.parse(True, "guard=1")["armed_s"], 0)   # a jumpboxd without it: never armed
        fw = fwstatus.parse(True, "guard=0 armed=0 reverted=1")
        self.assertEqual((fw["reverted"], badge(fw)), (1, "off"))
        self.assertIn("wasn't confirmed in time", fw["reason"])

    def test_guard_not_loaded(self):
        fw = fwstatus.parse(True, reply(guard=0))
        self.assertEqual((fw["guard"], fw["reason"], badge(fw)), (False, "the firewall guard is not loaded", "off"))
        fw = fwstatus.parse(False, "expected status|open|close|allow-ftp-tailscale")   # an older jumpboxd
        self.assertEqual((fw["guard"], fw["reason"], fw["zones"], badge(fw)),
                         (False, "expected status|open|close|allow-ftp-tailscale", [], "off"))
        self.assertEqual(badge(None), "unknown")

    def test_unreadable_and_unknown_keys(self):
        for bad in ("", "nonsense", "guard=1 rules=eth/ssh/tcp/22/maybe/0 zones=eth/eth0", "guard=1 zones=eth/eth0 drops=eth/x",
                    "guard=1 banned=10.0.0.1", "guard=1 zones=eth/eth0 rules=eth/ssh/tcp/22"):
            with self.assertRaises(fwstatus.BadFw, msg=bad):
                fwstatus.parse(True, bad)
        fw = fwstatus.parse(True, reply() + " later=1 more=a/b")   # a newer jumpboxd's extra keys are ignored
        self.assertTrue(fw["guard"])
        fw = fwstatus.parse(True, "guard=1 banned=fd7a:115c::5/30,10.0.0.1/-1 bans=2")   # IPv6 holds ':' not '/'
        self.assertEqual([(b["addr"], b["left_s"]) for b in fw["bans"]], [("fd7a:115c::5", 30), ("10.0.0.1", None)])
        self.assertEqual((fw["bans"][0]["zone"], fw["blocked_total"]), (None, None))

    def test_switches_cambium_and_peers(self):
        """A switch is a key jbweb knows (SWITCH_LABELS), in jumpboxd's order: Cambium with its label, words and the
        radios heard. An unknown foo=1 is not a switch. An older jumpboxd, or none: no switches."""
        fw = fwstatus.parse(True, reply().replace("other/ssh/tcp/22/limited/0", "other/ssh/tcp/22/limited/0,eth/cambium-snmp/udp/162/open/0")
                            + " foo=1 acme=0 blocked=- cambium=1 cpeers=169.254.1.1/1750,10.20.0.9/30")
        self.assertEqual([(s["id"], s["on"], s["label"]) for s in fw["switches"]], [("cambium", True, "Cambium")])
        cb = fw["switches"][0]
        self.assertIn(("Cambium SNMP", "open", None), chips(fw, "eth"))
        self.assertEqual(cb["peers"], [{"addr": "169.254.1.1", "left_s": 1750}, {"addr": "10.20.0.9", "left_s": 30}])
        self.assertIn("UDP 162", cb["allowed"])
        self.assertIn("PMP 450", cb["risk"])
        self.assertEqual(fwstatus.parse(True, reply() + " cambium=0 cpeers=-")["switches"][0]["on"], False)
        self.assertEqual(fwstatus.parse(True, reply())["switches"], [])
        self.assertEqual(fwstatus.parse(False, "ERR")["switches"], [])

    def test_keep_custom_safe_blocked(self):
        """jumpbox 0.3.9's keys: the baseline, custom rules, safe mode, grouped drops (a switch's peers named)."""
        fw = fwstatus.parse(True, reply() + " cambium=1 cpeers=198.51.100.15/1700,fe80::5/30 keep=hotspot/ssh/tcp/22,hotspot/jbweb/tcp/8780"
                            " custom=3/allow/wifi/udp/56415/198.51.100.15,4/deny/eth/tcp/23/- safe=600"
                            " blocked=wifi/udp/198.51.100.15/56415/9/300/4,eth/tcp/10.20.0.7/23/1/80/80,wifi/-/10.0.0.1/0/1/5/5")
        self.assertEqual(fw["keep"][1], {"zone": "hotspot", "zone_name": "Hotspot", "service": "Web", "proto": "tcp", "ports": "8780"})
        self.assertEqual(fw["custom"], [
            {"id": 3, "action": "allow", "zone": "wifi", "zone_name": "Wi-Fi", "proto": "udp", "ports": "56415",
             "src": "198.51.100.15", "service": None},
            {"id": 4, "action": "deny", "zone": "eth", "zone_name": "Ethernet + VLANs", "proto": "tcp", "ports": "23", "src": None,
             "service": "Telnet"}])
        self.assertEqual(fw["safe_s"], 600)
        self.assertEqual(fw["blocked"][0], {"zone": "wifi", "zone_name": "Wi-Fi", "proto": "udp", "src": "198.51.100.15",
                                            "dport": 56415, "count": 9, "first_s": 300, "last_s": 4, "service": None})
        self.assertEqual(fw["blocked"][2]["proto"], None)
        self.assertEqual((fwstatus.port_name(1900), fwstatus.port_name(137), fwstatus.port_name(41641),
                          fwstatus.port_name(5353), fwstatus.port_name(68), fwstatus.port_name(22), fwstatus.port_name(4)),
                         ("SSDP", "NetBIOS", "Tailscale", "mDNS", "DHCP", "SSH", None))
        # a jumpboxd before 0.3.9
        old = fwstatus.parse(True, reply())
        self.assertEqual((old["switches"], old["keep"], old["custom"], old["blocked"], old["safe_s"]), ([], [], [], [], 0))
        with self.assertRaises(fwstatus.BadFw):
            fwstatus.parse(True, reply() + " custom=1/maybe/eth/tcp/1/-")
        # names: a lease's hostname, else "<switch> peer"; newest first
        bv = blocked_view(fw, {"10.20.0.7": "plc-7"}, 1000)
        self.assertEqual([(b["src"], b["name"], b["last_ts"]) for b in bv],
                         [("198.51.100.15", "Cambium peer", 996), ("10.0.0.1", None, 995), ("10.20.0.7", "plc-7", 920)])

    def test_connection_mapping(self):
        ips = addresses(IP_JSON)
        c = connection_of(("10.77.0.1", 8780), "10.77.0.5", ips)
        self.assertEqual(c, {"zone": "hotspot", "name": "Hotspot", "addr": "10.77.0.5", "via": "hotspot 8780 10.77.0.5"})
        self.assertEqual(connection_of(("::ffff:10.20.0.250", 8443), "10.20.0.7", ips)["via"], "eth 8443 10.20.0.7")   # a VLAN
        self.assertEqual(connection_of(("198.51.100.24", 8780), "198.51.100.10", ips)["name"], "Wi-Fi")
        ts = connection_of(("127.0.0.1", 8780), "100.64.0.9", ips, forwarded=True)   # tailscale serve
        self.assertEqual((ts["zone"], ts["name"], ts["addr"], ts["via"]), ("tailscale", "Tailscale", "100.64.0.9", None))
        lo = connection_of(("127.0.0.1", 8780), "127.0.0.1", ips)
        self.assertEqual((lo["zone"], lo["name"], lo["via"]), (None, "this device", None))
        self.assertEqual(connection_of(("10.78.0.1", 8780), "10.78.0.20", dict(ips, pan0=["10.78.0.1"]))["zone"], "bluetooth")
        self.assertEqual(connection_of(("10.9.0.1", 8780), "10.9.0.2", dict(ips, usb0=["10.9.0.1"]))["zone"], "other")
        self.assertEqual(connection_of(("10.250.0.1", 8780), "x", ips)["zone"], None)   # no interface has it
        self.assertEqual(connection_of(None, "x", ips)["via"], None)
        by_ip, by_mac = lease_names(["1764320000 aa:bb:cc:00:11:22 10.77.0.5 pixel-7 01:aa\n1764320000 aa:bb:cc:00:11:33 10.77.0.6 * *\n"])
        self.assertEqual((by_ip, by_mac), ({"10.77.0.5": "pixel-7"}, {"aa:bb:cc:00:11:22": "pixel-7"}))
        self.assertEqual(neighbours('[{"dst": "10.77.0.9", "dev": "ap0", "lladdr": "AA:BB:CC:00:11:22", "state": ["REACHABLE"]},'
                                    ' {"dst": "10.77.0.3", "state": ["FAILED"]}]'), {"10.77.0.9": "aa:bb:cc:00:11:22"})
        self.assertEqual(neighbours("nope"), {})

    def test_phone_zone(self):
        """jumpbox's phone zone: cp0's Bluetooth tethering (bnep*), and wlan0 while it is on the phone's hotspot (wifi/-)."""
        self.assertEqual(connection_of(("10.80.0.2", 8780), "10.80.0.1", {"bnep0": ["10.80.0.2"]})["zone"], "phone")
        z = "wifi/-,eth/eth0+eth0.*,hotspot/ap0,tailscale/tailscale0,bluetooth/pan0,phone/bnep*+wlan0,other/*"
        fw = fwstatus.parse(True, "guard=1 zones=%s rules=phone/jbweb/tcp/8780/open/0 drops=phone/2" % z)
        zones = {x["id"]: x for x in fw["zones"]}
        self.assertEqual((zones["wifi"]["patterns"], zones["phone"]["patterns"], zones["phone"]["blocked"]), ([], ["bnep*", "wlan0"], 2))
        self.assertEqual((zones["phone"]["name"], [s["name"] for s in zones["phone"]["services"]]), ("Phone", ["Web"]))
        self.assertLess([x["id"] for x in fw["zones"]].index("phone"), [x["id"] for x in fw["zones"]].index("other"))
        pats = {x["id"]: x["patterns"] for x in fw["zones"] if x["patterns"]}   # as Firewall keeps them
        self.assertEqual(connection_of(("192.0.2.20", 8780), "192.0.2.1", {"wlan0": ["192.0.2.20"]}, pats)["zone"], "phone")

    def test_helpers(self):
        self.assertEqual(addresses(IP_JSON)["eth0.20"], ["10.20.0.250"])
        self.assertEqual(addresses("not json"), {})
        up = uploads(["2026-11-28 09:12:00 upload /hilltop.cfg (20480 bytes) by 10.20.4.5", "2026-11-28 09:13:00 login x"])
        self.assertEqual([u["text"] for u in up], ["Backup received over FTP: hilltop.cfg from 10.20.4.5"])


class ApiTest(ModuleBase):
    fw_reply = None

    def reply(self, line):
        if line == "fw status":
            return ("OK " + (self.fw_reply or reply())).encode() + b"\n"
        if line.startswith("fw unban"):
            return b"ERR expected fw unban <IPv4|IPv6 address>\n" if self.no_unban else b"OK\n"
        if self.refuse and line.startswith(("fw unallow", "fw deny", "fw cambium")):
            return self.refuse.encode() + b"\n"
        return b"OK\n"

    async def asyncSetUp(self):
        self.no_unban, self.refuse = False, None
        await super().asyncSetUp()
        self.t = 1764320000.0
        self.fw = Firewall(self.app, self.mods, now=lambda: self.t, addrs=lambda: IP_JSON)
        self.sent = []
        self.fw.hub.alert = lambda rule, text, **k: self.sent.append((rule, text)) or True

    async def test_shape(self):
        make_hash("radio-pass-1", self.hash)
        await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.fw_reply = reply(ftp=1800, banned="10.20.4.91/660", fails="10.20.4.91/9/22/40", events="40/ban/eth/tcp/10.20.4.91/22")
        with open(self.flog, "a") as f:
            f.write("2026-11-28 10:40:00 upload /hilltop.cfg (20480 bytes) by 10.20.0.7\n")
        st, j = await jcall(self.port, "GET", "/api/firewall")
        self.assertEqual(st, 200)
        self.assertEqual(set(j), {"service", "badge", "guard", "reason", "armed_s", "reverted", "ftp_left", "ftp_tailscale", "usbip", "zones", "rules",
                                  "blocked_total", "bans_total", "bans", "fails", "events", "ftp", "recent", "switches",
                                  "keep", "custom", "safe_s", "blocked", "you"})
        self.assertEqual(j["you"], {"zone": None, "name": "this device", "addr": "127.0.0.1", "via": None})
        self.assertEqual((j["service"], j["badge"], j["guard"], j["blocked_total"]), ("up", "temp", True, 142))
        eth = j["zones"][0]
        self.assertEqual((eth["ifaces"], eth["addr"]), (["eth0", "eth0.20", "eth0.30"], "192.0.2.250"))
        self.assertEqual((j["zones"][2]["ifaces"], j["zones"][2]["addr"]), (["tailscale0"], "100.64.0.2"))
        self.assertEqual(j["zones"][4]["ifaces"], [])
        self.assertEqual(j["ftp"], {"module": True, "tailscale": False, "on": True, "minutes": 30, "password_set": True, "left_s": 1800})
        texts = [r["text"] for r in j["recent"]]
        self.assertIn("Failed SSH login from 10.20.4.91 (9×)", texts)
        self.assertIn("Blocked 10.20.4.91 on Ethernet + VLANs for guessing (port 22)", texts)
        self.assertIn("Backup received over FTP: hilltop.cfg from 10.20.0.7", texts)
        self.assertTrue(any(t.startswith("FTP on for 30 min") for t in texts), texts)
        self.assertEqual(self.app.fw_badge, "temp")
        st, s = await jcall(self.port, "GET", "/api/status")
        self.assertEqual(s["fw"], "temp")
        self.assertEqual(s["you"]["name"], "this device")   # the header's via pill

    async def test_jumpboxd_down_and_guard_off(self):
        self.fw_reply = reply(guard=0)
        st, j = await jcall(self.port, "GET", "/api/firewall")
        self.assertEqual((st, j["guard"], j["badge"], j["reason"]), (200, False, "off", "the firewall guard is not loaded"))
        self.fake.reply = None   # silent: Ctl times out
        st, j = await jcall(self.port, "GET", "/api/firewall")
        self.assertEqual((st, j["service"], j["badge"], j["reason"], j["zones"]), (200, "down", "unknown", "jumpboxd is not running", []))

    async def test_unban_and_tailscale_actions_with_csrf(self):
        for path, body in (("/api/firewall/unban", {"addr": "10.20.4.91"}), ("/api/firewall/ftp_tailscale", {"on": True})):
            st, _, _ = await call(self.port, "POST", path, body, csrf=None)
            self.assertEqual(st, 403, path)
        self.assertEqual([l for l in self.lines() if l != "fw status"], [])
        for bad in ({"addr": "10.20.4.91; reboot"}, {"addr": "x"}, {"addr": 5}, {}):
            st, j = await jcall(self.port, "POST", "/api/firewall/unban", bad)
            self.assertEqual((st, j["err"]), (400, "bad address"))
        st, j = await jcall(self.port, "POST", "/api/firewall/unban", {"addr": "10.20.4.91"})
        self.assertEqual((st, j), (200, {"ok": True}))
        self.no_unban = True   # jumpboxd refuses: its reason is shown
        st, j = await jcall(self.port, "POST", "/api/firewall/unban", {"addr": "fd7a::5"})
        self.assertEqual((st, j["err"]), (409, "expected fw unban <IPv4|IPv6 address>"))
        st, j = await jcall(self.port, "POST", "/api/firewall/ftp_tailscale", {"on": "yes"})
        self.assertEqual(st, 400)
        st, j = await jcall(self.port, "POST", "/api/firewall/ftp_tailscale", {"on": True})
        self.assertEqual(st, 200)
        self.assertEqual(self.mod.get_settings()["ftp_tailscale"], True)   # the Backup server's setting, in step
        self.assertEqual([l for l in self.lines() if l != "fw status"],
                         ["fw unban 10.20.4.91", "fw unban fd7a::5", "fw allow-ftp-tailscale 1"])
        acts = [r["text"] for r in self.store.log_get(kind="action")]
        self.assertIn("firewall unban 10.20.4.91: ok", acts)
        self.assertIn("Unblocked 10.20.4.91 (by 127.0.0.1)", [r["text"] for r in self.store.log_get(kind="firewall")])

    async def test_custom_rules_switch_and_own_connection(self):
        """Allow this / Remove / a switch: validated here, sent with the requester's own connection (via) where
        they could block something, and jumpboxd's refusal (it would cut that connection off) shown as it is."""
        self.fw.connection = lambda req: {"zone": "hotspot", "name": "Hotspot", "addr": "10.77.0.5", "via": "hotspot 8780 10.77.0.5"}
        for path, body in (("/api/firewall/rule", {"action": "allow", "zone": "wifi", "proto": "udp", "port": 56415}),
                           ("/api/firewall/unallow", {"id": 1}), ("/api/firewall/switch/cambium", {"on": False})):
            st, _, _ = await call(self.port, "POST", path, body, csrf=None)
            self.assertEqual(st, 403, path)
        for bad in ({"action": "open", "zone": "wifi", "proto": "udp", "port": 1}, {"action": "allow", "zone": "ap0", "proto": "udp", "port": 1},
                    {"action": "allow", "zone": "wifi", "proto": "icmp", "port": 1}, {"action": "allow", "zone": "wifi", "proto": "udp", "port": 0},
                    {"action": "allow", "zone": "wifi", "proto": "udp", "port": "22"}, {"action": "allow", "zone": "wifi", "proto": "udp", "port": True},
                    {"action": "allow", "zone": "wifi", "proto": "udp", "port": 1, "src": "10.0.0.1; reboot"}, []):
            st, j = await jcall(self.port, "POST", "/api/firewall/rule", bad)
            self.assertEqual(st, 400, bad)
        for bad in ({"id": "1"}, {"id": 0}, {"id": True}, {}):
            self.assertEqual((await jcall(self.port, "POST", "/api/firewall/unallow", bad))[0], 400, bad)
        self.assertEqual((await jcall(self.port, "POST", "/api/firewall/switch/cambium", {"on": "no"}))[0], 400)
        st, j = await jcall(self.port, "POST", "/api/firewall/rule",
                            {"action": "allow", "zone": "wifi", "proto": "udp", "port": 56415, "src": "198.51.100.15", "try": True})
        self.assertEqual((st, j), (200, {"ok": True}))
        await jcall(self.port, "POST", "/api/firewall/rule", {"action": "deny", "zone": "eth", "proto": "tcp", "port": 23})
        await jcall(self.port, "POST", "/api/firewall/unallow", {"id": 3})
        await jcall(self.port, "POST", "/api/firewall/switch/cambium", {"on": True})
        self.assertEqual([l for l in self.lines() if l != "fw status"],
                         ["fw allow wifi udp 56415 198.51.100.15 try", "fw deny eth tcp 23 via hotspot 8780 10.77.0.5",
                          "fw unallow 3 via hotspot 8780 10.77.0.5", "fw cambium all via hotspot 8780 10.77.0.5"])
        self.refuse = "ERR This would cut off your own connection via the hotspot (10.77.0.5, port 8780) - use another route first"
        st, j = await jcall(self.port, "POST", "/api/firewall/unallow", {"id": 7})
        self.assertEqual((st, j["err"]), (409, self.refuse[4:]))
        self.assertIn("Custom rule: allow udp 56415 on wifi from 198.51.100.15 (by 127.0.0.1)",
                      [r["text"] for r in self.store.log_get(kind="firewall")])
        # tailscale serve (or the device itself): no guard rule touches that path, so no via
        self.fw.connection = lambda req: {"zone": "tailscale", "name": "Tailscale", "addr": "100.64.0.9", "via": None}
        self.refuse = None
        await jcall(self.port, "POST", "/api/firewall/switch/cambium", {"on": False})
        self.assertEqual(self.lines()[-1], "fw cambium off")

    async def test_cambium_switch(self):
        """The Cambium switch: CSRF, a bool only, sent with the requester's own connection, logged."""
        self.fw.connection = lambda req: {"zone": "hotspot", "name": "Hotspot", "addr": "10.77.0.5", "via": "hotspot 8780 10.77.0.5"}
        st, _, _ = await call(self.port, "POST", "/api/firewall/cambium", {"on": False}, csrf=None)
        self.assertEqual(st, 403)
        self.assertEqual((await jcall(self.port, "POST", "/api/firewall/cambium", {"on": "off"}))[0], 400)
        st, j = await jcall(self.port, "POST", "/api/firewall/cambium", {"on": False, "try": True})
        self.assertEqual((st, j), (200, {"ok": True}))
        self.assertEqual(self.lines()[-1], "fw cambium off via hotspot 8780 10.77.0.5 try")
        self.assertIn("Cambium traffic limited to the port matrix (by 127.0.0.1)", [r["text"] for r in self.store.log_get(kind="firewall")])
        await jcall(self.port, "POST", "/api/firewall/cambium", {"on": True})   # the old name of switch/cambium
        self.assertEqual(self.lines()[-1], "fw cambium all via hotspot 8780 10.77.0.5")

    async def test_switch_routes_only_for_known_switches(self):
        """POST /api/firewall/switch/<id>: Cambium's; never one jbweb does not know, even when jumpboxd sends the key."""
        self.fw_reply = reply() + " acme=1 cambium=1 cpeers=-"
        st, j = await jcall(self.port, "GET", "/api/firewall")
        self.assertEqual([(s["id"], s["label"], s["on"]) for s in j["switches"]], [("cambium", "Cambium", True)])
        self.assertEqual((await jcall(self.port, "POST", "/api/firewall/switch/acme", {"on": False}))[0], 404)
        st, j = await jcall(self.port, "POST", "/api/firewall/switch/cambium", {"on": False})
        self.assertEqual((st, j, self.lines()[-1]), (200, {"ok": True}, "fw cambium off"))

    async def test_armed_confirm_shield_and_live_strip(self):
        from jbweb.system import System
        System(self.app, self.mods)
        self.fw_reply = reply(armed=272)
        st, j = await jcall(self.port, "GET", "/api/firewall")
        self.assertEqual((j["armed_s"], j["badge"]), (272, "armed"))
        st, j = await jcall(self.port, "GET", "/api/live")
        self.assertEqual(j["live"][0], {"id": "firewall", "title": "Firewall change pending", "href": "#firewall",
                                        "detail": "undoes itself in 4:32 unless you confirm"})
        st, _, _ = await call(self.port, "POST", "/api/firewall/confirm", {}, csrf=None)
        self.assertEqual(st, 403)
        self.assertNotIn("fw confirm", self.lines())
        self.fw_reply = reply()
        st, j = await jcall(self.port, "POST", "/api/firewall/confirm", {})
        self.assertEqual((st, j), (200, {"ok": True}))
        self.assertIn("fw confirm", self.lines())
        self.assertEqual(self.app.fw_badge, "ok")
        self.assertIn("firewall confirm: ok", [r["text"] for r in self.store.log_get(kind="action")])
        st, j = await jcall(self.port, "GET", "/api/live")
        self.assertEqual([x["id"] for x in j["live"]], [])

    async def test_tick_sends_tailscale_again_after_a_reboot(self):
        self.store.set("mod.backups.s.ftp_tailscale", True)
        await self.loop_run(self.fw.tick)
        self.assertIn("fw allow-ftp-tailscale 1", self.lines())
        n = len(self.lines())
        self.fw_reply = reply(ts=1)
        await self.loop_run(self.fw.tick)
        self.assertEqual(self.lines()[n:], ["fw status"])

    async def test_tick_reopens_ftp_after_a_jumpbox_restart(self):
        make_hash("radio-pass-1", self.hash)
        await jcall(self.port, "POST", "/api/m/backups/ftp_start", {})
        self.now += 10 * 60 + 5                     # 19 min 55 s left on jbweb's clock; jumpboxd forgot (ftp=0)
        await self.loop_run(self.fw.tick)
        self.assertIn("fw open ftp 20", self.lines())
        n = len(self.lines())
        self.fw_reply = reply(ftp=1195)             # open again: nothing more to send
        await self.loop_run(self.fw.tick)
        self.assertEqual(self.lines()[n:], ["fw status"])
        import types
        self.mods.live["usbip"] = (types.SimpleNamespace(shared={"1-1.2": {}}), None, [])   # a share still runs here
        try:
            await self.loop_run(self.fw.tick)
            self.assertEqual(self.lines()[n + 1:], ["fw status", "fw open usbip"])
        finally:
            del self.mods.live["usbip"]

    async def loop_run(self, fn):
        import asyncio
        return await asyncio.get_running_loop().run_in_executor(None, fn)

    def test_alert_thresholds(self):
        fw = lambda fails, banned="-": fwstatus.parse(True, reply(fails=fails, banned=banned))
        self.fw.check(fw("10.0.0.9/4/22/10"))                      # 4 in the window: quiet
        self.assertEqual(self.sent, [])
        self.t += 30
        self.fw.check(fw("10.0.0.9/5/22/5"))                       # the 5th within 10 min
        self.assertEqual(self.sent, [("ssh.10.0.0.9", "5 failed SSH logins from 10.0.0.9 in the last 10 min")])
        self.sent.clear()
        self.fw.check(fw("10.0.0.8/40/22/%d" % (FAIL_WINDOW + 60)))   # many, but all older than the window
        self.assertEqual(self.sent, [])
        self.t += FAIL_WINDOW + 30
        self.fw.check(fw("10.0.0.8/43/22/20"))                     # 3 new ones in the window: quiet
        self.assertEqual(self.sent, [])
        self.t += 30
        self.fw.check(fw("10.0.0.8/45/22/5"))                      # 5 new ones within 10 min
        self.assertEqual([r for r, _ in self.sent], ["ssh.10.0.0.8"])
        self.sent.clear()
        self.fw.check(fw("10.0.0.8/2/22/5"))                       # jumpboxd forgot and counts again: no stale base
        self.assertEqual(self.sent, [])
        # bans: those there at the first read never alert, each new one does (per source, rate limited by alerts.py)
        self.fw.bans = None
        self.fw.check(fw("-", "10.0.0.1/300"))
        self.fw.check(fw("-", "10.0.0.1/270,10.0.0.2/900"))
        self.assertEqual(self.sent, [("ban.10.0.0.2", "Blocked 10.0.0.2 for guessing: over 6 SSH tries a minute")])

    async def test_rate_limited_per_source_through_hub_alert(self):
        from jbweb.alerts import Alerts
        Alerts(self.app, self.mods, now=lambda: self.t)
        del self.fw.hub.alert   # the real Hub.alert -> alerts.fire
        f = fwstatus.parse(True, reply(fails="10.0.0.9/6/22/5,10.0.0.10/7/22/5"))
        self.fw.check(f)
        self.t += 60
        self.fw.check(fwstatus.parse(True, reply(fails="10.0.0.9/12/22/5,10.0.0.10/7/22/5")))
        rules = [r["src"] for r in self.store.log_get(kind="alert")]
        self.assertEqual(sorted(rules), ["firewall.ssh.10.0.0.10", "firewall.ssh.10.0.0.9"])   # once each in 10 min

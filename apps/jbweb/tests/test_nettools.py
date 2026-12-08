"""Net tools: field checks (nothing reaches an argv unchecked), every parser on real-shaped outputs in
tests/fixtures/nettools, and the runner (one run at a time, stop, timeout, history) with fake tools."""
import datetime
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from jbweb import nettools as nt
from jbweb.modules import ActionError
from jbweb.modules.nettools import NetTools
from jbweb.store import Store

FX = os.path.join(os.path.dirname(__file__), "fixtures", "nettools")


def fx(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return f.read()


class Checks(unittest.TestCase):
    def test_subnet(self):
        self.assertEqual(nt.subnet({"subnet": "192.0.2.7/255.255.255.0"}), "192.0.2.0/24")
        self.assertEqual(nt.subnet({"subnet": "10.1.0.0/255.255.0.0"}), "10.1.0.0/16")
        self.assertEqual(nt.dotted("192.0.2.0/24"), "192.0.2.0/255.255.255.0")
        for bad in ("10.0.0.0/8", "10.0.0.0/255.0.0.0", "192.0.2.0/24", "192.0.2.0/0.0.0.255", "192.0.2.0/0.255.0.255",
                    "192.0.2.0", "-oX /etc/x", "192.0.2.0/255.255.255.0;reboot", "", "1.2.3/255.255.255.0", 7):
            with self.assertRaises(ValueError, msg=bad):
                nt.subnet({"subnet": bad})

    def test_host_url_ports(self):
        self.assertEqual(nt.host({"host": "example.com"}), "example.com")
        self.assertEqual(nt.host({"host": " 192.0.2.1 "}), "192.0.2.1")
        for bad in ("-oX", "-oX /etc/x", "a;b", "a b", "a$(id)", "999.1.1.1", "x" * 300, "", None, "exa_mple.com"):
            with self.assertRaises(ValueError, msg=bad):
                nt.host({"host": bad})
        self.assertEqual(nt.ports({"ports": "22,80,8000-8100"}), "22,80,8000-8100")
        for bad in ("0", "70000", "80-22", "22;80", "-p1", "22, 80", "a"):
            with self.assertRaises(ValueError, msg=bad):
                nt.ports({"ports": bad})
        self.assertEqual(nt.url({"url": "https://example.com:8443/x"})[1:], ("example.com", 8443))
        for bad in ("ftp://x", "http://", "-Ihttp://x", "http://user:pw@x/", "http://a b/", "file:///etc/passwd", "http://x:99999/"):
            with self.assertRaises(ValueError, msg=bad):
                nt.url({"url": bad})

    def test_plan_argv(self):
        args, steps = nt.plan("find", {"subnet": "192.0.2.0/255.255.255.0"}, "/t/out.xml")
        self.assertEqual(args, {"subnet": "192.0.2.0/255.255.255.0"})
        self.assertEqual(steps, [["nmap", "-T4", "--max-retries", "2", "--stats-every", "5s", "-sn", "-oX", "/t/out.xml", "192.0.2.0/24"]])
        _, steps = nt.plan("ports", {"target": "nas.lan", "profile": "custom", "ports": "22,80", "versions": True}, "/t/o")
        self.assertEqual(steps[0][-7:], ["-sT", "-p", "22,80", "-sV", "-oX", "/t/o", "nas.lan"])
        args, _ = nt.plan("ports", {"target": "192.0.2.0/255.255.255.0", "profile": "all"}, "/t/o")
        self.assertEqual(nt.timeout("ports", args), 900)
        self.assertEqual(nt.timeout("find", {}), 120)
        _, steps = nt.plan("dns", {"name": "203.0.113.8", "type": "PTR", "server": "203.0.113.1"}, "/t/o")
        self.assertEqual(steps[0][-3:], ["@203.0.113.1", "-x", "203.0.113.8"])
        _, steps = nt.plan("web", {"url": "http://192.0.2.1/"}, "/t/o")
        self.assertEqual(steps[0][-1], "http://192.0.2.1/")
        self.assertEqual(steps[1][-7:-3], ["-p", "80", "--script", "http-title,http-headers,http-methods"])
        _, steps = nt.plan("sweep", {"subnet": "10.1.0.0/255.255.0.0"}, "/t/o")
        self.assertEqual(steps, [["fping", "-a", "-q", "-r", "1", "-g", "10.1.0.0/16"]])
        bad = [("ports", {"target": "-oX /etc/x", "profile": "quick"}), ("ports", {"target": "x", "profile": "fast"}),
               ("ports", {"target": "x", "profile": "custom", "ports": "-oX"}), ("ports", {"target": "x", "profile": "quick", "versions": 1}),
               ("tls", {"host": "x", "port": 0}), ("tls", {"host": "x;id"}), ("dns", {"name": "x", "type": "ANY"}),
               ("dns", {"name": "x", "server": "-p 53"}), ("dns", {"name": "example.com", "type": "PTR"}),
               ("whois", {"query": "--help"}), ("mtr", {"host": "203.0.113.1 -c 9999"}), ("netbios", {"subnet": "10.0.0.0/8"}),
               ("rm", {})]
        for tool, b in bad:
            with self.assertRaises(ValueError, msg=(tool, b)):
                nt.plan(tool, b, "/t/o")

    def test_addr_subnets(self):
        self.assertEqual(nt.addr_subnets(fx("ip-addr.json")), [
            {"iface": "wlan0", "addr": "192.0.2.24", "subnet": "192.0.2.0/255.255.255.0"},
            {"iface": "ap0", "addr": "10.77.0.1", "subnet": "10.77.0.0/255.255.255.0"}])   # lo, down, /32 and /8 left out
        self.assertEqual(nt.addr_subnets("not json"), [])


class Parsers(unittest.TestCase):
    def test_find(self):
        r = nt.find_result(fx("nmap-sn.xml"), fx("ip-neigh.json"), os.path.join(FX, "nmap-mac-prefixes"))
        self.assertEqual((r["up"], r["total"], r["elapsed"]), (3, 256, 8.21))
        self.assertEqual(r["hosts"][0], {"ip": "192.0.2.1", "name": "router.lan", "mac": "a4:2b:b0:11:22:33",
                                         "vendor": "TP-Link Technologies", "latency_ms": 2.1})
        self.assertEqual(r["hosts"][1], {"ip": "192.0.2.24", "name": None, "mac": None, "vendor": None, "latency_ms": 0.1})
        self.assertEqual((r["hosts"][2]["vendor"], r["hosts"][2]["latency_ms"]), ("Synology Incorporated", 15.9))

    def test_ports(self):
        r = nt.ports_result(fx("nmap-st.xml"))
        self.assertEqual([h["ip"] for h in r["hosts"]], ["192.0.2.1", "192.0.2.2"])
        self.assertEqual([(p["port"], p["state"], p["service"]) for p in r["hosts"][0]["ports"]],
                         [(22, "open", "ssh"), (53, "open", "domain"), (443, "open", "https")])
        self.assertEqual(r["hosts"][1]["ports"][0]["state"], "closed")
        v = nt.ports_result(fx("nmap-sv.xml"))["hosts"][0]["ports"]
        self.assertEqual(v[0]["version"], "OpenSSH 9.2p1 Debian 2+deb12u3 protocol 2.0")
        self.assertEqual(v[1]["version"], "nginx 1.22.1")

    def test_tls(self):
        now = datetime.datetime(2026, 12, 3, tzinfo=datetime.timezone.utc)
        r = nt.tls_result(fx("nmap-ssl.xml"), now)
        c = r["cert"]
        self.assertEqual(c["cn"], "www.example.org")
        self.assertEqual(c["sans"], ["DNS:www.example.org", "DNS:example.com", "DNS:example.net"])
        self.assertIn("DigiCert Inc", c["issuer"])
        self.assertEqual((c["not_after"], c["days_left"], c["key"]), ("2026-12-20T23:59:59", 17, "ec 256"))
        self.assertEqual([(p["name"], p["grade"]) for p in r["protocols"]], [("TLSv1.2", "C"), ("TLSv1.3", "A")])
        self.assertEqual((r["least"], len(r["protocols"][0]["ciphers"])), ("C", 2))

    def test_web(self):
        r = nt.web_result(fx("curl-head.txt"), fx("nmap-http.xml"))
        self.assertEqual((r["status"], r["server"], r["title"]), (200, "lighttpd/1.4.69", "Router login"))
        self.assertEqual(r["methods"], ["GET", "HEAD", "POST", "OPTIONS"])
        self.assertEqual(r["present"], ["x-frame-options", "x-content-type-options"])
        self.assertIn("strict-transport-security", r["missing"])
        self.assertIsNone(nt.web_result("curl: (7) Failed to connect", None)["status"])

    def test_dig(self):
        r = nt.dig_result(fx("dig-mx.txt"))
        self.assertEqual(r["status"], "NOERROR")
        self.assertEqual(r["records"][0], {"name": "gmail.com.", "ttl": 3600, "class": "IN", "type": "MX", "data": "5 gmail-smtp-in.l.google.com."})
        self.assertEqual(nt.dig_result(fx("dig-nx.txt")), {"status": "NXDOMAIN", "records": []})
        self.assertEqual(nt.dig_result(fx("dig-txt.txt"))["records"][0]["data"], '"v=spf1 -all"')

    def test_whois(self):
        d = nt.whois_result(fx("whois-domain.txt"))
        self.assertEqual(d["registrar"], "RESERVED-Internet Assigned Numbers Authority")
        self.assertEqual((d["created"], d["expires"]), ("1995-08-14T04:00:00Z", "2027-08-13T04:00:00Z"))
        self.assertEqual(d["name_servers"], ["a.iana-servers.net", "b.iana-servers.net"])
        i = nt.whois_result(fx("whois-ip.txt"))
        self.assertEqual((i["netrange"], i["netname"], i["country"]), ("203.0.113.0 - 203.0.113.255", "GOGL", "US"))
        self.assertTrue(i["org"].startswith("Google LLC"))

    def test_mtr_fping_nbtscan(self):
        m = nt.mtr_result(fx("mtr.json"))
        self.assertEqual(m["dst"], "203.0.113.1")
        self.assertEqual([(h["hop"], h["host"], h["loss"], h["avg"]) for h in m["hops"]],
                         [(1, "192.0.2.1", 0.0, 2.4), (2, "???", 100.0, 0.0), (3, "203.0.113.1", 10.0, 15.0)])
        with self.assertRaises(ValueError):
            nt.mtr_result("mtr: unable to get raw sockets.")
        self.assertEqual(nt.fping_result(fx("fping.txt"), "192.0.2.0/24"),
                         {"alive": ["192.0.2.1", "192.0.2.24", "192.0.2.100"], "count": 3, "total": 254})
        self.assertEqual(nt.nbtscan_result(fx("nbtscan.txt"))["hosts"], [
            {"ip": "192.0.2.20", "name": "DESKTOP-7Q2K", "server": True, "user": None, "mac": "00:15:5d:01:02:03"},
            {"ip": "192.0.2.100", "name": "NAS", "server": True, "user": "NAS", "mac": "00:11:32:aa:bb:cc"},
            {"ip": "192.0.2.105", "name": None, "server": False, "user": None, "mac": None}])


# a stand-in for every tool: prints a line, honours SLOW (sleeps), and for nmap writes the fixture to -oX
FAKE = r"""
import os, shutil, sys, time
argv = sys.argv[1:]
print("Starting " + argv[0], flush=True)
if os.environ.get("SLOW"):
    for i in range(300):
        print("Stats: %d%% done" % i, flush=True)
        time.sleep(0.05)
if argv[0] == "nmap":
    shutil.copy(os.path.join(os.environ["FX"], "nmap-sn.xml"), argv[argv.index("-oX") + 1])
elif argv[0] == "dig":
    sys.stdout.write(open(os.path.join(os.environ["FX"], "dig-mx.txt")).read())
"""


class FakeHub:
    def __init__(self, store):
        self.store, self.events, self.logs = store, [], []

    def publish(self, e, d):
        self.events.append((e, d))

    def log(self, kind, text):
        self.logs.append(text)


class Runner(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.slow = False

        def popen(argv, **kw):
            kw["env"] = dict(kw["env"], FX=FX, **({"SLOW": "1"} if self.slow else {}))
            return subprocess.Popen([sys.executable, "-c", FAKE] + argv, **kw)

        def run(argv, **kw):
            return subprocess.CompletedProcess(argv, 0, fx("ip-neigh.json") if argv[2] == "neigh" else fx("ip-addr.json"), "")

        self.missing = set()
        self.m = NetTools(which=lambda b: None if b in self.missing else "/usr/bin/" + b, popen=popen, run=run,
                          prefixes=os.path.join(FX, "nmap-mac-prefixes"))
        self.hub = FakeHub(Store(os.path.join(self.d.name, "db")))
        self.m.start(self.hub)

    def tearDown(self):
        self.m.stop()
        self.wait()
        self.d.cleanup()

    def wait(self, t=10):
        end = time.time() + t
        while self.m.cur and time.time() < end:
            time.sleep(0.02)
        self.assertIsNone(self.m.cur)

    def test_run_parse_history(self):
        r = self.m.do_run({"tool": "find", "subnet": "192.0.2.0/255.255.255.0"}, "10.77.0.20")
        self.wait()
        last = self.m.runs[-1]
        self.assertEqual((last["id"], last["state"], last["who"]), (r["id"], "done", "10.77.0.20"))
        self.assertEqual(last["result"]["hosts"][0]["vendor"], "TP-Link Technologies")
        self.assertIn("Starting nmap", last["raw"])
        self.assertTrue(self.hub.events[-1][1]["end"])
        self.assertTrue(any("find by 10.77.0.20" in t for t in self.hub.logs))
        self.assertEqual(self.hub.store.get("mod.nettools.runs")[-1]["id"], r["id"])
        snap = self.m.snapshot()
        self.assertEqual(snap["history"][0]["tool"], "find")
        self.assertEqual(snap["subnets"][0]["subnet"], "192.0.2.0/255.255.255.0")
        self.assertTrue(snap["tools"]["mtr"]["installed"])

    def test_keeps_20(self):
        for _ in range(22):
            self.m.do_run({"tool": "dns", "name": "gmail.com", "type": "MX"}, "x")
            self.wait()
        self.assertEqual(len(self.m.runs), 20)
        self.assertEqual(self.m.runs[-1]["result"]["records"][0]["type"], "MX")

    def test_one_at_a_time_and_stop(self):
        self.slow = True
        self.m.do_run({"tool": "sweep", "subnet": "192.0.2.0/255.255.255.0"}, "a")
        with self.assertRaises(ActionError) as c:
            self.m.do_run({"tool": "dns", "name": "x.com"}, "b")
        self.assertEqual((c.exception.status, c.exception.err), (409, "a tool is running"))
        time.sleep(0.3)
        pid = self.m.proc.pid
        t0 = time.time()
        self.m.do_stop({}, "a")
        self.wait(5)
        self.assertLess(time.time() - t0, 4)
        self.assertEqual(self.m.runs[-1]["state"], "stopped")
        with self.assertRaises(ProcessLookupError):   # the whole group is gone
            os.killpg(pid, 0)
        progress = [e for e in self.hub.events if not e[1].get("end")]
        self.assertTrue(progress)
        self.assertLess(len(progress), 0.3 / 0.2 + 30)   # throttled, not one event per line
        with self.assertRaises(ActionError):
            self.m.do_stop({}, "a")

    def test_timeout(self):
        self.slow = True
        import jbweb.nettools as mod
        old = dict(mod.TIMEOUTS)
        mod.TIMEOUTS["sweep"] = 0.3
        try:
            self.m.do_run({"tool": "sweep", "subnet": "192.0.2.0/255.255.255.0"}, "a")
            self.wait(6)
        finally:
            mod.TIMEOUTS.update(old)
        self.assertEqual(self.m.runs[-1]["state"], "timeout")

    def test_not_installed_and_bad_fields(self):
        self.missing.add("nbtscan")
        with self.assertRaises(ActionError) as c:
            self.m.do_run({"tool": "netbios", "subnet": "192.0.2.0/255.255.255.0"}, "a")
        self.assertEqual(c.exception.err, "nbtscan not installed (sudo apt install nbtscan)")
        with self.assertRaises(ValueError):
            self.m.do_run({"tool": "find", "subnet": "10.0.0.0/8"}, "a")
        self.assertIsNone(self.m.cur)


if __name__ == "__main__":
    unittest.main()

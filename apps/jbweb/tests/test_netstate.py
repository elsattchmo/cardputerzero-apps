"""netstate: cp0's own Wi-Fi, Tailscale and internet from jumpboxd's "wifi"/"ts" replies (one source for every page)."""
import threading
import time
import unittest

from jbweb import netstate
from jbweb.ctl import CtlDown
from jbweb.netstate import Net, parse_ts, parse_wifi, words

WIFI = 'up "The Wifi" 77 idle "" "" "" "The Wifi" "" 77 73152'           # cp0's real replies (jumpbox 0.3.11)
TS = 'Running 100.64.0.2 example-tailnet.ts.net "" "" laptop 1 100.64.0.3'


class Ctl:
    def __init__(self, replies):
        self.replies, self.asked = replies, []

    def cmd(self, line):
        self.asked.append(line)
        r = self.replies.get(line)
        if r is None:
            raise CtlDown("down")
        return r


class ParseTest(unittest.TestCase):
    def test_words(self):
        self.assertEqual(words(r'up "a b" "" "x\"y\\z" 7'), ["up", "a b", "", 'x"y\\z', "7"])

    def test_wifi(self):
        self.assertEqual(parse_wifi(WIFI, "198.51.100.24"), {"state": "up", "ssid": "The Wifi", "addr": "198.51.100.24"})
        self.assertEqual(parse_wifi('off "" -1 idle "" "" ""', "198.51.100.24"), {"state": "off", "ssid": None, "addr": None})
        self.assertIsNone(parse_wifi("", None))

    def test_ts(self):
        self.assertEqual(parse_ts(TS), {"state": "connected", "addr": "100.64.0.2", "tailnet": "example-tailnet.ts.net"})
        self.assertEqual(parse_ts("Reachable" + TS[len("Running"):]), {"state": "connected", "addr": "100.64.0.2", "tailnet": "example-tailnet.ts.net"})
        for raw, st in (("Stopped", "stopped"), ("NeedsLogin", "login"), ("Starting", "starting"), ("missing", "missing"),
                        ("NoState", "unknown"), ("failed", "failed")):
            self.assertEqual(parse_ts(raw + ' 100.64.1.2 t "" ""'), {"state": st, "addr": None, "tailnet": None}, raw)


class NetTest(unittest.TestCase):
    def setUp(self):
        self.probes = []
        self.done = threading.Event()

        def probe():
            self.probes.append(1)
            self.done.set()
            return True
        self.net = Net(lambda: "198.51.100.24", probe)

    def test_status_and_internet_checked_in_the_background(self):
        ctl = Ctl({"wifi": (True, WIFI), "ts": (True, TS)})
        n = self.net.get(ctl)
        self.assertEqual(n["wifi"]["ssid"], "The Wifi")
        self.assertEqual(n["ts"]["state"], "connected")
        self.assertIsNone(n["internet"])          # checking: never blocks the request
        self.assertTrue(self.done.wait(2))
        for _ in range(200):                      # the probe thread stores its answer just after done.set()
            with self.net.lock:
                if not self.net.inet_busy:
                    break
            time.sleep(0.01)
        self.net.at = -1e9
        self.assertIs(self.net.get(ctl)["internet"], True)
        self.assertEqual(len(self.probes), 1)     # at most one check a minute
        self.net.get(ctl)
        self.assertEqual(ctl.asked, ["wifi", "ts", "wifi", "ts"])   # cached for CACHE_S

    def test_no_link_nothing_to_check(self):
        n = self.net.get(Ctl({"wifi": (True, 'off "" -1 idle "" "" ""'), "ts": (True, "Stopped")}))
        self.assertEqual(n, {"wifi": {"state": "off", "ssid": None, "addr": None},
                             "ts": {"state": "stopped", "addr": None, "tailnet": None}, "internet": None})
        self.assertEqual(self.probes, [])

    def test_ethernet_link_is_checked_too(self):
        self.net.get(Ctl({}), eth_up=True)
        self.assertTrue(self.done.wait(2))

    def test_jumpboxd_down_or_too_old(self):
        self.assertEqual(self.net.get(Ctl({})), {"wifi": None, "ts": None, "internet": None})
        self.net.at = -1e9
        self.assertEqual(self.net.get(Ctl({"wifi": (False, "unknown command"), "ts": (False, "x")})),
                         {"wifi": None, "ts": None, "internet": None})

    def test_reach(self):
        self.assertFalse(netstate.reach(("127.0.0.1", 1), 0.5))


if __name__ == "__main__":
    unittest.main()

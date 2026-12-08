import json
import os
import socket
import tempfile
import threading
import time
import unittest

from jbweb.modules import Module, Modules, Setting
from jbweb.modules.health import Health
from jbweb.modules.location import Location
from jbweb.store import Store
from tests.test_modules import Base, jcall
from tests.util import until

TPV = {"class": "TPV", "mode": 3, "lat": 51.5007291, "lon": -0.1246254, "time": "2026-11-26T10:00:00.000Z"}
SKY = {"class": "SKY", "satellites": [{"PRN": 1, "used": True}, {"PRN": 2, "used": False}, {"PRN": 3, "used": True}]}


def put(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)
    return p


class Pub:
    def __init__(self, store):
        self.store, self.events, self.app = store, [], type("A", (), {"sse": {1}})()

    def publish(self, ev, data):
        self.events.append((ev, data))


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.r = self.d.name
        self.store = Store(os.path.join(self.r, "db"))
        self.paths = {
            "battery": os.path.join(self.r, "bat"),
            "temp": put(self.r, "temp", "48500\n"),
            "cpufreq": put(self.r, "freq", "1000000\n"),
            "loadavg": put(self.r, "load", "0.52 0.40 0.30 1/100 999\n"),
            "meminfo": put(self.r, "mem", "MemTotal: 400000 kB\nMemAvailable: 100000 kB\n"),
            "mm_stat": put(self.r, "mm", "8388608 2097152 3145728 0 0 0 0 0\n"),
            "swaps": os.path.join(self.r, "nope"),
            "wireless": put(self.r, "wl", "Inter-| sta\n face | tus\n wlan0: 0000   60.  -52.  -256 0 0 0 0 0 0\n"),
            "uptime": put(self.r, "up", "1234.56 4000.0\n"),
        }
        put(self.r, "bat/capacity", "87\n")
        put(self.r, "bat/current_now", "-250000\n")
        put(self.r, "bat/time_to_empty_now", "7200\n")
        self.h = Health(self.paths)
        self.h.hub = Pub(self.store)

    def tearDown(self):
        self.d.cleanup()

    def test_reads_fake_sysfs_and_records_history(self):
        self.h.sample()
        s = self.h.status()
        self.assertEqual((s["battery_pct"], s["current_ma"], s["tte_min"]), (87, -250, 120))
        self.assertEqual((s["temp_c"], s["cpu_mhz"], s["load1"]), (48.5, 1000, 0.52))
        self.assertEqual((s["mem_pct"], s["zram_mb"], s["wifi_dbm"], s["uptime_s"]), (75, 3, -52, 1234.56))
        self.assertEqual([v for _, v in self.store.hist_get("temp_c", 0)], [48.5])
        self.h.sample()
        self.assertEqual(len(self.store.hist_get("temp_c", 0)), 2)
        self.assertEqual(self.h.hub.events[-1][0], "health")

    def test_unreadable_is_null_never_raises(self):
        for k in self.h.paths:
            self.h.paths[k] += "-gone"
        self.h.sample()
        s = self.h.status()
        self.assertTrue(all(s[k] is None for k in ("battery_pct", "temp_c", "mem_pct", "zram_mb", "wifi_dbm", "load1")))
        self.assertEqual(self.store.hist_get("temp_c", 0), [])
        put(self.r, "temp-gone", "garbage")
        self.h.sample()
        self.assertIsNone(self.h.status()["temp_c"])

    def test_swaps_fallback_is_status_only(self):
        os.remove(self.paths["mm_stat"])
        put(self.r, "nope", "Filename Type Size Used Priority\n/dev/zram0 partition 1000 512 100\n")
        self.h.sample()
        s = self.h.status()
        self.assertEqual((s["zram_mb"], s["swap_used_mb"]), (None, 0.5))
        self.assertEqual(self.store.hist_get("zram_mb", 0), [])

    def test_nan_inf_dropped(self):
        put(self.r, "temp", "nan")
        put(self.r, "freq", "inf")
        self.h.sample()
        s = self.h.status()
        self.assertEqual((s["temp_c"], s["cpu_mhz"]), (None, None))
        self.assertEqual(self.store.hist_get("temp_c", 0), [])
        json.dumps(s, allow_nan=False)
        self.assertEqual(len(self.store.hist_get("battery_pct", 0)), 1)  # the rest still recorded

    def test_start_registers_no_prune_job(self):
        calls = []
        self.h.start(type("H", (), {"store": self.store, "every": lambda s, f, fn, always=False: calls.append(always)})())
        self.assertEqual(calls, [True])

    def test_settings_typed_even_when_stored_as_legacy_strings(self):
        self.store.set("mod.health.s.interval", "60")
        self.assertEqual(self.h.get_settings()["interval"], 60)
        b = Setting("bool", True)
        self.assertIs(b.coerce("0"), False)
        self.assertIs(b.coerce(b.check(False)), False)

    def test_history_retention(self):
        self.assertEqual(set(self.h.history().values()), {7 * 86400})
        self.assertIn("temp_c", self.h.history())


class HealthRoute(Base):
    known = {"health": ("Health", False)}

    def loader(self, mid):
        return Health(self.paths)

    def reply(self, line):
        return b"OK\n"

    async def test_hist_route_and_interval(self):
        self.paths = {"temp": put(self.d.name, "t", "40000"), "battery": "/nonexistent"}
        self.mods.load()
        import asyncio
        await asyncio.sleep(0.3)
        st, b = await jcall(self.port, "GET", "/api/m/health/hist?series=temp_c&since=0")
        self.assertEqual(st, 200)
        self.assertEqual([p[1] for p in b["points"]], [40])
        st, _ = await jcall(self.port, "GET", "/api/m/health/hist?series=bogus")
        self.assertEqual(st, 400)
        st, _ = await jcall(self.port, "GET", "/api/m/health/hist?series=temp_c&since=x")
        self.assertEqual(st, 400)
        st, _ = await jcall(self.port, "POST", "/api/m/health/settings", {"interval": 5})
        self.assertEqual(st, 400)
        st, _ = await jcall(self.port, "POST", "/api/m/health/settings", {"interval": 60})
        self.assertEqual(st, 200)


class PruneTest(Base):
    known = {"health": ("Health", False), "stub": ("Stub", False)}

    def loader(self, mid):
        class Stub(Module):
            id = "stub"

            def history(self):
                return {"x": 10}
        return Stub()

    def reply(self, line):
        return b"OK\n"

    async def test_framework_prunes_with_health_off(self):
        import asyncio
        self.store.set("mod.health.enabled", False)
        now = time.time()
        self.store.hist_add("x", now - 100, 1.0)
        self.store.hist_add("x", now, 2.0)
        for i in range(3000):
            self.store.log("info", "me", "web", "y" * 200)
        self.mods.load()
        await asyncio.sleep(0.5)
        self.assertEqual([v for _, v in self.store.hist_get("x", 0)], [2.0])  # retention, health off

    async def test_framework_enforces_size_cap_with_health_off(self):
        import asyncio
        self.store.set("mod.health.enabled", False)
        for i in range(3000):
            self.store.log("info", "me", "web", "y" * 200)
        self.mods.max_bytes = 300_000
        self.mods.load()
        await until(lambda: os.path.getsize(self.store.path) <= 300_000)
        self.assertLess(len(self.store.log_get(limit=10**6)), 3000)


class FakeGpsd:
    def __init__(self, port=0, send=None):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen(2)
        self.port, self.got, self.send = self.srv.getsockname()[1], [], send
        self.conns = []
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(c)
            c.sendall(b'{"class":"VERSION","release":"3.25"}\n')
            self.got.append(c.recv(200))
            c.sendall(self.send or (json.dumps(TPV) + "\n" + json.dumps(SKY) + "\n").encode())

    def close(self):
        try:
            self.srv.shutdown(socket.SHUT_RDWR)  # wakes the accept() that would keep the port bound
        except OSError:
            pass
        self.srv.close()
        for c in self.conns:
            c.close()


def wait(fn, t=3):
    end = time.time() + t
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


class LocationTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.d.name, "db"))
        self.hub = Pub(self.store)
        self.srv = None
        self.mod = None

    def tearDown(self):
        if self.mod:
            self.mod.stop()
        if self.srv:
            self.srv.close()
        self.d.cleanup()

    def go(self, srv, **kw):
        self.srv = srv
        self.mod = Location(port=srv.port, backoff=(0.05, 0.2), **kw)
        self.mod.start(self.hub)
        return self.mod

    def test_parses_tpv_sky_and_osm_link(self):
        m = self.go(FakeGpsd())
        self.assertTrue(wait(lambda: m.status()["sats_seen"] == 3))
        s = m.status()
        self.assertEqual((s["fix"], s["sats_used"], s["gpsd"]), ("3D", 2, "connected"))
        self.assertEqual(s["osm"], "https://www.openstreetmap.org/?mlat=51.500729&mlon=-0.124625")
        self.assertIn(b"?WATCH", self.srv.got[0])
        self.assertIn(b'"enable":true', self.srv.got[0])
        self.assertEqual(self.hub.events[0][0], "location")  # first line publishes at once, then the dial limits

    def test_publish_follows_dial(self):
        m = self.go(FakeGpsd())
        wait(lambda: m.status()["sats_seen"] == 3)
        time.sleep(0.2)
        self.assertEqual(len(self.hub.events), 1)  # TPV published; SKY inside the 10 s dial

    def test_no_fix_has_no_position(self):
        tpv = dict(TPV, mode=1)
        m = self.go(FakeGpsd(send=(json.dumps(tpv) + "\n").encode()))
        self.assertTrue(wait(lambda: m.status()["fix"] == "none"))
        self.assertEqual((m.status()["lat"], m.status()["osm"]), (None, None))

    def test_unknown_before_any_data(self):
        m = Location(port=1)
        s = m.status()
        self.assertEqual((s["fix"], s["lat"], s["osm"], s["gpsd"], s["age_s"]), (None, None, None, "down", None))

    def test_reconnects_when_gpsd_restarts(self):
        srv = FakeGpsd()
        m = self.go(srv)
        self.assertTrue(wait(lambda: m.status()["fix"] == "3D"))
        port = srv.port
        srv.close()
        self.assertTrue(wait(lambda: m.status()["gpsd"] == "down"))
        self.srv = FakeGpsd(port, send=(json.dumps(dict(TPV, mode=2)) + "\n").encode())
        self.assertTrue(wait(lambda: m.status()["fix"] == "2D"))

    def test_down_nulls_fix_but_reports_age(self):
        srv = FakeGpsd()
        m = self.go(srv)
        self.assertTrue(wait(lambda: m.status()["fix"] == "3D"))
        self.assertIsNotNone(m.status()["age_s"])
        srv.close()
        self.assertTrue(wait(lambda: m.status()["gpsd"] == "down"))
        s = m.status()
        self.assertEqual((s["fix"], s["lat"], s["lon"], s["osm"]), (None, None, None, None))
        self.assertGreaterEqual(s["age_s"], 0)

    def test_no_publish_without_clients(self):
        self.hub.app.sse = set()
        m = self.go(FakeGpsd())
        self.assertTrue(wait(lambda: m.status()["sats_seen"] == 3))
        self.assertEqual(self.hub.events, [])

    def test_thread_survives_unexpected_error(self):
        srv = FakeGpsd()
        m = Location(port=srv.port, backoff=(0.05, 0.2))
        self.srv, self.mod = srv, m
        m._line = lambda raw: 1 / 0
        m.start(self.hub)
        self.assertTrue(wait(lambda: len(srv.got) >= 2))  # failed, backed off, tried again
        self.assertTrue(m.thread.is_alive())

    def test_refused_then_stop_joins(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        m = Location(port=port, backoff=(0.05, 0.2))
        m.start(self.hub)
        time.sleep(0.3)
        t0 = time.time()
        m.stop()
        self.assertFalse(m.thread.is_alive())
        self.assertLess(time.time() - t0, 2)

    def test_stop_while_blocked_on_read(self):
        m = self.go(FakeGpsd(send=b"{}\n"))
        self.assertTrue(wait(lambda: m.up))
        time.sleep(0.1)
        t0 = time.time()
        m.stop()
        self.assertFalse(m.thread.is_alive())
        self.assertLess(time.time() - t0, 2)

    def test_overlong_line_drops_connection(self):
        m = self.go(FakeGpsd(send=b"x" * 70000))
        self.assertTrue(wait(lambda: len(self.srv.got) >= 2))  # dropped, then reconnected
        self.assertIsNone(m.status()["lat"])


if __name__ == "__main__":
    unittest.main()

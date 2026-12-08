"""The Sub-GHz module over HTTP with a fake CC1101 and a fake root helper: one tool at a time, Cap power through the
helper (and RF_SW0 for 315 MHz), the sweep, the monitor with a recording and its replay, the range test, the transmit
guard's refusals and confirm, the CSV export, NFC without its overlay, the idle power-off, stopping, and CSRF."""
import time

from jbweb.modules.subghz import SubGHz
from tests.fake_cc1101 import FakeCC1101
from tests.test_modules import Base, call, jcall
from tests.util import until


class SubTest(Base):
    known = {"subghz": ("Sub-GHz", True)}

    def reply(self, line):
        return b"OK\n"

    def loader(self, mid):
        self.mod = SubGHz(open_spi=self.open_spi, root_verb=self.verb, exists=lambda p: p in self.devs,
                          sleep=lambda s: time.sleep(min(s, 0.001)))
        return self.mod

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.verbs, self.opened, self.devs, self.loud = [], [], {"/dev/spidev0.1"}, False
        self.chip = FakeCC1101(rssi=lambda hz: -50 if self.loud else (-60 if abs(hz - 433.92e6) < 60e3 else -100))
        self.mods.load()

    async def asyncTearDown(self):
        self.mod.stop_ev.set()
        await super().asyncTearDown()

    def open_spi(self, path, mode=0):
        self.opened.append((path, mode))
        return self.chip

    def verb(self, v):
        self.verbs.append(v)
        return 0, "ok"

    async def start(self, **body):
        return await jcall(self.port, "POST", "/api/m/subghz/start", body)

    async def data(self):
        return (await jcall(self.port, "GET", "/api/m/subghz/data"))[1]

    async def idle(self):
        await until(lambda: self.mod.tool is None, 5)

    async def test_sweep_marks_and_power(self):
        st, j = await self.start(tool="sweep", preset="433", step_khz=100, dwell_ms=1)
        self.assertEqual((st, j["tool"], j["chip"]), (200, "sweep", "CC1101 v0x14 on CE1"))
        self.assertEqual(self.verbs, ["cap-on"])
        await until(lambda: self.mod.data["stats"].sweeps >= 2, 5)
        d = await self.data()
        self.assertEqual(len(d["freqs"]), 18)
        hot = d["freqs"].index(433.95)
        self.assertEqual(d["peak"][hot], -60)
        self.assertEqual(max(d["peak"]), -60)
        self.assertEqual(len(d["quiet"]), 3)
        self.assertNotIn(hot, d["quiet"])
        st, j = await self.start(tool="monitor", freq_mhz=433.92)
        self.assertEqual((st, j["err"]), (409, "sweep is running: stop it first (one radio)"))
        self.assertEqual((await jcall(self.port, "POST", "/api/m/subghz/stop", {}))[0], 200)
        await self.idle()
        self.assertTrue(self.chip.closed)
        self.assertEqual(self.verbs, ["cap-on"])   # stays powered until idle_min or Power off
        await jcall(self.port, "POST", "/api/m/subghz/power_off", {})
        self.assertEqual(self.verbs, ["cap-on", "cap-off"])
        st, j = await self.start(tool="sweep", start_mhz=340, stop_mhz=400, step_khz=100)
        self.assertEqual(st, 400)
        self.assertIn("inside one CC1101 range", j["err"])

    async def test_no_chip_powers_off_again(self):
        self.devs = set()
        st, j = await self.start(tool="sweep", preset="868")
        self.assertEqual(st, 503)
        self.assertIn("no CC1101 answered", j["err"])
        self.assertEqual(self.verbs, ["cap-on", "cap-off"])
        self.chip.version = 0x00
        self.devs = {"/dev/spidev0.1", "/dev/spidev0.2"}
        st, _ = await self.start(tool="sweep", preset="868")
        self.assertEqual((st, self.opened), (503, [("/dev/spidev0.1", 0), ("/dev/spidev0.2", 0)]))

    async def test_315_switches_rf_sw0(self):
        await self.start(tool="monitor", freq_mhz=315.0)
        self.assertEqual(self.verbs, ["cap-on", "cap-sw0-low"])
        await jcall(self.port, "POST", "/api/m/subghz/stop", {})
        await self.idle()
        await self.start(tool="monitor", freq_mhz=433.92)
        self.assertEqual(self.verbs, ["cap-on", "cap-sw0-low", "cap-sw0-uart"])

    async def test_monitor_records_then_replay_and_csv(self):
        st, _ = await self.start(tool="monitor", freq_mhz=433.92, threshold_dbm=-55, record=True)   # the quiet floor there is -60
        self.assertEqual(st, 200)
        await until(lambda: len(self.mod.data["rssi"]) > 5, 5)
        self.loud = True
        self.chip.rx += b"\xF0" * 200
        time.sleep(0.1)
        self.loud = False
        await until(lambda: len(self.mod.data["bursts"]) == 1 or self.mod.err, 5)
        self.assertIsNone(self.mod.err)
        d = await self.data()
        b = d["bursts"][0]
        self.assertEqual((b["peak"], b["freq_mhz"]), (-50, 433.92))
        self.assertGreater(b["duration"], 0.05)
        self.assertEqual([r["id"] for r in d["recordings"]], [b["rec"]])
        self.assertNotIn("hex", d["recordings"][0])
        st, _, body = await call(self.port, "GET", "/api/m/subghz/bursts.csv")
        lines = body.decode().splitlines()
        self.assertEqual((st, lines[0]), (200, "start_utc,freq_mhz,duration_ms,peak_dbm,lqi,recording"))
        self.assertIn(",433.92,", lines[1])
        await jcall(self.port, "POST", "/api/m/subghz/stop", {})
        await self.idle()
        self.chip.sent.clear()
        st, j = await self.start(tool="tx", kind="replay", rec=b["rec"], dbm=0)
        self.assertEqual((st, j["err"]), (403, "confirm required"))
        st, _ = await self.start(tool="tx", kind="replay", rec=b["rec"], dbm=0, confirm=True)
        self.assertEqual(st, 200)
        await self.idle()
        self.assertIn(b"\xF0" * 20, bytes(self.chip.sent))
        self.assertEqual(self.chip.pa, [0x00, 0x60])   # OOK, 0 dBm at 433
        log = (await self.data())["txlog"]
        self.assertEqual((log[-1]["kind"], log[-1]["who"]), ("replay of your recording " + b["rec"], "127.0.0.1"))
        st, j = await self.start(tool="tx", kind="replay", rec="r1", confirm=True)
        self.assertEqual(st, 400)
        self.assertIn("your recordings come from the activity monitor", j["err"])

    async def test_transmit_guard(self):
        st, j = await self.start(tool="tx", kind="carrier", freq_mhz=915.0, dbm=0, seconds=2, confirm=True)
        self.assertEqual(st, 403)
        self.assertTrue(j["refused"])
        self.assertIn("915.000 MHz is not a transmit band in region AE", j["err"])
        st, j = await self.start(tool="tx", kind="carrier", freq_mhz=433.92, dbm=10, seconds=11, confirm=True)
        self.assertEqual((st, j["err"]), (403, "a transmit lasts at most 10 s"))
        st, j = await self.start(tool="tx", kind="carrier", freq_mhz=433.92, dbm=10, seconds=1)
        self.assertEqual((st, j["err"]), (403, "confirm required"))
        self.assertEqual(self.verbs, [])   # nothing powered for a refusal
        st, j = await jcall(self.port, "POST", "/api/m/subghz/tx_check", {"kind": "carrier", "freq_mhz": 868.3, "dbm": 10, "seconds": 5})
        self.assertEqual((st, j["band"], j["duty_left_s"]), (200, "868.0-868.6 MHz SRD, 25 mW, 1% duty", 36.0))
        st, _ = await self.start(tool="tx", kind="carrier", freq_mhz=433.92, dbm=10, seconds=0.2, confirm=True)
        self.assertEqual(st, 200)
        await self.idle()
        self.assertEqual(self.chip.pa, [0xC0])
        self.assertTrue(self.chip.sent and set(self.chip.sent) == {0xFF})
        log = (await self.data())["txlog"]
        self.assertEqual([(e["freq_hz"], e["dbm"], e["seconds"], e["kind"], e["who"]) for e in log],
                         [(433.92e6, 10, 0.2, "carrier", "127.0.0.1")])
        self.assertTrue(any("TX by 127.0.0.1: 433.920 MHz, 10 dBm, 0.2 s, carrier" in r["text"] for r in self.store.log_get()))
        self.assertEqual((await jcall(self.port, "POST", "/api/m/subghz/settings", {"region": "US"}))[0], 200)
        st, _ = await self.start(tool="tx", kind="packet", freq_mhz=915.0, dbm=0, seconds=0.2, confirm=True)
        self.assertEqual(st, 200)
        await self.idle()
        self.assertEqual(self.chip.pa, [0x8E])
        st, j = await self.start(tool="tx", kind="carrier", freq_mhz=433.92, dbm=0, seconds=1, confirm=True)
        self.assertEqual(st, 403)

    async def test_range_beacon_and_listen(self):
        st, j = await self.start(tool="range", mode="beacon", freq_mhz=433.92, dbm=0, count=3, interval_ms=100)
        self.assertEqual((st, j["err"]), (403, "confirm required"))
        st, _ = await self.start(tool="range", mode="beacon", freq_mhz=433.92, dbm=0, count=3, interval_ms=100, confirm=True)
        self.assertEqual(st, 200)
        await self.idle()
        sent = bytes(self.chip.sent)
        self.assertEqual(sent.count(b"\x0cRT\x01"), 3)
        st, _ = await self.start(tool="range", mode="listen", freq_mhz=433.92, link="4.8k-2fsk")
        self.assertEqual(st, 200)
        from jbweb import rflogic
        for seq in (0, 1, 3):
            self.chip.rx += bytes([12]) + rflogic.encode(seq, 7) + bytes([0xEC, 0x80 | 33])   # -84 dBm, LQI 33, CRC ok
            await until(lambda: len(self.mod.data["packets"]) == (seq if seq < 3 else 2) + 1, 5)
        d = await self.data()
        self.assertEqual(d["stats"], {"received": 3, "lost": 1, "loss_pct": 25.0, "first": 0, "last": 3, "session": 7})
        self.assertEqual((d["packets"][0]["rssi"], d["packets"][0]["lqi"]), (-84, 33))

    async def test_nfc_needs_the_overlay_and_csrf(self):
        st, j = await jcall(self.port, "POST", "/api/m/subghz/nfc_read", {})
        self.assertEqual(st, 503)
        self.assertIn("dtoverlay=spi0-spidev2-gpio22-overlay", j["err"])
        st, j = await jcall(self.port, "POST", "/api/m/subghz/nfc_write", {"kind": "text", "text": "hi"})
        self.assertEqual((st, j["err"]), (400, "confirm required"))
        for tok in (None, "wrong"):
            st, _ = await jcall(self.port, "POST", "/api/m/subghz/start", {"tool": "sweep", "preset": "433"}, csrf=tok)
            self.assertEqual(st, 403)
        self.assertEqual(self.verbs, [])

    async def test_idle_off_and_stop_on_disable(self):
        await self.start(tool="sweep", preset="433", dwell_ms=1)
        self.mod.idle_since = 0
        self.mod._idle_check()
        self.assertEqual(self.verbs, ["cap-on"])   # a tool is running: never idle
        await jcall(self.port, "POST", "/api/m/subghz/stop", {})
        await self.idle()
        self.mod.idle_since = 0
        self.mod._idle_check()
        self.assertEqual(self.verbs, ["cap-on", "cap-off"])
        await self.start(tool="sweep", preset="433", dwell_ms=1)
        self.mods.disable("subghz")   # the battery saver does this to a heavy module
        await until(lambda: self.verbs[-1] == "cap-off" and self.mod.tool is None, 5)

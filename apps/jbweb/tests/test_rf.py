"""Sub-GHz without hardware: the CC1101 driver on a fake spidev, sweep plans and channel marks, burst detection,
the decoders on synthetic pulse trains, the range-test packet and loss stats, the transmit guard, and the NFC codec."""
import unittest

from jbweb import cc1101 as cc, nfc, rfdecode as rd, rflogic as rl
from tests.fake_cc1101 import FakeCC1101

BAUD = 20000


def to_bits(pairs, baud=BAUD, lead=400):
    """(pulse us, gap us) pairs as raw samples at baud, MSB first, after `lead` us of silence."""
    us, bits = 1e6 / baud, [0] * round(lead * baud / 1e6)
    for p, g in pairs:
        bits += [1] * round(p / us) + [0] * round(g / us)
    bits += [0] * (-len(bits) % 8)
    return bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8))


def ev1527_pairs(code, t=300, rows=3):
    row = [(3 * t, t) if code >> (23 - i) & 1 else (t, 3 * t) for i in range(24)] + [(t, 31 * t)]
    return row * rows


def nexus_pairs(ident, ch, temp10, hum, batt=1, rows=3):
    v = ident << 28 | batt << 27 | (ch - 1) << 24 | (temp10 & 0xFFF) << 12 | 0xF << 8 | hum
    row = [(500, 2000 if v >> (35 - i) & 1 else 1000) for i in range(36)] + [(500, 4000)]
    return row * rows


def acurite_bytes(ident, temp10, hum, ch=3):
    raw = temp10 + 1000
    b = [ch << 6 | ident >> 8, ident & 0xFF, 0x44, hum, raw >> 7 & 0x0F, raw & 0x7F]
    return bytes(b + [sum(b) & 0xFF])


def acurite_pairs(b, rows=3):
    v = int.from_bytes(b, "big")
    row = [(600, 600)] * 4 + [(400, 200) if v >> (55 - i) & 1 else (200, 400) for i in range(56)]
    return row * rows


class Driver(unittest.TestCase):
    def setUp(self):
        self.f = FakeCC1101()
        self.r = cc.CC1101(self.f)

    def test_frequency_words(self):
        for mhz, want in ((433.92, (0x10, 0xB0, 0x71)), (868.3, (0x21, 0x65, 0x6A)), (915.0, (0x23, 0x31, 0x3B)),
                          (315.0, (0x0C, 0x1D, 0x8A))):
            self.r.set_freq(mhz * 1e6)
            self.assertEqual(tuple(self.f.regs[0x0D:0x10]), want, mhz)
            self.assertAlmostEqual(self.f.freq / 1e6, mhz, places=3)
        for bad in (299e6, 350e6, 470e6, 930e6):
            with self.assertRaises(ValueError):
                cc.freq_word(bad)

    def test_rates_bandwidth_deviation(self):
        self.assertEqual(cc.drate(4800), (7, 0x83))   # TI SmartRF: MDMCFG4 x7, MDMCFG3 0x83
        self.assertEqual(cc.drate(38400), (10, 0x83))
        self.assertEqual(cc.drate(1200), (5, 0x83))
        self.assertAlmostEqual(cc.drate_hz(*cc.drate(20000)), 20000, delta=20)
        self.assertEqual(cc.chanbw(100e3)[:2], (3, 0))   # 101.6 kHz
        self.assertEqual(round(cc.chanbw(1e6)[2]), 812500)
        self.assertEqual(cc.deviatn(20.6e3), 0x35)
        self.assertEqual(cc.deviatn(5.2e3), 0x15)

    def test_rssi_conversion(self):
        self.assertEqual(cc.rssi_dbm(0), -74)
        self.assertEqual(cc.rssi_dbm(20), -64)
        self.assertEqual(cc.rssi_dbm(236), -84)
        self.assertEqual(cc.rssi_dbm(0x80), -138)
        self.f.rssi = lambda hz: -91.5
        self.assertEqual(self.r.rssi(), -91.5)

    def test_patable_per_power_and_band(self):
        self.assertEqual(cc.pa(433.92e6, 10), (0xC0, 10))
        self.assertEqual(cc.pa(868.3e6, 0), (0x50, 0))
        self.assertEqual(cc.pa(915e6, 6), (0xCD, 5))   # the highest step not above the ask
        self.assertEqual(cc.pa(315e6, -12), (0x1C, -15))
        with self.assertRaises(ValueError):
            cc.pa(433.92e6, -40)
        self.r.configure(433.92e6, "ook", 20000, 203e3, dbm=10)
        self.assertEqual(self.f.pa, [0x00, 0xC0])   # OOK: 0 = off, 1 = on
        self.r.configure(868.3e6, "2fsk", 4800, 101e3, 25e3, packet={"sync": 0xD391}, dbm=0)
        self.assertEqual(self.f.pa, [0x50])
        self.r.configure(868.3e6, "2fsk", 4800, 101e3, 25e3)
        self.assertEqual(self.f.pa, [0x00])   # receive only: PA off

    def test_configure_registers_and_band_switch(self):
        self.r.configure(433.92e6, "ook", 20000, 203e3)
        g = self.f.regs
        self.assertEqual((g[cc.IOCFG2], g[cc.IOCFG0]), (0x2F, 0x2E))   # RF_SW1 low: 433 path; GDO0 high-Z
        self.assertEqual(g[cc.MDMCFG2], 0xB0)   # OOK, DC filter off, no sync: raw
        self.assertEqual((g[cc.PKTCTRL0], g[cc.PKTCTRL1]), (0x02, 0x00))   # infinite length
        self.assertEqual(g[cc.MCSM0], 0x18)
        self.assertEqual(self.f.strobes[0], cc.SIDLE)
        self.r.configure(868.3e6, "gfsk", 38400, 101e3, 20.6e3, packet={"sync": 0xD391})
        self.assertEqual(g[cc.IOCFG2], 0x6F)   # RF_SW1 high: 868/915 path
        self.assertEqual((g[cc.MDMCFG2], g[cc.SYNC1], g[cc.SYNC0]), (0x12, 0xD3, 0x91))
        self.assertEqual((g[cc.PKTCTRL0], g[cc.PKTCTRL1], g[cc.PKTLEN]), (0x05, 0x04, 61))
        self.assertEqual((g[cc.MDMCFG4] & 0x0F, g[cc.MDMCFG3], g[cc.DEVIATN]), (10, 0x83, 0x35))
        self.r.configure(315e6, "ook", 20000, 203e3)
        self.assertEqual(g[cc.IOCFG2], 0x6F)   # 315: SW1 high (SW0 low comes from the helper)
        self.assertEqual(cc.band(315e6), ("315", (0, 1)))
        self.assertEqual(cc.band(433.92e6), ("433", (1, 0)))
        self.assertEqual(cc.band(915e6), ("915", (1, 1)))

    def test_ident_and_fifos(self):
        self.assertEqual(self.r.ident(), (0x00, 0x14))
        self.assertTrue(self.r.present())
        self.f.version = 0xFF
        self.assertFalse(self.r.present())
        self.f.rx += b"\x01\x02\x03"
        self.assertEqual(self.r.rx_bytes(), (3, False))
        self.assertEqual(self.r.read_fifo(2), b"\x01\x02")
        self.r.write_fifo(b"\xAA" * 4)
        self.assertEqual(bytes(self.f.tx), b"\xAA" * 4)


class Sweep(unittest.TestCase):
    def test_plans(self):
        self.assertEqual(len(rl.plan_sweep(*rl.PRESETS["915"], 100e3)), 261)
        p = rl.plan_sweep(*rl.PRESETS["433"], 100e3)
        self.assertEqual((len(p), p[0], round(p[-1])), (18, 433.05e6, 434750000))
        self.assertEqual(len(rl.plan_sweep(*rl.PRESETS["868"], 25e3)), 81)
        for args in ((340e6, 390e6, 100e3), (430e6, 420e6, 100e3), (902e6, 928e6, 10e3), (433e6, 434e6, 1e3)):
            with self.assertRaises(ValueError):
                rl.plan_sweep(*args)

    def test_stats_and_quietest(self):
        st = rl.SweepStats(3)
        for vals in ((-90, -80, -100), (-70, -85, -100)):
            for i, v in enumerate(vals):
                st.add(i, v)
            st.done()
        self.assertEqual((st.cur, st.peak, st.sweeps), ([-70, -85, -100], [-70, -80, -100], 2))
        self.assertEqual(st.avg[2], -100)
        self.assertTrue(-90 < st.avg[0] < -70)
        avg = [-80, -100, -101, -99, -70, -95, -60, -60, -98]
        self.assertEqual(rl.quietest(avg, 3, spread=2), [2, 5, 8])   # 1 and 3 sit next to 2's dip
        self.assertEqual(rl.quietest(avg, 2, spread=0), [1, 2])


class BurstDetect(unittest.TestCase):
    def test_series(self):
        b = rl.Bursts(-70, hang=0.02, min_len=0.005)
        series = [(i * 0.005, -95) for i in range(10)] + [(0.05 + i * 0.005, -50 - i) for i in range(20)] + \
                 [(0.15 + i * 0.005, -95) for i in range(10)] + [(0.2, -60), (0.205, -95), (0.23, -95)] + \
                 [(0.3 + i * 0.005, -65) for i in range(5)] + [(0.33, -99), (0.36, -99)]
        out = [x for x in (b.feed(t, v) for t, v in series) if x]
        self.assertEqual(len(out), 2)   # the 0.2 s spike is shorter than min_len
        self.assertEqual((out[0]["start"], out[0]["peak"]), (0.05, -50))
        self.assertAlmostEqual(out[0]["duration"], 0.095, places=3)
        self.assertAlmostEqual(out[1]["start"], 0.3)


class Decoders(unittest.TestCase):
    def test_ev1527(self):
        bits = to_bits(ev1527_pairs(0xA5C3E9))
        got = rd.decode_ook(bits, BAUD)
        self.assertEqual(got, [{"proto": "ev1527", "model": "Fixed-code remote / contact", "id": "A5C3E",
                                "values": {"code": 9, "raw": "A5C3E9"}}])

    def test_nexus(self):
        got = rd.decode_ook(to_bits(nexus_pairs(0x5A, 2, 234, 56)), BAUD)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["proto"], got[0]["id"]), ("nexus", "5A"))
        self.assertEqual(got[0]["values"], {"channel": 2, "battery_ok": True, "temperature_C": 23.4, "humidity": 56})
        neg = rd.decode_ook(to_bits(nexus_pairs(0x11, 1, -52, 90, batt=0)), BAUD)[0]["values"]
        self.assertEqual((neg["temperature_C"], neg["battery_ok"]), (-5.2, False))

    def test_acurite_tower(self):
        b = acurite_bytes(0x1234, 215, 47)
        got = rd.decode_ook(to_bits(acurite_pairs(b)), BAUD)
        self.assertEqual(got, [{"proto": "acurite_tower", "model": "Acurite 592TXR temperature/humidity", "id": "1234",
                                "values": {"channel": "A", "battery_ok": True, "temperature_C": 21.5, "humidity": 47}}])
        bad = bytearray(b)
        bad[6] ^= 1
        self.assertEqual(rd.decode_ook(to_bits(acurite_pairs(bytes(bad))), BAUD), [])

    def test_noise_and_single_rows_decode_nothing(self):
        import random
        rnd = random.Random(7)
        noise = bytes(rnd.randrange(256) for _ in range(4000))
        self.assertEqual(rd.decode_ook(noise, BAUD), [])
        self.assertEqual(rd.decode_ook(to_bits(ev1527_pairs(0x123456, rows=1)), BAUD), [])   # needs a repeat

    def test_wh24(self):
        b = bytearray(15)
        b[0], b[1], b[2] = 0x24, 0x9C, 270 & 0xFF
        temp = 600   # 20.0 C
        b[3] = 0x80 | temp >> 8   # wind dir bit 8, battery ok
        b[4], b[5], b[6], b[7] = temp & 0xFF, 45, 16, 3
        b[8], b[9] = 0, 10
        b[10], b[11] = 0xFF, 0xFF
        b[12:15] = (123456).to_bytes(3, "big")
        b.append(rd.crc8(b))
        b.append(sum(b) & 0xFF)
        got = rd.wh24(bytes(b))
        self.assertEqual(got["id"], "9C")
        self.assertEqual(got["values"], {"battery_ok": True, "temperature_C": 20.0, "humidity": 45, "wind_dir_deg": 270,
                                         "wind_avg_m_s": 2.2, "wind_max_m_s": 3.4, "rain_mm": 3.0, "light_lux": 12345.6})
        b[16] ^= 1
        self.assertIsNone(rd.wh24(bytes(b)))


class RangeTest(unittest.TestCase):
    def test_codec(self):
        p = rl.encode(70000, 0xBEEF, dbm=-10, flags=1)
        self.assertEqual(len(p), rl.PKT_LEN)
        self.assertEqual(p.hex(), "52540101beef00011170f600")
        self.assertEqual(rl.decode(p), {"session": 0xBEEF, "seq": 70000, "dbm": -10, "flags": 1})
        self.assertIsNone(rl.decode(b"XX" + p[2:]))
        self.assertIsNone(rl.decode(p[:-1]))
        self.assertIsNone(rl.decode(p[:2] + b"\x02" + p[3:]))

    def test_loss(self):
        s = rl.LossStats()
        for seq in (5, 6, 8, 7, 7, 11):
            s.add(1, seq)
        self.assertEqual(s.stats(1), {"received": 5, "lost": 2, "loss_pct": 28.6, "first": 5, "last": 11})
        self.assertEqual(s.stats(2)["received"], 0)
        self.assertAlmostEqual(rl.airtime(12, 4800), (4 + 2 + 1 + 12 + 2) * 8 / 4800)


class Guard(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.g = rl.TxGuard(clock=lambda: self.now)

    def test_band_table(self):
        b = self.g.check("AE", 433.92e6, 10, 2, True)
        self.assertEqual(b[2:4], (10, 0.10))
        self.assertEqual(self.g.check("AE", 868.3e6, 10, 2, True)[3], 0.01)
        for hz in (915e6, 433.05e6, 869e6, 315e6):
            with self.assertRaises(rl.TxRefused) as e:
                self.g.check("AE", hz, 0, 1, True)
            self.assertIn("not a transmit band in region AE. Allowed: 433.05-434.79 MHz", str(e.exception))
        self.assertEqual(self.g.check("US", 915e6, 0, 1, True)[4], "902-928 MHz ISM (FCC 15.249), 1 mW")
        with self.assertRaises(rl.TxRefused):
            self.g.check("US", 433.92e6, 0, 1, True)
        with self.assertRaises(rl.TxRefused):
            self.g.check("XX", 433.92e6, 0, 1, True)

    def test_power_duration_confirm(self):
        with self.assertRaisesRegex(rl.TxRefused, "above this band's limit of 0 dBm"):
            self.g.check("US", 915e6, 5, 1, True)
        with self.assertRaisesRegex(rl.TxRefused, "at most 10 s"):
            self.g.check("AE", 433.92e6, 0, 10.5, True)
        for c in (None, False, "yes", 1):
            with self.assertRaisesRegex(rl.TxRefused, "confirm required"):
                self.g.check("AE", 433.92e6, 0, 1, c)

    def test_duty_cycle_and_log(self):
        class Store(dict):
            def set(self, k, v):
                self[k] = v
        st = Store()
        g = rl.TxGuard(st, clock=lambda: self.now)
        for i in range(3):
            b = g.check("AE", 868.3e6, 10, 10, True)
            g.record(b, "10.77.0.5", 868.3e6, 10, 10, "carrier")
            self.now += 60
        with self.assertRaisesRegex(rl.TxRefused, r"1% duty allows 36 s per hour, 6\.0 s left"):
            g.check("AE", 868.3e6, 10, 7, True)
        g.check("AE", 868.3e6, 10, 6, True)
        g.check("AE", 433.92e6, 10, 10, True)   # the other band has its own budget
        self.now += 3600
        g.check("AE", 868.3e6, 10, 10, True)
        self.assertEqual(len(st["mod.subghz.txlog"]), 3)
        self.assertEqual(st["mod.subghz.txlog"][0]["who"], "10.77.0.5")
        self.assertEqual(rl.TxGuard(st).log[0]["kind"], "carrier")   # kept across restarts


class NfcCodec(unittest.TestCase):
    def test_ndef_roundtrip(self):
        msg = nfc.ndef_encode([nfc.uri_record("https://cp0.local:8443/?asset=pump-3"), nfc.text_record("Asset: pump-3")])
        self.assertEqual(msg[:5], bytes([0x91, 0x01, 0x1D, 0x55, 0x04]))   # MB, SR, TNF 1, "U", prefix https://
        recs = nfc.ndef_decode(msg)
        self.assertEqual([(r["kind"], r.get("uri") or r.get("text")) for r in recs],
                         [("uri", "https://cp0.local:8443/?asset=pump-3"), ("text", "Asset: pump-3")])
        self.assertEqual(recs[1]["lang"], "en")
        long = nfc.ndef_decode(nfc.ndef_encode([nfc.text_record("x" * 300)]))
        self.assertEqual(len(long[0]["text"]), 300)
        with self.assertRaises(ValueError):
            nfc.ndef_decode(msg[:8])

    def test_type2_read_write(self):
        class Tag:
            def __init__(self):
                self.mem = bytearray(45 * 4)   # NTAG213
                self.mem[0:7] = bytes.fromhex("04a1b2c3d4e5f6")
                self.mem[12:16] = bytes([0xE1, 0x10, 0x12, 0x00])
                self.mem[16:19] = b"\x03\x00\xFE"

            def read4(self, page):
                return bytes(self.mem[page * 4:page * 4 + 16])

            def write_page(self, page, data):
                self.mem[page * 4:page * 4 + 4] = data

        t = Tag()
        self.assertEqual(nfc.t2_read_all(t)[1], [])
        n = nfc.t2_write(t, [nfc.text_record("hello")])
        self.assertEqual(n % 4, 0)
        cc_, recs, size = nfc.t2_read_all(t)
        self.assertEqual((recs[0]["text"], size), ("hello", 144))
        with self.assertRaisesRegex(ValueError, "the tag holds 144"):
            nfc.t2_write(t, [nfc.text_record("y" * 200)])
        t.mem[15] = 0x0F
        with self.assertRaisesRegex(ValueError, "write-protected"):
            nfc.t2_write(t, [nfc.text_record("x")])
        t.mem[12] = 0
        with self.assertRaisesRegex(ValueError, "not NDEF formatted"):
            nfc.t2_read_all(t)
        self.assertEqual(nfc.tlv_wrap(b"\x01" * 300)[:4], bytes([0x03, 0xFF, 0x01, 0x2C]))
        self.assertTrue(nfc.is_st25r3916(0x2A) and not nfc.is_st25r3916(0x00))


if __name__ == "__main__":
    unittest.main()

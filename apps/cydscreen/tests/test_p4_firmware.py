"""cydscreen against the ESP32-P4 board's own firmware code: hardware/jc4880p443/firmware/main/cyd.c compiled for Linux
(test/p4sim, a pty in place of the high-speed USB-C). Not a model of the firmware, as FakeP4 is: the code that goes on
the board. Skipped when it can't be built (no compiler, zlib or OpenSSL headers)."""
import binascii
import hashlib
import os
import random
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
sys.path.insert(0, os.path.dirname(__file__))
import cydscreen as cz                    # noqa: E402
from test_cydscreen import Source, frame  # noqa: E402

def rgb(v):   # RGB565 -> the dump's RGB888
    return (((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31)


SIM_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "..", "hardware", "jc4880p443", "firmware", "test")


def build_sim():
    try:
        r = subprocess.run(["make", "-s", "-C", SIM_DIR], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    path = os.path.join(SIM_DIR, "p4sim")
    return path if r.returncode == 0 and os.path.exists(path) else None


class P4Firmware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = build_sim()
        if not cls.sim:
            raise unittest.SkipTest("p4sim doesn't build here")

    def setUp(self):
        self.proc = subprocess.Popen([self.sim], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, bufsize=1)
        self.pty = self.proc.stdout.readline().strip()
        self.keys, self.touches = [], []
        self.port = cz.Serial(self.pty)
        self.link = cz.Link(self.port, on_key=lambda k, d: self.keys.append((k, d)),
                            on_touch=lambda x, y, d: self.touches.append((x, y, d)))
        self.info, _ = cz.handshake(self.link, first_wait=2.0)

    def tearDown(self):
        self.port.close() if hasattr(self.port, "close") else os.close(self.port.fd)
        self.proc.kill()
        self.proc.wait()
        for f in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            f.close()

    def cmd(self, line, want=None):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        return self.proc.stdout.readline().strip() if want else None

    def wait(self, done, secs=3.0):
        deadline = time.monotonic() + secs
        while not done() and time.monotonic() < deadline:
            self.link.pump(0.05)

    def screen(self):
        with tempfile.NamedTemporaryFile(suffix=".ppm", delete=False) as f:
            path = f.name
        self.assertEqual(self.cmd("dump " + path, True), "dumped")
        with open(path, "rb") as f:
            data = f.read()
        os.remove(path)
        pix = data.split(b"\n", 3)[3]
        return pix

    def test_handshake_and_caps(self):
        i = self.info
        self.assertEqual((i["w"], i["h"], i["bar_y"], i["fw"]), (800, 480, 430, "1.3.4"))
        self.assertEqual((i["caps"]["board"], i["caps"]["max_payload"], i["caps"]["name"]), ("p4", 0xFFFF, "JC4880P443"))
        self.assertTrue(cz.supports(i, "zlib") and cz.supports(i, "ota") and cz.supports(i, "bar"))
        self.assertFalse(cz.supports(i, "monitor"))
        self.assertTrue(cz.supports(i, "sleep"))   # firmware 1.1.8: the low-battery guard sleeps the board too
        self.assertTrue(all(cz.supports(i, f) for f in ("stretch", "zoom", "view_fit")))   # VIEW by the PPA
        self.assertTrue(cz.supports(i, "bulk"))   # firmware 1.0.5: cydproto also over the USB vendor bulk interface
        self.assertTrue(cz.supports(i, "no_crc"))   # firmware 1.0.9: no cydproto CRC on that bulk session
        self.assertEqual(cz.board_for("auto", i["panel"], i), "p4")

    def test_radio_switches_saved_and_reported(self):
        """Firmware 1.1.0: CAPS radio (bit 27); RADIO sets the Wi-Fi and Bluetooth switches, RADIO_GET reports them and
        the C6's state (0 when both are off) and esp_hosted version. 1.1.15: a C6 that has started this power-on only
        idles when both go off (esp_hosted is never re-created), so its version is still reported."""
        bits = struct.unpack_from("<I", self.link.request(cz.CAPS, b"", cz.CAPS_R), 16)[0]
        self.assertTrue(bits >> 27 & 1)
        get = lambda: self.link.request(0x1C, b"", 0x91)   # RADIO_GET -> RADIO_INFO
        self.assertEqual(get(), b"\x01\x01\x02" + b"2.13.1")   # both on by default, the C6 ready
        self.link.request(0x1B, b"\x00\x01")   # RADIO: Wi-Fi off, Bluetooth on
        self.assertEqual(get()[:3], b"\x00\x01\x02")
        self.link.request(0x1B, b"\x00\x00")
        self.assertEqual(get(), b"\x00\x00\x00" + b"2.13.1")   # both off: idle, the version still known
        self.link.request(0x1B, b"\x01\x00")
        self.assertEqual(get()[:3], b"\x01\x00\x02")
        with self.assertRaises(cz.Nak):
            self.link.request(0x1B, b"\x01")   # one byte: LENGTH

    def test_sd_card_get_mode_and_reprobe(self):
        """Firmware 1.1.11: CAPS sd (bit 30); SD_GET answers with SD_INFO at once (p4sim's fake card: 8 GB FAT32, 4 GB
        free, mounted at boot); SD_MODE is ACKed, then SD_INFO comes unasked when the state changes; a card taken out
        is found by the next SD_GET; off reports "off"; cp0 over Wi-Fi and unknown modes are refused."""
        self.assertTrue(cz.supports(self.info, "sd"))
        got = []
        self.link.on_sd = got.append
        self.link.send(cz.SD_GET)
        self.wait(lambda: got)
        self.assertEqual(got, [{"state": "mounted", "fs": "FAT32", "size": 8 << 30, "free": 4 << 30, "error": ""}])
        self.link.request(cz.SD_MODE, b"\x01")
        self.wait(lambda: len(got) > 1)
        self.assertEqual((got[-1]["state"], got[-1]["free"]), ("shared", 0))
        self.link.request(cz.SD_MODE, b"\x01")   # no change: no SD_INFO
        self.link.pump(0.2)
        self.assertEqual(len(got), 2)
        self.assertEqual(self.cmd("sdcard 0", True), "sdcard 0")
        self.link.send(cz.SD_GET)
        self.wait(lambda: len(got) > 3)   # the answer (still shared), then the re-probe's change
        self.assertEqual([g["state"] for g in got[2:]], ["shared", "none"])
        self.assertEqual(cz.sd_text(got[-1]), "no microSD card")
        self.assertEqual(self.cmd("sdcard 1", True), "sdcard 1")
        self.link.request(cz.SD_MODE, b"\x00")
        self.link.send(cz.SD_GET)
        self.wait(lambda: got[-1]["state"] == "mounted")
        self.assertEqual(cz.sd_text(got[-1]), "microSD 8.6 GB FAT32, 4.3 GB free")
        self.link.request(cz.SD_MODE, b"\x02")
        self.wait(lambda: got[-1]["state"] == "off")
        self.assertEqual((got[-1]["size"], cz.sd_text(got[-1])), (0, "microSD slot off"))
        for bad in (b"", b"\x03"):
            with self.assertRaises(cz.Nak):
                self.link.request(cz.SD_MODE, bad)   # LENGTH, RANGE
        self.assertEqual(self.cmd("tcp " + cz.pack(cz.SD_MODE, 9, b"\x01").hex(), True), "tcp")   # cp0 over Wi-Fi
        self.link.send(cz.SD_GET)
        self.wait(lambda: got[-1]["state"] != "off", 0.5)
        self.assertEqual(got[-1]["state"], "off")   # still off: the Wi-Fi SD_MODE was refused
        self.assertEqual(self.cmd("sdfail", True), "sdfail")
        for t, p in ((cz.SD_GET, b""), (cz.SD_MODE, b"\x00")):
            with self.assertRaises(cz.Nak):
                self.link.request(t, p, cz.SD_INFO if t == cz.SD_GET else cz.ACK)

    def test_sd_slot_that_failed_is_tried_again(self):
        """Firmware 1.1.12: a slot that failed to start (ERROR) is tried again by SD_MODE (the same mode too) and by
        SD_GET at most every 5 s."""
        got = []
        self.link.on_sd = got.append
        self.assertEqual(self.cmd("sdslot 1", True), "sdslot 1")
        self.link.request(cz.SD_MODE, b"\x00")   # board again: a retry, and it fails
        self.wait(lambda: got and got[-1]["state"] == "error")
        self.assertEqual(got[-1]["state"], "error")
        self.assertEqual(self.cmd("sdslot 0", True), "sdslot 0")   # it would work now
        self.link.send(cz.SD_GET)   # just tried: not again within 5 s
        self.wait(lambda: got[-1]["state"] != "error", 0.5)
        self.assertEqual(got[-1]["state"], "error")
        self.link.request(cz.SD_MODE, b"\x00")   # the same mode again: tried at once
        self.wait(lambda: got[-1]["state"] == "mounted")
        self.assertEqual(got[-1]["state"], "mounted")

    def ble_collect(self, secs=5.0, on_result=None, until_done=True):
        """Reads the link raw (the results come unasked, 200 of them): (replies by seq, results, DONE counts)."""
        replies, results, dones = {}, [], []
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline and not (until_done and dones):
            for t, s, p in self.link.parser.feed(self.link.port.read(0.05)):
                if t == 0x92:
                    results.append(p)
                    if on_result:
                        on_result(len(results))
                elif t == 0x93:
                    dones.append(struct.unpack("<H", p)[0])
                else:
                    replies[s] = (t, p)
        return replies, results, dones

    def ble_check(self, results, rssi, name):
        seen = set()
        for p in results:
            mac, kind, r, company, nl = struct.unpack_from("<6sBbHB", p)
            self.assertEqual(mac[:4], b"\xc0\xff\xee\x00")   # never the advertiser heard only without an RSSI
            i = mac[4] << 8 | mac[5]
            seen.add(i)
            self.assertEqual((kind, r, p[11:], nl), (1, rssi, name(i), len(p) - 11))
            yield i, company
        self.assertEqual(len(seen), len(results))

    def test_ble_scan_dedupes_caps_and_naks(self):
        """Firmware 1.1.2: CAPS ble_scan (bit 17); BLE_SCAN ACKs at once, then one BLE_RESULT per MAC (the strongest RSSI,
        the latest name, the company id), at most 200, then BLE_DONE; NAK RANGE while one runs or Bluetooth is off.
        p4sim's fake scan goes through the firmware's real blescan.c; its last reports have no RSSI, an empty name and a
        truncated manufacturer AD, which change nothing (1.1.3)."""
        bits = struct.unpack_from("<I", self.link.request(cz.CAPS, b"", cz.CAPS_R), 16)[0]
        self.assertTrue(bits >> 17 & 1)
        with self.assertRaises(cz.Nak):
            self.link.request(0x1D, b"\x0a")   # one byte: LENGTH
        first, second = self.link.send(0x1D, b"\x0a\x00"), self.link.send(0x1D, b"\x0a\x00")   # 10 s, twice
        replies, results, dones = self.ble_collect()
        self.assertEqual(replies[first][0], cz.ACK)
        self.assertEqual(replies[second], (cz.NAK, b"\x02"))   # the first one still running: RANGE
        self.assertEqual((dones, len(results)), ([200], 200))
        for i, company in self.ble_check(results, -50, lambda i: b"new %d" % i):
            self.assertEqual(company, 0x004C if i % 2 == 0 else 0xFFFF)
        self.link.request(0x1B, b"\x01\x00")   # Bluetooth off
        with self.assertRaises(cz.Nak):
            self.link.request(0x1D, b"\x0a\x00")

    def test_ble_off_mid_scan_sends_what_it_found_once(self):
        """Bluetooth off during a scan (1.1.3): the results so far (the first, nameless pass), then one BLE_DONE."""
        first = self.link.send(0x1D, b"\x0a\x00")
        time.sleep(0.6)   # the fake scan's first pass is in, the rest waits
        off = self.link.send(0x1B, b"\x01\x00")
        replies, results, dones = self.ble_collect(secs=2.0, until_done=False)   # and nothing after the DONE
        self.assertEqual((replies[first][0], replies[off][0]), (cz.ACK, cz.ACK))
        self.assertEqual((dones, len(results)), ([200], 200))
        for _, company in self.ble_check(results, -80, lambda i: b""):
            self.assertEqual(company, 0xFFFF)

    def test_ble_scan_while_results_go_out_naks(self):
        """A BLE_SCAN while the last one's results are still being sent (1.1.3) is refused, and those results stay
        whole: 200 and a DONE of 200. p4sim's txdelay makes the link slow enough to ask in the middle."""
        self.assertEqual(self.cmd("txdelay 3000", True), "txdelay 3000")
        first = self.link.send(0x1D, b"\x0a\x00")
        sent = []
        ask = lambda n: sent.append(self.link.send(0x1D, b"\x0a\x00")) if n == 20 else None
        replies, results, dones = self.ble_collect(secs=8.0, on_result=ask)
        replies.update(self.ble_collect(secs=1.0, until_done=False)[0])   # its NAK may queue behind the results
        self.assertEqual(replies[first][0], cz.ACK)
        self.assertEqual(replies[sent[0]], (cz.NAK, b"\x02"))
        self.assertEqual((dones, len(results)), ([200], 200))
        list(self.ble_check(results, -50, lambda i: b"new %d" % i))

    def test_mirror_800x430_lands_pixel_exact(self):
        pic = frame(800, 430, seed=7)
        m = cz.Mirror(self.link, Source([pic], 800, 430), self.info, status=False, follow_backlight=False, codec="zlib")
        m.send_frame(None, pic)
        m.flush()
        shown = self.screen()
        for y in range(0, 430, 7):   # RGB565 -> the dump's RGB888, row by row
            for x in range(0, 800, 13):
                v = struct.unpack_from("<H", pic, 2 * (y * 800 + x))[0]
                exp = (((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31)
                o = 3 * (y * 800 + x)
                self.assertEqual(tuple(shown[o:o + 3]), exp, (x, y))

    def test_rle_fill_and_bad_packets(self):
        self.link.request(cz.FILL, struct.pack("<5H", 10, 10, 50, 50, 0xF800))
        self.link.request(cz.RECT, struct.pack("<4H", 0, 0, 4, 1) + cz.rle_encode(b"\x1f\x00" * 4))
        with self.assertRaises(cz.Nak):
            self.link.request(cz.FILL, struct.pack("<5H", 790, 0, 20, 1, 0))   # off the right edge
        with self.assertRaises(cz.Nak):
            self.link.request(cz.ZRECT, struct.pack("<4H", 0, 0, 10, 10) + b"not zlib")
        with self.assertRaises(cz.Nak):
            self.link.request(0x12, b"\x01\x00\xfa\x00\x00")   # MONITOR: not in this board's CAPS
        s = self.screen()
        self.assertEqual(tuple(s[3 * (20 * 800 + 20):3 * (20 * 800 + 20) + 3]), (255, 0, 0))
        self.assertEqual(tuple(s[0:3]), (0, 0, 255))

    def test_rawrect_draws_and_bad_length_naks(self):
        self.assertTrue(cz.supports(self.info, "raw"))
        pix = struct.pack("<8H", 0xF800, 0x07E0, 0x001F, 0xFFFF, 0x0000, 0xF800, 0x07E0, 0x001F)
        self.link.request(cz.RAWRECT, struct.pack("<4H", 100, 50, 4, 2) + pix)
        with self.assertRaisesRegex(cz.Nak, "bad length"):
            self.link.request(cz.RAWRECT, struct.pack("<4H", 100, 50, 4, 2) + pix[:-1])
        s = self.screen()
        px = lambda x, y: tuple(s[3 * (y * 800 + x):3 * (y * 800 + x) + 3])
        self.assertEqual([px(100 + i, 50) for i in range(4)], [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)])
        self.assertEqual([px(100 + i, 51) for i in range(4)], [(0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255)])

    def px(self, s, x, y):
        return tuple(s[3 * (y * 800 + x):3 * (y * 800 + x) + 3])

    def test_rawrect_and_zrect_land_1_to_1(self):
        rows = bytes(range(256)) * 50   # 640 x 10 of varied pixels
        self.link.request(cz.RAWRECT, struct.pack("<4H", 80, 300, 640, 10) + rows)
        z = struct.pack("<H", 0x07E0) * (30 * 20)
        self.link.request(cz.ZRECT, struct.pack("<4H", 770, 0, 30, 20) + zlib.compress(z))
        s = self.screen()
        for x, y in ((80, 300), (400, 305), (719, 309)):
            v = struct.unpack_from("<H", rows, 2 * ((y - 300) * 640 + x - 80))[0]
            self.assertEqual(self.px(s, x, y), rgb(v), (x, y))
        self.assertEqual(self.px(s, 79, 300), (0, 0, 0))   # nothing next to it
        self.assertEqual(self.px(s, 799, 19), (0, 255, 0))
        self.assertEqual(self.px(s, 769, 19), (0, 0, 0))

    def test_big_packet_with_a_bad_crc_naks(self):
        pix = os.urandom(2 * 800 * 40)   # 64000 bytes: one full-width band
        pkt = bytearray(cz.pack(cz.RAWRECT, 77, struct.pack("<4H", 0, 0, 800, 40) + pix))
        pkt[40000] ^= 0x10
        self.port.write(bytes(pkt))
        with self.assertRaisesRegex(cz.Nak, "bad CRC"):
            self.link.wait(77, cz.RAWRECT, timeout=3.0)
        self.link.request(cz.FILL, struct.pack("<5H", 0, 0, 1, 1, 0xF800))   # and the next packet is fine

    def test_no_crc_bulk_session(self):
        """Firmware 1.0.9: a HELLO with HELLO_NO_CRC over bulk; then packets both ways carry crc 0, unchecked."""
        self.assertEqual(self.cmd("bulk 1", True), "bulk 1")   # the pty now counts as the bulk interface
        self.link.parser.crc = False
        cz.handshake(self.link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,), flags=cz.HELLO_NO_CRC)
        self.link.crc = False
        pix = struct.pack("<4H", 0xF800, 0x07E0, 0x001F, 0xFFFF)
        self.link.request(cz.RAWRECT, struct.pack("<4H", 10, 20, 4, 1) + pix)   # crc 0: drawn
        self.assertEqual([self.px(self.screen(), 10 + i, 20) for i in range(4)],
                         [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)])
        self.link.parser.crc = True   # its replies have crc 0: a checking parser drops them
        with self.assertRaises(cz.LinkError):
            self.link.request(cz.PING, b"", cz.PONG, timeout=0.5)

    def test_a_quiet_bulk_session_stays_without_crc(self):
        """Firmware 1.0.12: 3 s without bytes drops the link, but not the no-CRC mode (only a mount clears it): the
        host's next crc-0 packet is drawn, not NAKed as a bad CRC."""
        self.cmd("bulk 1", True)
        self.link.parser.crc = False
        cz.handshake(self.link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,), flags=cz.HELLO_NO_CRC)
        self.link.crc = False
        time.sleep(3.5)   # past LINK_IDLE_MS
        self.link.request(cz.FILL, struct.pack("<5H", 3, 4, 1, 1, 0xF800))
        self.assertEqual(self.px(self.screen(), 3, 4), (255, 0, 0))

    def test_a_wifi_hello_leaves_the_bulk_session_without_crc(self):
        """Firmware 1.0.10: only a USB HELLO sets the bulk session's CRC mode; a HELLO on the Wi-Fi link leaves it."""
        self.cmd("bulk 1", True)
        self.link.parser.crc = False
        cz.handshake(self.link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,), flags=cz.HELLO_NO_CRC)
        self.link.crc = False
        hello = cz.pack(cz.HELLO, 9, struct.pack("<IB", cz.BASE_BAUD, 0))   # no NO_CRC flag, with a CRC
        self.assertEqual(self.cmd("tcp " + hello.hex(), True), "tcp")
        self.link.request(cz.FILL, struct.pack("<5H", 3, 4, 1, 1, 0xF800))   # crc 0 on bulk: still drawn
        self.assertEqual(self.px(self.screen(), 3, 4), (255, 0, 0))

    def test_a_packet_cut_off_on_bulk_does_not_swallow_the_cdc(self):
        """Firmware 1.0.12: a killed cydscreen leaves half a RAWRECT on bulk; the next host's CDC HELLO still links."""
        self.cmd("bulk 1", True)
        cz.handshake(self.link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,))
        pkt = cz.pack(cz.RAWRECT, 5, struct.pack("<4H", 0, 0, 800, 40) + bytes(64000))
        self.port.write(pkt[:len(pkt) // 2])
        time.sleep(0.2)   # p4sim feeds it to the parser as bulk bytes
        self.cmd("bulk 0", True)
        info, _ = cz.handshake(self.link, cz.BASE_BAUD, first_wait=1.0, bauds=(cz.BASE_BAUD,))
        self.assertEqual(info["fw"], self.info["fw"])

    def test_no_crc_never_on_the_cdc(self):
        """The flag over the CDC is ignored, and a CDC packet with crc 0 is refused even after a no-CRC bulk HELLO."""
        cz.handshake(self.link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,), flags=cz.HELLO_NO_CRC)
        for bulk in (0, 1):
            if bulk:   # a no-CRC session on bulk, then bytes on the CDC again
                self.cmd("bulk 1", True)
                self.link.parser.crc = False
                cz.handshake(self.link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,), flags=cz.HELLO_NO_CRC)
                self.cmd("bulk 0", True)
                self.link.parser.crc = True
            self.port.write(cz.pack(cz.FILL, 50, struct.pack("<5H", 0, 0, 1, 1, 0xF800), crc=False))
            with self.assertRaisesRegex(cz.Nak, "bad CRC"):
                self.link.wait(50, cz.FILL, timeout=2.0)
            self.link.request(cz.PING, b"", cz.PONG)   # replies on the CDC carry a CRC

    def test_crc16_matches_python_at_every_length(self):
        """cydproto.h's table CRC (firmware 1.0.7) against binascii.crc_hqx: every tail length, any start value."""
        rnd = random.Random(7)
        for n in range(101):
            data, init = bytes(rnd.randrange(256) for _ in range(n)), rnd.randrange(65536)
            self.assertEqual(self.cmd("crc %x %s" % (init, data.hex()), True), "crc %04x" % binascii.crc_hqx(data, init), n)

    def test_packets_split_into_any_reads_parse_the_same(self):
        for chunk in (1, 7, 4096):
            self.assertEqual(self.cmd("chunk %d" % chunk, True), "chunk %d" % chunk)   # the sim reads at most this many bytes at a time
            pix = os.urandom(2 * 800 * 40)
            self.link.request(cz.RAWRECT, struct.pack("<4H", 0, 100, 800, 40) + pix, timeout=10.0)
            self.link.request(cz.FILL, struct.pack("<5H", 5, 5, 2, 2, 0x001F))
            s = self.screen()
            for x, y in ((0, 100), (399, 120), (799, 139)):
                self.assertEqual(self.px(s, x, y), rgb(struct.unpack_from("<H", pix, 2 * ((y - 100) * 800 + x))[0]), chunk)
            self.assertEqual(self.px(s, 6, 6), (0, 0, 255), chunk)

    def test_picture_stays_above_the_key_bar_and_under_the_status_line(self):
        """Firmware 1.0.6: the picture goes on once per frame, clipped to the picture area; a status line it overlaps
        is drawn again on top."""
        self.link.request(cz.STATUS, b"hello")
        self.link.request(cz.FILL, struct.pack("<5H", 0, 300, 800, 180, 0xFFFF))   # down into the key bar's rows
        s = self.screen()
        self.assertEqual(self.px(s, 400, 390), (255, 255, 255))   # the picture
        self.assertEqual(self.px(s, 400, 410), (0, 0, 0))         # the status line (rows 397..429) on top of it
        self.assertNotEqual(self.px(s, 400, 455), (255, 255, 255))   # the key bar untouched

    def test_backlight_and_bar(self):
        self.link.request(cz.BACKLIGHT, b"\x00")
        self.assertEqual(self.cmd("bl", True), "bl 0")
        self.link.request(cz.BACKLIGHT, b"\xc8")
        self.assertEqual(self.cmd("bl", True), "bl 200")
        self.assertTrue(cz.set_bar(self.link, self.info, False))
        self.assertEqual(self.info["bar_y"], 480)

    def test_key_bar_touches_send_keys(self):
        self.cmd("touch 0 1 20 450")    # the first key: Esc
        self.cmd("touch 0 0 20 450")
        self.cmd("touch 0 1 790 455")   # the last: OK
        self.cmd("touch 0 0 790 455")
        deadline = time.monotonic() + 2
        while len(self.keys) < 4 and time.monotonic() < deadline:
            self.link.pump(0.05)
        self.assertEqual(self.keys, [(1, True), (1, False), (6, True), (6, False)])

    def test_touch_mode_sends_picture_touches_and_dark_touch_wakes(self):
        self.link.request(cz.TOUCH_MODE, b"\x01")
        self.cmd("touch 0 1 400 200")
        self.cmd("touch 0 0 400 200")
        self.wait(lambda: len(self.touches) >= 2)   # both in before the screen goes dark
        self.link.request(cz.BACKLIGHT, b"\x00")
        self.cmd("touch 0 1 100 100")
        self.cmd("touch 0 0 100 100")
        self.wait(lambda: len(self.keys) >= 2)
        self.assertEqual(self.touches, [(400, 200, True), (400, 200, False)])
        self.assertEqual(self.keys, [(7, True), (7, False)])   # WAKE, nothing pressed

    def until(self, line, want, secs=2.0):
        """Asks the sim line until it answers want (cyd_tick's wakes come within 0.1 s)."""
        deadline = time.monotonic() + secs
        while (got := self.cmd(line, True)) != want and time.monotonic() < deadline:
            time.sleep(0.05)
        return got

    def test_sleep_goes_dark_holds_the_radios_and_a_packet_wakes_it(self):
        """Firmware 1.1.8: SLEEP is ACKed, then the backlight goes to 0 and the radios pause with the switches kept; the
        next packet brings back the level from before and the radios. 1.1.14: the C6 stays up while asleep (Wi-Fi
        stopped, BLE scans off: re-creating esp_hosted at every wake could run out of memory)."""
        self.link.request(cz.BACKLIGHT, b"\xc8")
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK]))   # ACKed (a NAK raises)
        self.assertEqual((self.cmd("bl", True), self.cmd("c6", True)), ("bl 0", "c6 2 held"))
        self.cmd("touch 0 1 100 100")   # no CYD_WAKE_TOUCH: a finger does nothing
        self.cmd("touch 0 0 100 100")
        self.link.pump(0.3)
        self.assertEqual((self.keys, self.cmd("bl", True)), ([], "bl 0"))
        self.link.request(cz.PING, b"", cz.PONG)
        self.assertEqual((self.cmd("bl", True), self.cmd("c6", True)), ("bl 200", "c6 2"))
        self.assertEqual(self.link.request(0x1C, b"", 0x91)[:3], b"\x01\x01\x02")   # RADIO_INFO: switches as they were

    def test_a_cdc_line_state_change_wakes_it(self):
        """cydscreen's pulse_reset (DTR/RTS) wakes a sleeping board, as it resets a USB CYD out of deep sleep."""
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK]))
        self.assertEqual(self.cmd("bl", True), "bl 0")
        self.cmd("linestate", True)
        self.assertEqual(self.until("bl", "bl 96"), "bl 96")   # the boot level it had before
        self.assertEqual(self.cmd("c6", True), "c6 2")

    def test_a_line_state_change_while_awake_does_not_wake_a_later_sleep(self):
        self.cmd("linestate", True)   # the host closing the CDC for bulk, long before SLEEP
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK]))
        time.sleep(0.3)   # three cyd_ticks
        self.assertEqual(self.cmd("bl", True), "bl 0")

    def test_a_touch_wakes_it_and_tells_the_host_with_key_7(self):
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_TOUCH | cz.CYD_WAKE_LINK]))
        self.cmd("touch 0 1 100 100")
        self.cmd("touch 0 0 100 100")
        self.wait(lambda: len(self.keys) >= 2)
        self.assertEqual(self.keys, [(7, True), (7, False)])   # WAKE: the host wakes the CardputerZero
        self.assertEqual((self.cmd("bl", True), self.cmd("c6", True)), ("bl 96", "c6 2"))

    def test_sleep_ends_a_running_ble_scan(self):
        """1.1.14: SLEEP stops a BLE scan; it answers with what it found so far, once."""
        first = self.link.send(0x1D, b"\x0a\x00")
        time.sleep(0.6)   # the fake scan's first pass is in, the rest waits
        sleep = self.link.send(cz.SLEEP, bytes([cz.CYD_WAKE_LINK]))
        replies, results, dones = self.ble_collect(secs=2.0, until_done=False)
        self.assertEqual((replies[first][0], replies[sleep][0]), (cz.ACK, cz.ACK))
        self.assertEqual((dones, len(results)), ([200], 200))
        self.assertEqual(self.cmd("c6", True), "c6 2 held")

    def test_sleep_over_wifi_is_refused(self):
        """1.1.10: Wi-Fi would stop with it, and nothing would wake it there."""
        self.cmd("tcp " + cz.pack(cz.SLEEP, 1, bytes([cz.CYD_WAKE_LINK])).hex(), True)
        self.assertEqual((self.cmd("bl", True), self.cmd("c6", True)), ("bl 96", "c6 2"))

    def test_a_finger_lifted_after_a_packet_woke_it_presses_nothing(self):
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_TOUCH]))
        self.cmd("touch 0 1 100 100")   # down while asleep...
        self.link.request(cz.PING, b"", cz.PONG)   # ...a packet wakes it...
        self.cmd("touch 0 0 100 100")   # ...then up: no KEY WAKE
        self.link.pump(0.3)
        self.assertEqual(self.keys, [])

    def test_a_key_held_when_it_sleeps_is_let_go(self):
        self.cmd("touch 0 1 20 450")   # Esc down
        self.wait(lambda: self.keys)
        self.link.request(cz.SLEEP, bytes([cz.CYD_WAKE_LINK]))
        self.wait(lambda: len(self.keys) >= 2)
        self.assertEqual(self.keys, [(1, True), (1, False)])

    def test_firmware_update_over_the_link(self):
        image = os.urandom(20000)
        cz.ota(self.link, image)   # begin, 4 KB chunks, end: the MD5 must match or it NAKs
        deadline = time.monotonic() + 3
        while self.proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.proc.returncode, 42)   # esp_restart() after a good image
        err = self.proc.stderr.read()
        self.assertIn("OTA image complete", err)
        self.assertIn("new firmware in ota_1: pending verify after the restart", err)   # 1.2.3: rolled back unless it links

    def test_a_new_firmware_is_marked_valid_at_its_first_link(self):
        """Firmware 1.2.3, app rollback: p4sim boots as just after an OTA (pending verify); the first HELLO answered marks
        it valid, once (a reset before that would boot the previous slot)."""
        cz.handshake(self.link, first_wait=2.0)   # a second link: nothing more
        self.proc.kill()
        self.proc.wait()
        err = self.proc.stderr.read()
        self.assertIn("new firmware pending verify (ota_0)", err)
        self.assertEqual(err.count("firmware 1.3.4 marked valid"), 1)
        self.assertLess(err.index("pending verify"), err.index("marked valid"))


class GroveFirmware(unittest.TestCase):
    """A PTY exercises the real P4 parser and UART reply route, without touching host GPIO."""
    def test_jp1_uart(self):
        self.check_uart("p4sim-grove", (30, 31))

    def test_cn2_uart(self):
        self.check_uart("p4sim-cn2", ())

    def check_uart(self, target, reserved):
        subprocess.run(["make", "-s", "-C", SIM_DIR, target], check=True, timeout=120)
        with subprocess.Popen([os.path.join(SIM_DIR, target)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            try:
                port = cz.Serial(proc.stdout.readline().strip())
                self.addCleanup(port.close)
                touches = []
                link = cz.Link(port, on_touch=lambda *args: touches.append(args))
                info, baud = cz.handshake(link, cz.P4_UART_BAUD, bauds=(cz.P4_UART_BAUD,), initial=cz.P4_UART_BAUD)
                self.assertEqual(baud, 1500000)
                self.assertTrue(cz.supports(info, "io"))
                self.assertFalse(cz.supports(info, "ota") or cz.supports(info, "sleep"))
                self.assertEqual(cz.read_jp1(link), tuple((j, p, int(p == 52)) for j, p in cz.JP1_PINS.items()
                                                         if p not in reserved))
                link.request(cz.TOUCH_MODE, bytes([1]))
                proc.stdin.write("touch 0 1 150 60\n")
                proc.stdin.flush()
                until = time.monotonic() + 1
                while not touches and time.monotonic() < until:
                    link.pump(.05)
                self.assertEqual(touches, [(150, 60, True)])
            finally:
                proc.kill()


if __name__ == "__main__":
    unittest.main()

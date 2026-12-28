"""cydscreen host tests: protocol, RLE, dirty rectangles, and a whole link against a fake CYD (no hardware).

    python -m unittest discover -s apps/cydscreen/tests -v
"""
import os
import random
import struct
import sys
import tempfile
import time
import types
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
import cydscreen as cz  # noqa: E402


def frame(w, h, seed=0, text=True):
    """A screen-like RGB565 frame: flat panels with some 'text' speckle."""
    rnd = random.Random(seed)
    f = bytearray(struct.pack("<H", 0x18E3) * (w * h))
    for _ in range(6):
        x0, y0 = rnd.randrange(w - 40), rnd.randrange(h - 20)
        c = struct.pack("<H", rnd.randrange(65536))
        for y in range(y0, y0 + 20):
            f[2 * (y * w + x0):2 * (y * w + x0 + 40)] = c * 40
    if text:
        for _ in range(400):
            i = rnd.randrange(w * h)
            f[2 * i:2 * i + 2] = struct.pack("<H", rnd.randrange(65536))
    return bytes(f)


class FakeCYD:
    """The firmware's behaviour: 115200 until HELLO, idle fallback, a highest working baud, ACK/NAK, a canvas."""
    W, H, BAR_Y = 320, 240, 192

    def __init__(self, max_baud=2500000, idle=3.0, nak_rects=0, fw="0.1.0"):
        self.baud, self.max_baud, self.idle, self.nak_rects, self.fw = 115200, max_baud, idle, nak_rects, fw
        self.types = []
        self.parser, self.out, self.last = cz.Parser(), [], time.monotonic()
        self.canvas = bytearray(2 * self.W * self.H)
        self.log, self.backlight, self.status, self.seq = [], None, None, 0

    def tick(self):
        if self.baud != 115200 and time.monotonic() - self.last > self.idle:
            self.baud = 115200

    def hears(self, host_baud):
        return host_baud == self.baud and self.baud <= self.max_baud

    def receive(self, data):
        for t, s, p in self.parser.feed(data):
            self.last = time.monotonic()
            self.log.append(t)
            self.handle(t, s, p)

    def reply(self, t, s, p=b""):
        self.out.append((self.baud, cz.pack(t, s, p)))   # sent at the rate of the moment, as Serial.flush() does

    def handle(self, t, s, p):
        if t == cz.HELLO:
            if len(p) > 4 and p[4] & cz.HELLO_NO_BAR:   # firmware 0.7: no key bar, the whole screen
                self.BAR_Y = self.H
            prof = cz.PANEL_WIFI_PROFILE if self.new_fw() and getattr(self, "wifi_profile", False) else 0
            self.reply(cz.HELLO_ACK, s, struct.pack("<BHHHB", 1, self.W, self.H, self.BAR_Y, 1 | prof) + self.fw.encode())
            self.baud = struct.unpack_from("<I", p)[0]
        elif t == cz.PING:   # with busy_us set: the busy counters at 28 (main loop), 32 (pushes), 36 (worker)
            busy = getattr(self, "busy_us", None)
            self.reply(cz.PONG, s, bytes(28) + struct.pack("<3I", busy, 0, busy // 2) if busy is not None else b"")
        elif t == cz.JPEG and p[4:6] != b"\xff\xd8":   # a test's stand-in encoder: kept, not drawn
            self.types.append(t)
            self.jpegs = getattr(self, "jpegs", []) + [(struct.unpack_from("<2H", p), p[4:])]
            self.reply(cz.ACK, s)
        elif t == cz.JPEG:
            import io
            import numpy as np
            from PIL import Image
            x, y = struct.unpack_from("<2H", p)
            rgb = np.asarray(Image.open(io.BytesIO(p[4:])).convert("RGB")).astype(np.uint16)
            h, w = rgb.shape[:2]
            px = ((rgb[..., 0] >> 3) << 11 | (rgb[..., 1] >> 2) << 5 | rgb[..., 2] >> 3).astype("<u2").tobytes()
            self.types.append(t)
            for r in range(h):
                o = 2 * ((y + r) * self.W + x)
                self.canvas[o:o + 2 * w] = px[2 * w * r:2 * w * (r + 1)]
            self.reply(cz.ACK, s)
        elif t in (cz.RECT, cz.FILL, cz.ZRECT):
            x, y, w, h = struct.unpack_from("<4H", p)
            assert x + w <= self.W and y + h <= self.H and (t == cz.FILL or w * h <= getattr(self, "MAX_RECT", cz.MAX_RECT_PIX))
            if t in (cz.RECT, cz.ZRECT) and self.nak_rects:
                self.nak_rects -= 1
                return self.reply(cz.NAK, s, b"\x05")
            self.types.append(t)
            if t == cz.FILL:
                pix = p[8:10] * (w * h)
            elif t == cz.ZRECT:
                pix = zlib.decompress(p[8:])
                assert len(pix) == 2 * w * h
            else:
                pix = cz.rle_decode(p[8:], w * h)
            for r in range(h):
                o = 2 * ((y + r) * self.W + x)
                self.canvas[o:o + 2 * w] = pix[2 * w * r:2 * w * (r + 1)]
            self.reply(cz.ACK, s)
        elif t == cz.BACKLIGHT:
            self.backlight = p[0]
            self.reply(cz.ACK, s)
        elif t == cz.BAR:   # firmware 0.15.10
            self.bars = getattr(self, "bars", []) + [p]
            self.BAR_Y = getattr(self, "BAR_ON_Y", 192) if p[0] else self.H
            self.reply(cz.ACK, s)
        elif t == cz.STATUS:
            self.status = p.decode()
            self.reply(cz.ACK, s)
        elif t == cz.SLEEP:
            self.slept = p[0]
            self.reply(cz.ACK, s)
        elif t == cz.VIEW:
            self.view = p
            self.reply(cz.ACK, s)
        elif t == cz.WIFI_SET:   # as the firmware parses it: [, u8 flags] after the token; flag 1 keeps the radio off
            n = p[0]
            end = 2 + n + p[1 + n] + cz.TOKEN_LEN if n else 2 + cz.TOKEN_LEN
            self.wifi = (p[1:1 + n].decode(), p[2 + n:2 + n + p[1 + n]].decode(), p[end - cz.TOKEN_LEN:end]) if n else None
            self.wifi_off = bool(n and len(p) > end and p[end] & 1)
            self.wifi_sets = getattr(self, "wifi_sets", []) + [(self.wifi, self.wifi_off)]
            self.reply(cz.ACK, s)
            prof = bool(n) and not self.wifi_off
            if self.new_fw() and prof != getattr(self, "wifi_profile", False):   # 0.13: restarts into the other profile
                self.wifi_profile, self.restarts = prof, getattr(self, "restarts", 0) + 1
                self.baud, self.parser = 115200, cz.Parser()
        elif t == cz.WIFI_GET:   # saved network with the radio kept off: state 0 and the SSID
            ssid, name = (self.wifi[0] if getattr(self, "wifi", None) else "").encode(), b"cyd-a1b2c3"
            state = 0 if getattr(self, "wifi_off", False) or not ssid else getattr(self, "join_state", 2)
            self.reply(cz.WIFI_INFO, s, bytes([state, 192, 0, 2, 7]) + struct.pack("<b", -58) + bytes([len(ssid)]) +
                       ssid + bytes([len(name)]) + name)
        elif t == cz.TOUCH_MODE:
            self.touch_mode = p[0]
            self.reply(cz.ACK, s)
        elif t == cz.MONITOR:   # as the firmware: ACK, then what is on the air as FRAMEs (3 a packet), MON_STATS
            self.monitor = p
            self.monitors = getattr(self, "monitors", []) + [p]
            self.reply(cz.ACK, s)
            recs = [struct.pack("<IBbHH", us, ch, rssi, len(d) + 4, len(d)) + d
                    for us, ch, rssi, d in getattr(self, "air", [])]
            if p[0] and len(p) == 7 and p[4] & cz.MON_STORE:   # firmware 0.12: kept in its RAM until fetched
                keep = recs[-getattr(self, "store_keep", len(recs)):] if recs else []   # the ring: the newest stay
                self.stored, self.stored_n, self.store_state = b"".join(keep), len(keep), 1   # a test makes it 2
                self.store_dropped, self.first_us = len(recs) - len(keep), self.air[0][0] if recs else 0
            elif p[0]:
                for i in range(0, len(recs), 3):
                    self.seq += 1
                    self.out.append((None, cz.pack(cz.FRAME, self.seq, bytes([len(recs[i:i + 3])]) +
                                                   b"".join(recs[i:i + 3]))))
                self.seq += 1
                self.out.append((None, cz.pack(cz.MON_STATS, self.seq, struct.pack("<BIII", 6, len(recs) + 2,
                                                                                   len(recs), 2))))
        elif t == cz.DIAG:   # firmware 0.12.1; older ones NAK an unknown type
            if not cz.fw_at_least({"fw": self.fw}, 0, 12, 1):
                return self.reply(cz.NAK, s, b"\x04")
            self.reply(cz.DIAG_R, s, getattr(self, "diag", DIAG_V2))
        elif t == cz.MON_INFO:
            self.reply(cz.MON_INFO_R, s, struct.pack("<IIIBI", getattr(self, "stored_n", 0),
                                                      getattr(self, "store_dropped", 0), 65536,
                                                      getattr(self, "store_state", 0), getattr(self, "first_us", 0)))
        elif t == cz.MON_FETCH:   # whole records from offset, at most 2 a packet here (so a fetch takes several)
            off, data = struct.unpack("<I", p)[0], getattr(self, "stored", b"")
            if off and getattr(self, "fetch_glitch", False):   # once, mid-fetch: a reply the host can't use
                self.fetch_glitch = False
                return self.reply(cz.MON_DATA, s, struct.pack("<IB", off + 1, 0))
            i, k = off, 0
            while i < len(data) and k < 2:
                i, k = i + 10 + struct.unpack_from("<H", data, i + 8)[0], k + 1
            self.reply(cz.MON_DATA, s, struct.pack("<IB", off, i < len(data)) + data[off:i])
        elif t == cz.SCAN:   # as the firmware: ACK, then the networks in packets of at most per_packet
            self.reply(cz.ACK, s)
            nets = getattr(self, "networks", [])
            per = getattr(self, "per_packet", 3)
            parts = [nets[i:i + per] for i in range(0, len(nets), per)] or [[]]
            for i, part in enumerate(parts):
                body = b"".join(bytes.fromhex(b.replace(":", "")) + struct.pack("<bBBB", r, c, a, len(n)) + n.encode()
                                for b, r, c, a, n in part)
                self.seq += 1
                count = 0 if getattr(self, "scan_fails", False) else len(parts)   # 0.14.2: a failed scan
                self.out.append((None, cz.pack(cz.SCAN_RESULT, self.seq, bytes([p[0], i, count]) + body)))

    def new_fw(self):
        return cz.fw_at_least({"fw": self.fw}, 0, 13, 0)

    def touch(self, x, y, down):
        self.seq += 1
        self.out.append((None, cz.pack(cz.TOUCH, self.seq, struct.pack("<HHB", x, y, down))))

    def press(self, key, down):
        self.seq += 1
        self.out.append((None, cz.pack(cz.KEY, self.seq, bytes([key, down]))))   # None: whatever the rate is then

    def shown(self, w, h, ox=0):
        return cz.crop(bytes(self.canvas), self.W, ox, 0, w, h)


class FakePort:
    def close(self):
        pass

    def __init__(self, cyd):
        self.cyd, self.baud = cyd, 115200

    def set_baud(self, b):
        self.baud = b

    def drain(self):
        pass

    def write(self, data):
        self.cyd.tick()
        if self.cyd.hears(self.baud):
            self.cyd.receive(data)

    def read(self, timeout):
        self.cyd.tick()
        out, self.cyd.out = self.cyd.out, []
        data = b"".join(d for b, d in out if (b or self.cyd.baud) == self.baud and self.baud <= self.cyd.max_baud)
        if not data:
            time.sleep(min(timeout, 0.01))
        return data


class Source:
    def __init__(self, frames, w=320, h=170):
        self.frames, self.w, self.h = list(frames), w, h

    def read(self):
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]


class Packets(unittest.TestCase):
    def test_pack_parse_and_crc(self):
        data = cz.pack(cz.RECT, 7, b"\x01\x02" * 100) + cz.pack(cz.ACK, 8)
        self.assertEqual(cz.Parser().feed(data), [(cz.RECT, 7, b"\x01\x02" * 100), (cz.ACK, 8, b"")])

    def test_crc_is_xmodem(self):
        import binascii
        self.assertEqual(binascii.crc_hqx(b"123456789", 0), 0x31C3)   # the CRC-16/XMODEM check value

    def test_no_crc_pack_and_parse(self):
        """0.25.1: a HELLO_NO_CRC session packs crc 0 and parses without checking it; a checking parser still drops a
        bad CRC."""
        pkt = cz.pack(cz.RAWRECT, 9, b"abcd", crc=False)
        self.assertEqual(pkt[-2:], b"\0\0")
        self.assertEqual(pkt[:-2], cz.pack(cz.RAWRECT, 9, b"abcd")[:-2])
        self.assertEqual(cz.Parser(crc=False).feed(pkt), [(cz.RAWRECT, 9, b"abcd")])
        self.assertEqual(cz.Parser().feed(pkt), [])

    def test_parser_resyncs_after_noise_and_damage(self):
        bad = bytearray(cz.pack(cz.PONG, 1, b"xyz"))
        bad[6] ^= 0xFF
        p = cz.Parser(cz.MAX_REPLY)
        out = p.feed(b"\x00\xc5\xff" + bytes(bad) + cz.pack(cz.PONG, 2)[:4])
        out += p.feed(cz.pack(cz.PONG, 2)[4:])
        self.assertEqual(out, [(cz.PONG, 2, b"")])


class Pixels(unittest.TestCase):
    def test_rle_roundtrip(self):
        rnd = random.Random(1)
        cases = [b"", b"\x01\x02", b"\x01\x02" * 300, bytes(rnd.randrange(256) for _ in range(2 * 777)),
                 frame(320, 40, 3), b"\xaa\xbb\xaa\xbb\xcc\xdd" * 200 + b"\x00\x00" * 129]
        for pix in cases:
            enc = cz.rle_encode(pix)
            self.assertEqual(cz.rle_decode(enc, len(pix) // 2), pix)

    def test_rle_worst_case_fits_a_packet(self):
        rnd = random.Random(2)
        pix = bytes(rnd.randrange(256) for _ in range(2 * cz.MAX_RECT_PIX))
        self.assertLessEqual(8 + len(cz.rle_encode(pix)), cz.MAX_PAYLOAD)

    def test_rle_compresses_flat_screens(self):
        self.assertLess(len(cz.rle_encode(b"\x00\x00" * 12800)), 400)

    def test_dirty_rects_cover_every_change(self):
        w, h = 320, 170
        a = frame(w, h, 5)
        b = bytearray(a)
        for x, y in ((0, 0), (319, 169), (100, 55), (101, 56), (200, 120)):
            b[2 * (y * w + x)] ^= 0xFF
        rects = cz.dirty_rects(a, bytes(b), w, h)
        rebuilt = bytearray(a)
        for x, y, rw, rh in rects:
            self.assertLessEqual(rw * rh, cz.MAX_RECT_PIX)
            for r in range(y, y + rh):
                rebuilt[2 * (r * w + x):2 * (r * w + x + rw)] = b[2 * (r * w + x):2 * (r * w + x + rw)]
        self.assertEqual(bytes(rebuilt), bytes(b))
        self.assertLess(sum(rw * rh for _, _, rw, rh in rects), w * h // 4)

    def test_dirty_rects_numpy_matches_the_plain_search(self):
        """0.18.3: the changed columns found with numpy, the same rectangles as the per-row loop (no numpy)."""
        if cz.np is None:
            self.skipTest("needs numpy")
        rnd = random.Random(4)
        for w, h in ((320, 170), (320, 240), (100, 37)):
            a = frame(w, h, 7)
            for n in (1, 5, 40, 3000):
                b = bytearray(a)
                for _ in range(n):
                    i = rnd.randrange(w * h)
                    b[2 * i] ^= 0x5A
                with mock.patch.object(cz, "np", None):
                    want = cz.dirty_rects(a, bytes(b), w, h)
                self.assertEqual(cz.dirty_rects(a, bytes(b), w, h), want, (w, h, n))

    def test_dirty_rects_and_crop_match_the_reference(self):
        """0.25.0: the vectorised dirty_rects/crop give the reference (pre-numpy-diff) output for random frames."""
        def ref_dirty(prev, cur, w, h, band=10, tile=16, max_rows=40):
            row, rects = 2 * w, []
            for y in range(0, h, band):
                bh = min(band, h - y)
                lo, hi = y * row, (y + bh) * row
                if prev is not None and prev[lo:hi] == cur[lo:hi]:
                    continue
                if prev is None:
                    x0, x1 = 0, w
                else:
                    cols = [tx for tx in range(0, w, tile)
                            if any(prev[r * row + 2 * tx:r * row + 2 * min(tx + tile, w)] !=
                                   cur[r * row + 2 * tx:r * row + 2 * min(tx + tile, w)] for r in range(y, y + bh))]
                    x0, x1 = cols[0], min(cols[-1] + tile, w)
                last = rects[-1] if rects else None
                if last and last[1] + last[3] == y and last[3] + bh <= max_rows:
                    nx0, nx1 = min(last[0], x0), max(last[0] + last[2], x1)
                    rects[-1] = (nx0, last[1], nx1 - nx0, last[3] + bh)
                else:
                    rects.append((x0, y, x1 - x0, bh))
            return rects

        def ref_crop(f, w, x, y, rw, rh):
            row = 2 * w
            return b"".join(f[r * row + 2 * x:r * row + 2 * (x + rw)] for r in range(y, y + rh))

        rnd = random.Random(11)
        for _ in range(200):
            w, h = rnd.choice((320, 800, 33)), rnd.choice((170, 240, 480, 7))
            a = bytes(rnd.randrange(256) for _ in range(2 * w * h))
            b = bytearray(a)
            for _ in range(rnd.choice((0, 1, 5, 200, w * h // 2))):
                b[rnd.randrange(2 * w * h)] ^= rnd.randrange(1, 256)
            b = bytes(b)
            kw = dict(band=rnd.choice((1, 7, 10, 16)), tile=rnd.choice((1, 8, 16, 40)), max_rows=rnd.choice((10, 40, 64)))
            self.assertEqual(cz.dirty_rects(a, b, w, h, **kw), ref_dirty(a, b, w, h, **kw), (w, h, kw))
            self.assertEqual(cz.dirty_rects(None, b, w, h, **kw), ref_dirty(None, b, w, h, **kw))
            x, y = rnd.randrange(w), rnd.randrange(h)
            for rect in ((x, y, 1, 1), (0, y, w, h - y), (x, y, rnd.randint(1, w - x), rnd.randint(1, h - y))):
                self.assertEqual(cz.crop(b, w, *rect), ref_crop(b, w, *rect), (w, h, rect))

    def test_dirty_rects_none_and_unchanged(self):
        a = frame(320, 170, 6)
        self.assertEqual(cz.dirty_rects(a, a, 320, 170), [])
        full = cz.dirty_rects(None, a, 320, 170)
        self.assertEqual(sum(rw * rh for _, _, rw, rh in full), 320 * 170)
        self.assertTrue(all(rw * rh <= cz.MAX_RECT_PIX for _, _, rw, rh in full))


class WholeLink(unittest.TestCase):
    def run_mirror(self, cyd, frames, keys=None, n=None):
        link = cz.Link(FakePort(cyd), keys)
        info, baud = cz.handshake(link, first_wait=2.0)
        src = Source(frames)
        m = cz.Mirror(link, src, info, period=0.01, follow_backlight=False, status=False)
        count = [0]

        def stop():
            count[0] += 1
            return count[0] > (n or len(frames) + 3)
        m.run(stop)
        return info, baud, m

    def test_handshake_takes_the_fastest_rate(self):
        cyd = FakeCYD()
        info, baud, _ = self.run_mirror(cyd, [frame(320, 170, 1)])
        self.assertEqual(baud, 2500000)
        self.assertEqual((info["w"], info["bar_y"], info["panel"], info["fw"]), (320, 192, "ST7789", "0.1.0"))

    def test_usb_stops_at_2_mbaud(self):
        _, baud = cz.handshake(cz.Link(FakePort(FakeCYD())), cz.USB_TOP_BAUD, first_wait=2.0)
        self.assertEqual(baud, 2000000)

    def test_falls_back_when_the_fast_rate_fails(self):
        cyd = FakeCYD(max_baud=921600, idle=0.3)   # it falls back quickly to 115200: the next rate is tried sooner
        _, baud, _ = self.run_mirror(cyd, [frame(320, 170, 1)])
        self.assertEqual(baud, 921600)

    def test_next_frame_is_read_before_the_last_is_waited_for(self):
        """0.15: frame 2 is read and encoded while the CYD decodes frame 1: its last packets are still in flight."""
        link = cz.Link(FakePort(FakeCYD()))
        info, _ = cz.handshake(link, first_wait=2.0)
        src, in_flight = Source([frame(320, 170, s) for s in range(4)]), []
        # no idle wait between frames: it takes in the replies already there (this fake CYD answers at once)
        m = cz.Mirror(link, src, info, period=0, fast_period=0, follow_backlight=False, status=False)
        read = src.read
        src.read = lambda: in_flight.append(len(m.pending)) or read()
        n = [0]
        m.run(lambda: n.__setitem__(0, n[0] + 1) or n[0] > 6)
        self.assertEqual(in_flight[0], 0)
        self.assertTrue(all(k > 0 for k in in_flight[1:4]), in_flight)
        self.assertEqual(m.frames, 4)

    def test_cyd_shows_every_frame(self):
        frames = [frame(320, 170, s) for s in range(4)]
        cyd = FakeCYD()
        self.run_mirror(cyd, frames)
        self.assertEqual(cyd.shown(320, 170), frames[-1])

    def test_small_change_sends_little(self):
        a = frame(320, 170, 1)
        b = bytearray(a)
        b[2 * (80 * 320 + 160)] ^= 0xFF
        cyd = FakeCYD()
        _, _, m = self.run_mirror(cyd, [a, bytes(b)])
        self.assertEqual(cyd.shown(320, 170), bytes(b))

    def test_nak_resends_the_whole_screen(self):
        frames = [frame(320, 170, 1), frame(320, 170, 2)]
        cyd = FakeCYD(nak_rects=1)
        self.run_mirror(cyd, frames)
        self.assertEqual(cyd.shown(320, 170), frames[-1])

    def test_keys_arrive_while_mirroring(self):
        got = []
        cyd = FakeCYD()
        frames = [frame(320, 170, s) for s in range(3)]
        orig = Source.read

        def read(src):   # the user touches OK while the second frame goes out
            if len(src.frames) == 2:
                cyd.press(6, True)
                cyd.press(6, False)
            return orig(src)
        Source.read = read
        try:
            self.run_mirror(cyd, frames, lambda k, d: got.append((k, d)))
        finally:
            Source.read = orig
        self.assertEqual(got, [(6, True), (6, False)])

    def test_narrow_screen_is_centred(self):
        f = frame(240, 135, 1)
        cyd = FakeCYD()
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0)
        n = [0]
        cz.Mirror(link, Source([f], 240, 135), info, 0.01, False, False).run(lambda: n.__setitem__(0, n[0] + 1) or n[0] > 2)
        self.assertEqual(cyd.shown(240, 135, ox=40), f)

    def test_no_cyd_gives_up(self):
        class Deaf(FakeCYD):
            def hears(self, b):
                return False
        with self.assertRaises(cz.LinkError):
            cz.handshake(cz.Link(FakePort(Deaf())), first_wait=0.6)


def spi_port(cadence, over):
    """A SpiUartPort without devices: just its encoder."""
    p = cz.SpiUartPort.__new__(cz.SpiUartPort)
    p.cadence, p.over = cadence, over
    p.table = ["".join(ch * over for ch in "0" + format(b, "08b")[::-1] + "1") for b in range(256)]
    return p


def wire(spi, cadence):
    """The MOSI line, clock by clock: with cadence 9 the controller holds the 8th bit for one more clock."""
    out = []
    for b in spi:
        bits = format(b, "08b")
        out.append(bits + (bits[-1] if cadence == 9 else ""))
    return "".join(out)


def uart_rx(line, over):
    """A UART receiver sampling each bit in its middle."""
    out, i = bytearray(), 0
    while True:
        i = line.find("0", i)
        if i < 0 or i + 10 * over > len(line):
            return bytes(out)
        bits = [line[i + over // 2 + k * over] for k in range(10)]
        assert bits[0] == "0" and bits[9] == "1", "framing error at clock %d" % i
        out.append(int("".join(bits[8:0:-1]), 2))
        i += 9 * over + over // 2   # into the stop bit, then look for the next start


def photo(w=320, h=170, seed=0):
    """Smooth gradients with noise: a wallpaper, as far as compression is concerned."""
    import numpy as np
    rnd = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w]
    r = (31 * (xx / w) + rnd.integers(0, 3, (h, w))) % 32
    g = (63 * (yy / h) + rnd.integers(0, 5, (h, w))) % 64
    b = (31 * ((xx + yy) / (w + h)) + rnd.integers(0, 3, (h, w))) % 32
    return ((r.astype(int) << 11) | (g.astype(int) << 5) | b.astype(int)).astype("<u2").tobytes()


class Encodings(unittest.TestCase):
    def mirror(self, cyd, frames, n, **kw):
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0)
        src = Source(frames)
        kw.setdefault("fast_period", 0.01)
        m = cz.Mirror(link, src, info, period=0.01, follow_backlight=False, status=False, **kw)
        count = [0]
        m.run(lambda: count.__setitem__(0, count[0] + 1) or count[0] > n)
        return m

    def test_slow_source_skips_the_fast_reads(self):
        """0.18.1: Home changes each second (its HUD): no fast reads after its changes, so the loop stays cheap."""
        for fast, few in ((True, False), (False, True)):
            src = Source([frame(320, 170, s) for s in range(2)])
            src.fast = fast
            reads, read = [], src.read
            src.read = lambda: reads.append(1) or read()
            link = cz.Link(FakePort(FakeCYD(fw="0.3.0")))
            info, _ = cz.handshake(link, first_wait=2.0)
            m = cz.Mirror(link, src, info, period=0.1, fast_period=0.01, follow_backlight=False, status=False)
            end = time.monotonic() + 0.5
            m.run(lambda: time.monotonic() > end)
            self.assertEqual(len(reads) <= 8, few, (fast, len(reads)))

    def test_zlib_is_exact_with_packets_in_flight(self):
        frames = [frame(320, 170, s) for s in range(4)]
        cyd = FakeCYD(fw="0.3.0")
        m = self.mirror(cyd, frames, 8, codec="zlib", window=2)
        self.assertEqual((m.codec, m.window), ("zlib", 2))
        self.assertEqual(cyd.shown(320, 170), frames[-1])
        self.assertIn(cz.ZRECT, cyd.types)
        self.assertNotIn(cz.RECT, cyd.types)

    def test_jpeg_colours_survive(self):
        """0.15.8: Pillow unpacks the RGB565 itself: pure red, green and blue come back as themselves."""
        enc = cz.jpeg_encoder()
        if enc is None:
            self.skipTest("needs Pillow")
        import io
        from PIL import Image
        for c565, rgb in ((0xF800, (255, 0, 0)), (0x07E0, (0, 255, 0)), (0x001F, (0, 0, 255))):
            got = Image.open(io.BytesIO(enc(struct.pack("<H", c565) * 256, 16, 16, 90))).convert("RGB").getpixel((8, 8))
            self.assertTrue(all(abs(g - w) <= 8 for g, w in zip(got, rgb)), (hex(c565), got))

    def test_video_sends_only_the_changed_rows(self):
        """0.15.8: a video frame's JPEG covers the rows that changed (whole width), not the static bars."""
        if cz.jpeg_encoder() is None:
            self.skipTest("needs Pillow")
        info = {"w": 320, "bar_y": 192, "fw": "0.15.7"}
        m = cz.Mirror(cz.Link(FakePort(FakeCYD())), Source([frame(320, 170)]), info, status=False,
                      follow_backlight=False)
        m.video_q, m.out = 50, []
        a = bytes(2 * 320 * 170)
        b = a[:2 * 320 * 40] + bytes([7]) * (2 * 320 * 50) + a[2 * 320 * 90:]   # rows 40-89 changed
        m.send_frame(a, b)
        ys = [struct.unpack_from("<2H", p)[1] for t, p, _ in m.out if t == cz.JPEG]
        self.assertEqual(ys[0], 40)
        self.assertLess(ys[-1], 90)

    def test_motion_source_goes_jpeg_at_once(self):
        """0.18.3: a source with motion (the maze) skips the change search and the zlib trial: the changed rows' span
        as JPEG at the motion quality, whatever the recent reads."""
        info = {"w": 320, "bar_y": 240, "fw": "0.15.7"}
        src = Source([frame(320, 240)], 320, 240)
        src.motion = True
        m = cz.Mirror(cz.Link(FakePort(FakeCYD())), src, info, status=False, follow_backlight=False)
        qs = []
        m.jpeg = lambda pix, w, h, q: qs.append(q) or b"J" * 100
        m.out, m.recent = [], [False] * 5
        a = bytes(2 * 320 * 240)
        b = a[:2 * 320 * 8] + bytes([7]) * (2 * 320 * 200) + a[2 * 320 * 208:]
        orig = cz.dirty_rects, cz.zlib.compress
        cz.dirty_rects = cz.zlib.compress = None   # neither may run
        try:
            m.send_frame(a, b)
        finally:
            cz.dirty_rects, cz.zlib.compress = orig
        self.assertEqual({t for t, _, _ in m.out}, {cz.JPEG})
        self.assertEqual(struct.unpack_from("<2H", m.out[0][1])[1], 8)
        self.assertEqual(set(qs), {m.motion_quality})

    def test_auto_sends_a_photo_as_jpeg_then_makes_it_exact(self):
        p = photo()
        cyd = FakeCYD(fw="0.3.0")
        m = self.mirror(cyd, [p], 60, codec="auto", refine_after=0.05)
        self.assertEqual(m.codec, "auto")
        self.assertIn(cz.JPEG, cyd.types)
        self.assertGreater(cyd.types.index(cz.ZRECT), cyd.types.index(cz.JPEG))   # the refinement came after
        self.assertEqual(cyd.shown(320, 170), p)
        self.assertIsNone(m.lossy)

    def test_auto_keeps_flat_screens_lossless(self):
        frames = [frame(320, 170, s, text=False) for s in range(3)]
        cyd = FakeCYD(fw="0.3.0")
        self.mirror(cyd, frames, 6, codec="auto")
        self.assertNotIn(cz.JPEG, cyd.types)
        self.assertEqual(cyd.shown(320, 170), frames[-1])

    def test_nak_in_a_pipelined_frame_resends_everything(self):
        frames = [frame(320, 170, 1), frame(320, 170, 2)]
        cyd = FakeCYD(fw="0.3.0", nak_rects=2)
        self.mirror(cyd, frames, 8, codec="zlib", window=3)
        self.assertEqual(cyd.shown(320, 170), frames[-1])

    def test_old_firmware_gets_rle_stop_and_wait(self):
        cyd = FakeCYD(fw="0.2.4")
        m = self.mirror(cyd, [frame(320, 170, 1)], 3, codec="auto", window=4)
        self.assertEqual((m.codec, m.window), ("rle", 1))
        self.assertEqual(cyd.shown(320, 170), frame(320, 170, 1))


class VideoFrames(unittest.TestCase):
    """0.14: a video's frames go as JPEG only, at its own quality, half size doubled on the CYD (VIEW zoom)."""

    def mirror(self, fw="0.14.0", frames=None, n=6, **src):
        cyd = FakeCYD(fw=fw)
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0)
        m = cz.Mirror(link, Source([frame(320, 170)]), info, period=0.01, fast_period=0.01, follow_backlight=False,
                      status=True, refine_after=0.01)
        m.set_source(Source(frames or [frame(160, 96, i) for i in range(3)], 160, 96), **src)
        calls = []
        m.jpeg = lambda pix, w, h, q: calls.append((len(pix), w, h, q)) or b"J%d" % q * 50   # not a real JPEG
        count = [0]
        m.run(lambda: count.__setitem__(0, count[0] + 1) or count[0] > n)
        return cyd, m, calls

    def test_half_size_is_doubled_by_the_cyd_and_all_jpeg(self):
        cyd, m, calls = self.mirror(quality=50, half=True)
        self.assertEqual((m.view_h, m.zoom, m.status, m.ox), (96, True, False, 80))
        self.assertEqual(cyd.view, struct.pack("<HB", 96, 1))   # 96 rows fill the 192-row area, 2x both ways
        self.assertEqual(set(cyd.types) - {cz.FILL}, {cz.JPEG})   # no zlib try, no lossless refinement at rest
        self.assertIsNone(m.lossy)
        self.assertEqual({(w, q) for _, w, h, q in calls}, {(160, 50)})
        self.assertEqual(sum(h for _, w, h, q in calls[:2]), 96)   # one frame: two bands of the 160x96 picture
        self.assertEqual({xy[0] for xy, _ in cyd.jpegs}, {80})   # centred: the CYD maps x 80..240 to 0..320

    def test_fill_setting_cant_undo_half(self):
        cyd, m, calls = self.mirror(quality=70, half=True, n=1)
        m.set_fill(False)   # the hook, on any settings change
        self.assertEqual((m.view_h, m.zoom), (96, True))
        m.set_source(Source([frame(320, 170)]))   # the video ends: the mode's own source
        m.set_fill(False)
        self.assertEqual((m.view_h, m.half, m.video_q, m.vid), (0, False, None, None))

    def test_normal_mirroring_unchanged(self):
        p = [frame(160, 96, 1)]
        cyd, m, calls = self.mirror(frames=p)
        self.assertNotIn(cz.JPEG, cyd.types)   # a flat screen: lossless, as before
        self.assertEqual(m.view_h, 0)

    def test_video_stats(self):
        cyd, m, calls = self.mirror(quality=50, half=True, n=1)
        m.vid = {"frames": 0, "bytes": 0, "ms": 0.0, "next": 0.0, "b0": None, "b1": None}
        cyd.busy_us = 1000000
        m._video_tick(4000, 0.05, 10.0)    # sampled
        cyd.busy_us += 30000
        m._video_tick(6000, 0.15, 11.0)    # not yet: every 2 s
        m._video_tick(5000, 0.10, 12.5)    # sampled: 2 frames since, 30 ms of CYD time
        self.assertEqual(m.video_stats(), {"frame_bytes": 5000, "frame_ms": 100.0, "cyd_ms": 15.0, "worker_ms": 7.5,
                                           "half": True, "quality": 50})

    @unittest.skipUnless(cz.jpeg_encoder(), "needs numpy and Pillow")
    def test_video_qualities_are_4_2_0(self):
        enc = cz.jpeg_encoder()
        for q in (40, 50, 70):
            j = enc(frame(160, 96), 160, 96, q)
            sof = j.index(b"\xff\xc0")
            self.assertEqual(j[sof + 11], 0x22, q)   # Y sampling 2x2, Cb/Cr 1x1: TJpgDec's 0x22


class SpiUart(unittest.TestCase):
    def test_encoder_survives_the_held_clock(self):
        data = bytes(range(256)) + os.urandom(500) + b"\x00\xff\x55\xaa" * 10
        for cadence in (8, 9):
            p = spi_port(cadence, 3)
            self.assertEqual(uart_rx(wire(p.encode(data), cadence), 3), data, cadence)

    def test_wrong_cadence_breaks(self):   # the experiment can tell the two apart
        data = os.urandom(300)
        with self.assertRaises(AssertionError):
            self.assertEqual(uart_rx(wire(spi_port(8, 3).encode(data), 9), 3), data)

    def test_max_payload_fits_one_message(self):
        p = spi_port(9, 3)
        p.max_payload = int((cz.SpiUartPort.SPI_BUF - 1 - 14 * 3 / 9) / (10 * 3 / 9)) - cz.OVERHEAD
        self.assertLessEqual(len(p.encode(os.urandom(p.max_payload + cz.OVERHEAD))), cz.SpiUartPort.SPI_BUF)

    def test_short_packet_link_splits_rects(self):
        cyd = FakeCYD()
        port = FakePort(cyd)
        port.max_payload = 1200
        link = cz.Link(port)
        info, _ = cz.handshake(link, first_wait=2.0)
        f = os.urandom(2 * 320 * 170)
        n = [0]
        sizes = []
        orig = link.request

        def spy(t, p=b"", want=cz.ACK, timeout=1.0):
            sizes.append(len(p))
            return orig(t, p, want, timeout)
        link.request = spy
        cz.Mirror(link, Source([f]), info, 0.01, False, False).run(lambda: n.__setitem__(0, n[0] + 1) or n[0] > 2)
        self.assertEqual(cyd.shown(320, 170), f)
        self.assertLessEqual(max(sizes), 1200)


def proto_h():
    with open(os.path.join(os.path.dirname(__file__), "..", "firmware", "src", "cydproto.h")) as f:
        return f.read()


class Keys(unittest.TestCase):
    def test_keymap_matches_the_firmware_ids(self):
        src = proto_h()
        import re
        ids = {int(v) for v in re.findall(r"#define CYD_K_\w+ (\d+)", src)}
        self.assertEqual(ids, set(cz.KEYMAP))

    def test_types_match_the_firmware(self):
        src = proto_h()
        import re
        for name in ("HELLO", "PING", "RECT", "FILL", "BACKLIGHT", "STATUS", "HELLO_ACK", "PONG", "ACK", "NAK", "KEY",
                     "WIFI_SET", "WIFI_GET", "WIFI_INFO", "SCAN", "TOUCH_MODE", "SCAN_RESULT", "TOUCH", "MONITOR",
                     "FRAME", "MON_STATS", "MON_FETCH", "MON_INFO", "MON_DATA", "MON_INFO_R", "DIAG", "DIAG_R", "BAR"):
            m = re.search(r"#define CYD_%s (0x[0-9A-Fa-f]+)" % name, src)
            self.assertEqual(int(m.group(1), 16), getattr(cz, name), name)
        self.assertEqual(int(re.search(r"#define CYD_MAX_PAYLOAD (\d+)", src).group(1)), cz.MAX_PAYLOAD)
        self.assertEqual(int(re.search(r"#define CYD_TCP_PORT (\d+)", src).group(1)), cz.TCP_PORT)
        self.assertEqual(int(re.search(r"#define CYD_TOKEN_LEN (\d+)", src).group(1)), cz.TOKEN_LEN)
        self.assertEqual(int(re.search(r"#define CYD_MAX_REPLY (\d+)", src).group(1)), cz.MAX_REPLY)
        self.assertEqual(int(re.search(r"#define CYD_MAX_SEND (\d+)", src).group(1)), cz.MAX_SEND)
        self.assertEqual(int(re.search(r"#define CYD_MON_FULL (\d+)", src).group(1)), cz.MON_FULL)
        # a FRAME with one whole snap-length frame fits
        self.assertLessEqual(1 + 10 + int(re.search(r"#define CYD_MON_SNAP (\d+)", src).group(1)), cz.MAX_SEND)
        self.assertEqual(int(re.search(r"#define CYD_MON_STORE (\d+)", src).group(1)), cz.MON_STORE)
        # and a MON_DATA with one (offset, more, the record)
        self.assertLessEqual(5 + 10 + int(re.search(r"#define CYD_MON_SNAP (\d+)", src).group(1)), cz.MAX_SEND)


if __name__ == "__main__":
    unittest.main()


class GrovePower(unittest.TestCase):
    """The service switches the Grove 5V off again when it switched it on: setting off, link USB, or service stop."""

    def setUp(self):
        import tempfile
        self.d = tempfile.mkdtemp()
        for n in ("grove_5v_out", "grove_fun"):
            os.makedirs(os.path.join(self.d, n))
        self.set("grove_5v_out", "0")
        self.old, cz.LEDS = cz.LEDS, os.path.join(self.d, "%s", "brightness")
        self.svc = cz.Service.__new__(cz.Service)
        self.svc.grove_powered = False
        self.svc.cfg = cz.Settings(os.path.join(self.d, "settings.conf"))
        self.sleep, cz.time.sleep = cz.time.sleep, lambda s: None

    def tearDown(self):
        cz.LEDS, cz.time.sleep = self.old, self.sleep

    def set(self, n, v):
        with open(os.path.join(self.d, n, "brightness"), "w") as f:
            f.write(v)

    def get(self, n):
        with open(os.path.join(self.d, n, "brightness")) as f:
            return f.read()

    def test_on_then_released(self):
        self.svc.cfg.values["setup"] = "grove"
        self.svc.grove_setup()
        self.assertEqual(self.get("grove_5v_out"), "1")
        self.svc.grove_release("test")
        self.assertEqual(self.get("grove_5v_out"), "0")

    def test_a_5v_already_on_is_left_alone(self):
        self.set("grove_5v_out", "1")   # the user (or jbweb) turned it on: not ours to turn off
        self.svc.cfg.values["setup"] = "grove"
        self.svc.grove_setup()
        self.svc.grove_release("test")
        self.assertEqual(self.get("grove_5v_out"), "1")


    def test_the_kernels_255_is_on(self):
        self.set("grove_5v_out", "255")   # what the kernel reports for an LED switched on
        self.svc.cfg.values["setup"] = "grove"
        with self.assertNoLogs(cz.log, "INFO"):   # not "Grove 5V on": it already was
            self.svc.grove_setup()
        self.assertFalse(self.svc.grove_powered)
        self.assertEqual(self.get("grove_5v_out"), "255")   # not rewritten
        self.assertEqual([cz.led_on(v) for v in ("255", "1", "0", "", None)], [True, True, False, False, False])

    def test_usb_and_wifi_leave_the_5v_as_found(self):
        for setup in ("usb", "wifi"):
            self.svc.cfg.values["setup"] = setup
            self.svc.grove_setup()
            self.assertEqual(self.get("grove_5v_out"), "0")
            self.assertFalse(self.svc.grove_powered)
        self.svc.cfg.values["setup"] = "grove_wifi"
        self.svc.grove_setup()
        self.assertEqual(self.get("grove_5v_out"), "1")


class FullScreen(unittest.TestCase):
    def test_no_key_bar_gives_the_whole_screen(self):
        info, _ = cz.handshake(cz.Link(FakePort(FakeCYD())), first_wait=2.0, flags=cz.HELLO_NO_BAR)
        self.assertEqual(info["bar_y"], 240)

    def test_key_bar_kept_by_default(self):
        info, _ = cz.handshake(cz.Link(FakePort(FakeCYD())), first_wait=2.0)
        self.assertEqual(info["bar_y"], 192)

    def test_no_status_line_centres_the_picture(self):
        cyd = FakeCYD()
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0, flags=cz.HELLO_NO_BAR)
        m = cz.Mirror(link, Source([frame(320, 170, 1)]), info, period=0.01, follow_backlight=False, status=True)
        m.set_status(False)
        self.assertEqual(m.oy, (240 - 170) // 2)
        m.set_status(True)
        self.assertEqual(m.oy, 0)


class BundledFirmware(unittest.TestCase):
    """--update-firmware: over the link for firmware 0.6+, else esptool over USB; refuses on battery."""

    def setUp(self):
        import tempfile
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "VERSION"), "w") as f:
            f.write("0.7.0\n")
        for b in cz.BOARDS:
            os.makedirs(os.path.join(self.d, b))
            for _, n in cz.FLASH_PARTS:
                with open(os.path.join(self.d, b, n), "wb") as f:
                    f.write(b"\x01" * 100)
        self.cfg = cz.Settings(os.path.join(self.d, "settings.conf"))
        self.lines = []
        self.saved = (cz.battery, cz.usb_ports, cz.Serial, cz.shutil.which)
        cz.battery = lambda: (80, False, 300)
        cz.shutil.which = lambda t: "/usr/bin/" + t

    def tearDown(self):
        cz.battery, cz.usb_ports, cz.Serial, cz.shutil.which = self.saved

    def run_update(self, **kw):
        return cz.update_firmware(self.cfg, fw_dir=self.d, out=self.lines.append, **kw)

    def test_board_by_panel(self):
        self.assertEqual(cz.board_for("auto", "ST7789"), "cyd2usb")
        self.assertEqual(cz.board_for("auto", "ILI9341"), "cyd")
        self.assertEqual(cz.board_for("cyd2usb-ili", "ST7789"), "cyd2usb-ili")

    def test_refuses_on_battery(self):
        cz.battery = lambda: (80, True, -300)
        self.assertEqual(self.run_update(), 3)
        self.assertIn("battery", self.lines[-1])

    def test_no_firmware_in_the_package(self):
        os.remove(os.path.join(self.d, "VERSION"))
        self.assertEqual(self.run_update(), 2)

    def test_over_the_link_when_the_cyd_answers(self):
        cyd = FakeCYD()
        cyd.fw = "0.6.1"
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]
        cz.Serial = lambda p: FakePort(cyd)
        sent = []
        old, cz.ota = cz.ota, lambda link, image: sent.append(len(image))
        try:
            self.assertEqual(self.run_update(), 0)
        finally:
            cz.ota = old
        self.assertEqual(sent, [100])
        self.assertTrue(self.lines[-1].startswith("OK"))

    def test_flashes_over_usb_when_nothing_answers(self):
        self.cfg.values["board"] = "cyd2usb"
        self.cfg.values["link"] = "usb"
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]

        def no_port(p):
            raise OSError("busy")
        cz.Serial = no_port
        ran = []
        rc = self.run_update(run=lambda args, **k: ran.append(args) or types.SimpleNamespace(returncode=0, stdout="", stderr=""))
        self.assertEqual(rc, 0)
        self.assertIn("write_flash", ran[0])
        self.assertEqual(ran[0][-1], os.path.join(self.d, "cyd2usb", "firmware.bin"))

    def test_unknown_board_without_an_answer_asks_for_it(self):
        self.cfg.values["link"] = "usb"
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]

        def no_port(p):
            raise OSError("busy")
        cz.Serial = no_port
        self.assertEqual(self.run_update(), 1)
        self.assertIn("choose its board", self.lines[-1])


class Fill(unittest.TestCase):
    def mirror(self, fw):
        cyd = FakeCYD(fw=fw)
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0, flags=cz.HELLO_NO_BAR)
        return cz.Mirror(link, Source([frame(320, 170, 1)]), info, period=0.01, follow_backlight=False, status=True)

    def test_fill_asks_the_cyd_to_stretch_and_drops_the_status_line(self):
        m = self.mirror("0.7.1")
        m.set_fill(True)
        m.set_status(True)
        self.assertEqual((m.view_h, m.status, m.oy), (170, False, 0))
        m.set_fill(False)
        m.set_status(True)
        self.assertEqual((m.view_h, m.status), (0, True))

    def test_zoom_needs_0_7_2(self):
        m = self.mirror("0.7.2")
        m.set_fill("zoom")
        self.assertEqual((m.view_h, m.zoom), (170, True))
        m = self.mirror("0.7.1")
        m.set_fill("zoom")
        self.assertEqual((m.view_h, m.zoom), (0, False))

    def test_older_firmware_stays_1_to_1(self):
        m = self.mirror("0.7.0")
        m.set_fill(True)
        self.assertEqual(m.view_h, 0)


class BenchAll(unittest.TestCase):
    def test_runs_each_encoding_and_saves(self):
        import tempfile
        cyd = FakeCYD(fw="0.7.2")
        saved = (cz.usb_ports, cz.Serial)
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]
        cz.Serial = lambda p: FakePort(cyd)
        cfg = cz.Settings(os.path.join(tempfile.mkdtemp(), "s.conf"))
        cfg.values["link"] = "usb"
        out, path = [], os.path.join(tempfile.mkdtemp(), "bench.txt")
        try:
            rc = cz.bench_all(cfg, secs=0.2, source=Source([frame(320, 170, 1)]), out=out.append, save=path)
        finally:
            cz.usb_ports, cz.Serial = saved
        self.assertEqual(rc, 0)
        self.assertTrue(any(l.startswith("BENCH Lossless") for l in out))
        self.assertEqual(out[-1], "OK benchmark done")
        with open(path) as f:
            self.assertIn("BENCH Lossless", f.read())


class TcpCYD:
    """FakeCYD behind a local TCP server, as the firmware's Wi-Fi link: the token first (a wrong one closes the
    connection), then the same packets both ways."""

    def __init__(self, cyd, token):
        import socket
        import threading
        self.cyd, self.token, self.refused = cyd, token, 0
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.stop = False
        self.t = threading.Thread(target=self.serve, daemon=True)
        self.t.start()

    def serve(self):
        import select
        while not self.stop:
            if not select.select([self.srv], [], [], 0.05)[0]:
                continue
            c, _ = self.srv.accept()
            got = b""
            while len(got) < cz.TOKEN_LEN:
                d = c.recv(cz.TOKEN_LEN - len(got))
                if not d:
                    break
                got += d
            if got != self.token:
                self.refused += 1
                c.close()
                continue
            try:
                while not self.stop:
                    if select.select([c], [], [], 0.005)[0]:
                        d = c.recv(65536)
                        if not d:
                            break
                        self.cyd.receive(d)
                    out, self.cyd.out = self.cyd.out, []
                    if out:
                        c.sendall(b"".join(p for _, p in out))
            except OSError:
                pass
            c.close()

    def close(self):
        self.stop = True
        self.t.join(2)
        self.srv.close()


class WifiLink(unittest.TestCase):
    TOKEN = bytes(range(16))

    def setUp(self):
        self.cyd = FakeCYD(fw="0.8.0")
        self.server = TcpCYD(self.cyd, self.TOKEN)

    def tearDown(self):
        self.server.close()

    def link(self, token=TOKEN, on_key=None):
        port = cz.TcpPort("127.0.0.1", token, self.server.port)
        self.addCleanup(port.close)
        return cz.Link(port, on_key)

    def test_token_accepted_and_frames_mirrored(self):
        link = self.link()
        info, _ = cz.handshake(link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,))
        self.assertEqual(info["fw"], "0.8.0")
        frames = [frame(320, 170, s) for s in range(3)]
        n = [0]
        cz.Mirror(link, Source(frames), info, period=0.01, follow_backlight=False, status=False,
                  codec="zlib").run(lambda: n.__setitem__(0, n[0] + 1) or n[0] > 6)
        self.assertEqual(self.cyd.shown(320, 170), frames[-1])
        self.assertIn(cz.ZRECT, self.cyd.types)

    def test_wrong_token_is_refused(self):
        link = self.link(token=b"\xff" * 16)
        with self.assertRaises(cz.LinkError):
            cz.handshake(link, cz.BASE_BAUD, first_wait=0.5, bauds=(cz.BASE_BAUD,))
        self.assertEqual(self.server.refused, 1)
        self.assertNotIn(cz.HELLO, self.cyd.log)

    def test_keys_come_back_over_tcp(self):
        got = []
        link = self.link(on_key=lambda k, d: got.append((k, d)))
        cz.handshake(link, cz.BASE_BAUD, first_wait=2.0, bauds=(cz.BASE_BAUD,))
        self.cyd.press(3, True)
        self.cyd.press(3, False)
        deadline = time.monotonic() + 2
        while len(got) < 2 and time.monotonic() < deadline:
            link.pump(0.05)
        self.assertEqual(got, [(3, True), (3, False)])


class WifiPackets(unittest.TestCase):
    def test_wifi_set_packing(self):
        tok = bytes(range(16))
        self.assertEqual(cz.wifi_set_payload("home", "p#ss w", tok), b"\x04home\x06p#ss w" + tok)
        self.assertEqual(cz.wifi_set_payload("", "x", tok)[:1], b"\x00")   # forget
        with self.assertRaises(ValueError):
            cz.wifi_set_payload("x" * 33, "", tok)
        with self.assertRaises(ValueError):
            cz.wifi_set_payload("ok", "", b"short")

    def test_wifi_info_parsing(self):
        p = bytes([2, 10, 0, 0, 42]) + struct.pack("<b", -61) + b"\x04home" + b"\x0acyd-0a0b0c"
        self.assertEqual(cz.parse_wifi_info(p), {"state": "connected", "ip": "10.0.0.42", "rssi": -61,
                                                 "ssid": "home", "name": "cyd-0a0b0c"})
        self.assertEqual(cz.parse_wifi_info(bytes(7))["state"], "off")


class WifiSettings(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.path = os.path.join(tempfile.mkdtemp(), "cydscreen", "settings.conf")

    @unittest.skipUnless(os.name == "posix", "file modes")
    def test_settings_file_is_created_0600(self):
        cz.Settings(self.path).save(wifi_pass="secret")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    @unittest.skipUnless(os.name == "posix", "file modes")
    def test_an_existing_file_becomes_0600(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            f.write("mode=extend\n")
        os.chmod(self.path, 0o644)
        cz.Settings(self.path).save(cyd_ip="10.0.0.2")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_home_settings(self):   # rev 3: Customise Home's lists, with their defaults
        c = cz.Settings(self.path)
        c.load()
        self.assertEqual([c.get(k) for k in ("home_stats", "home_actions", "app_order", "app_pins", "app_recent")],
                         ["cpu,temp,mem", "hotspot,tailscale,app:jumpbox,app:linkprobe", "az", "", ""])
        c.save(home_stats="load,uptime,none", app_pins="gps")
        c = cz.Settings(self.path)
        c.load()
        self.assertEqual((c.get("home_stats"), c.get("app_pins")), ("load,uptime,none", "gps"))

    def test_save_keeps_the_rest_and_a_hash_in_a_password(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            f.write("# my notes\nsetup=grove\nmode = extend\nwifi_pass=old\n")   # has a setup: load() leaves the file alone
        s = cz.Settings(self.path)
        s.save(wifi_pass="a#b=c", wifi_ssid="home")
        t = cz.Settings(self.path)
        t.load()
        self.assertEqual((t.get("mode"), t.get("wifi_pass"), t.get("wifi_ssid")), ("extend", "a#b=c", "home"))
        with open(self.path) as f:
            self.assertIn("# my notes", f.read())
        self.assertFalse(s.load())   # its own write is not a change


class WifiService(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.svc = cz.Service.__new__(cz.Service)
        self.svc.cfg = cz.Settings(os.path.join(tempfile.mkdtemp(), "settings.conf"))
        self.svc.status = {}
        self.saved = cz.usb_ports
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]

    def tearDown(self):
        cz.usb_ports = self.saved

    def test_candidates_per_setup(self):
        v = self.svc.cfg.values
        v["cyd_ip"] = "10.0.0.5"
        for setup, want in (("grove", [(cz.GROVE_PORT, "grove")]), ("usb", [("/dev/ttyUSB0", "usb")]),
                            ("grove_wifi", [(cz.GROVE_PORT, "grove")]), ("wifi", [("wifi:10.0.0.5", "wifi")])):
            v["setup"] = setup
            self.assertEqual(self.svc.candidates(), want, setup)
        v.update(setup="wifi", cyd_ip="")
        self.assertEqual(self.svc.candidates(), [])   # no address learned yet: nothing to try

    def test_p4_screen_on_usb_goes_first(self):
        # the P4 board's Screen app as a USB network card: it answers there or on its Wi-Fi, whichever is chosen on it
        v = self.svc.cfg.values
        v.update(setup="wifi", cyd_ip="10.0.0.5", cyd_name="p4")
        net = tempfile.mkdtemp()
        for name, mac in (("eth0", "02:11:22:33:44:55"), ("usb0", "02:50:34:00:00:02")):
            os.mkdir(os.path.join(net, name))
            with open(os.path.join(net, name, "address"), "w") as f:
                f.write(mac + "\n")
        with mock.patch.object(cz, "NET_DIR", net):
            self.assertEqual(self.svc.candidates(), [("wifi:169.254.7.1", "wifi"), ("wifi:10.0.0.5", "wifi")])
            v["cyd_ip"] = ""
            self.assertEqual(self.svc.candidates(), [("wifi:169.254.7.1", "wifi")])
            v["setup"] = "grove"
            self.assertEqual(self.svc.candidates(), [(cz.GROVE_PORT, "grove")])
        # nobody there (Wi-Fi chosen on the board): no look-up by name, which would take seconds and change cyd_ip
        v.update(setup="wifi", cyd_ip="10.0.0.5", wifi_token="00" * 16)
        with mock.patch.object(cz, "TcpPort", side_effect=OSError("refused")) as tcp, \
                mock.patch.object(cz, "avahi_resolve", return_value="10.0.0.9") as look:
            with self.assertRaises(OSError):
                self.svc.open_wifi("wifi:169.254.7.1")
            self.assertEqual((tcp.call_count, look.call_count, v["cyd_ip"]), (1, 0, "10.0.0.5"))

    def test_p4_screen_on_usb_is_called_usb(self):
        self.assertEqual(cz.connected_text("wifi", "", {"ip": "169.254.7.1"}), "USB")
        self.assertIn("10.0.0.5", cz.connected_text("wifi", "", {"ip": "10.0.0.5"}))

    def wired(self, setup="grove", fw="0.12.0"):
        cyd = FakeCYD(fw=fw)
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0)
        svc = self.svc
        svc.info, svc.kind, svc.wifi_at, svc.wifi_net = info, "grove", 0.0, None
        svc.cfg.values.update(setup=setup, wifi_ssid="home", wifi_pass="pw")
        return cyd, types.SimpleNamespace(link=link)

    def test_grove_turns_the_radio_off_keeping_the_network(self):
        cyd, m = self.wired("grove")
        self.svc.wifi_tick(m, 100.0)
        token = self.svc.cfg.get("wifi_token")
        self.assertRegex(token, "^[0-9a-f]{32}$")
        self.assertEqual(cyd.wifi_sets, [(("home", "pw", bytes.fromhex(token)), True)])   # once, with the flag
        self.svc.wifi_tick(m, 101.0)
        self.svc.wifi_tick(m, 120.0)
        self.assertEqual(len(cyd.wifi_sets), 1)   # then not again
        self.assertEqual(self.svc.status["wifi_state"], "off")

    def test_no_wifi_set_when_the_cyd_already_has_it(self):
        cyd, m = self.wired("grove")
        token = "ab" * 16
        self.svc.cfg.values.update(wifi_token=token, wifi_handed=__import__("hashlib").sha256(
            "\0".join(("home", "pw", token)).encode()).hexdigest())
        cyd.wifi, cyd.wifi_off = ("home", "pw", bytes.fromhex(token)), True   # saved, radio off
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual(cyd.log.count(cz.WIFI_SET), 0)

    def test_a_password_changed_before_a_restart_is_handed_over_on_the_next_link(self):
        cyd, m = self.wired("grove")
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual(len(cyd.wifi_sets), 1)
        self.svc.cfg.values["wifi_pass"] = "new"   # edited while the service was stopped
        self.svc.wifi_net = None                   # a new session: nothing remembered in memory
        self.svc.wifi_tick(m, 200.0)
        self.assertEqual(cyd.wifi[:2], ("home", "new"))
        self.assertNotIn("new", self.svc.cfg.get("wifi_handed"))
        self.svc.wifi_net = None
        self.svc.wifi_tick(m, 300.0)
        self.assertEqual(len(cyd.wifi_sets), 2)    # same again: not sent

    def test_radio_on_with_the_same_network_is_turned_off_on_grove_not_on_grove_wifi(self):
        cyd, m = self.wired("grove")
        cyd.wifi, cyd.wifi_off = ("home", "pw", bytes(16)), False   # joined
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual([off for _, off in cyd.wifi_sets], [True])
        cyd2, m2 = self.wired("grove_wifi")
        cyd2.wifi, cyd2.wifi_off = ("home", "pw", bytes(16)), False
        self.svc.wifi_tick(m2, 100.0)
        self.assertEqual(cyd2.log.count(cz.WIFI_SET), 0)
        self.assertEqual((self.svc.cfg.get("cyd_ip"), self.svc.cfg.get("cyd_name")), ("192.0.2.7", "cyd-a1b2c3"))

    def test_network_handed_over_again_when_the_cyd_lost_it(self):
        cyd, m = self.wired("usb")
        cyd.wifi = None   # forgotten (an empty SSID is reported)
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual(len(cyd.wifi_sets), 1)
        self.assertEqual(cyd.wifi_sets[0][0][0], "home")

    def test_grove_wifi_hands_the_network_over_with_the_radio_on(self):
        cyd, m = self.wired("grove_wifi")
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual([(w[0], off) for w, off in cyd.wifi_sets], [("home", False)])

    def test_a_new_password_is_handed_over_and_clearing_forgets(self):
        cyd, m = self.wired("grove")
        self.svc.wifi_tick(m, 100.0)
        self.svc.cfg.values["wifi_pass"] = "new"
        self.svc.wifi_tick(m, 101.0)
        self.assertEqual(cyd.wifi[:2], ("home", "new"))
        self.svc.cfg.values["wifi_ssid"] = ""
        self.svc.wifi_tick(m, 102.0)
        self.assertIsNone(cyd.wifi)   # the fields cleared: forgotten

    def test_old_firmware_on_grove_forgets_instead_of_joining_then_gets_the_network_kept_off(self):
        cyd, m = self.wired("grove", fw="0.11.1")
        cyd.wifi, cyd.wifi_off = ("home", "pw", bytes(16)), False   # it would be joined
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual(cyd.wifi_sets, [(None, False)])   # a forget, not a join
        self.assertEqual(self.svc.cfg.get("wifi_handed"), "")
        self.svc.wifi_net = None
        self.svc.wifi_tick(m, 200.0)
        self.assertEqual(len(cyd.wifi_sets), 1)   # nothing more while it is old
        cyd.fw = "0.12.0"   # updated: the same CYD, linked again
        self.svc.info, self.svc.wifi_net = dict(self.svc.info, fw="0.12.0"), None
        self.svc.wifi_tick(m, 300.0)
        self.assertEqual([(w[0], off) for w, off in cyd.wifi_sets[1:]], [("home", True)])

    def test_old_firmware_on_grove_wifi_still_gets_the_network(self):
        cyd, m = self.wired("grove_wifi", fw="0.11.0")
        self.svc.wifi_tick(m, 100.0)
        self.assertEqual([(w[0], off) for w, off in cyd.wifi_sets], [("home", False)])


NETS = [("aa:bb:cc:00:00:01", -70, 6, 3, "home"), ("aa:bb:cc:00:00:02", -40, 1, 0, "cafe \"free\""),
        ("aa:bb:cc:00:00:03", -55, 11, 7, "x" * 32), ("aa:bb:cc:00:00:04", -90, 13, 4, ""),
        ("aa:bb:cc:00:00:05", -60, 36, 99, "five")]


def linked_cyd(fw="0.9.0", dev=None, **cb):
    cyd = dev or FakeCYD(fw=fw)
    link = cz.Link(FakePort(cyd), **cb)
    info, _ = cz.handshake(link, first_wait=2.0)
    return cyd, link, info


def pump_until(link, cond, secs=2.0):
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        link.pump(0.02)


class SetBar(unittest.TestCase):
    """Firmware 0.15.10: the key bar on or off without a HELLO."""

    def test_set_bar_new_firmware(self):
        cyd, link, info = linked_cyd(fw="0.15.10")
        self.assertTrue(cz.set_bar(link, info, False))
        self.assertEqual(cyd.bars, [b"\x00"])
        self.assertEqual(info["bar_y"], 240)
        self.assertTrue(cz.set_bar(link, info, True))
        self.assertEqual((cyd.bars[-1], info["bar_y"]), (b"\x01", 192))

    def test_set_bar_old_firmware(self):
        cyd, link, info = linked_cyd(fw="0.15.9")
        self.assertFalse(cz.set_bar(link, info, False))
        self.assertFalse(getattr(cyd, "bars", []))
        self.assertEqual(info["bar_y"], 192)


class Radios(unittest.TestCase):
    """Firmware 0.9: the CYD's Wi-Fi scan and raw touch."""

    def test_scan_results_across_packets_are_reassembled(self):
        got = []
        cyd, link, _ = linked_cyd(on_scan=lambda what, nets: got.append((what, nets)))
        cyd.networks, cyd.per_packet = NETS, 2   # three packets
        link.request(cz.SCAN, struct.pack("<BH", cz.SCAN_WIFI, 200))
        pump_until(link, lambda: got)
        self.assertEqual(len(got), 1)
        what, nets = got[0]
        self.assertEqual(what, cz.SCAN_WIFI)
        self.assertEqual([(n["bssid"], n["rssi"], n["channel"], n["ssid"]) for n in nets],
                         [(b, r, c, s) for b, r, c, _, s in NETS])
        self.assertEqual([n["auth"] for n in nets], ["WPA2", "open", "WPA2/WPA3", "WPA/WPA2", "99"])

    def test_empty_scan_is_one_packet(self):
        got = []
        cyd, link, _ = linked_cyd(on_scan=lambda what, nets: got.append(nets))
        link.request(cz.SCAN, struct.pack("<BH", cz.SCAN_WIFI, 200))
        pump_until(link, lambda: got)
        self.assertEqual(got, [[]])

    def test_failed_scan_is_none(self):
        got = []
        cyd, link, _ = linked_cyd(on_scan=lambda what, nets: got.append(nets))
        cyd.scan_fails = True
        link.request(cz.SCAN, struct.pack("<BH", cz.SCAN_WIFI, 200))
        pump_until(link, lambda: got)
        self.assertEqual(got, [None])

    def test_touch_callback(self):
        got = []
        cyd, link, _ = linked_cyd(on_touch=lambda x, y, d: got.append((x, y, d)))
        cyd.touch(300, 100, 1)
        cyd.touch(301, 102, 1)
        cyd.touch(301, 102, 0)
        pump_until(link, lambda: len(got) == 3)
        self.assertEqual(got, [(300, 100, True), (301, 102, True), (301, 102, False)])

    def test_scan_wifi_prints_networks(self):
        cyd = FakeCYD(fw="0.9.0")
        cyd.networks = NETS
        saved = (cz.usb_ports, cz.Serial)
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]
        cz.Serial = lambda p: FakePort(cyd)
        cfg = cz.Settings(os.path.join(__import__("tempfile").mkdtemp(), "s.conf"))
        cfg.values["link"] = "usb"
        out = []
        try:
            rc = cz.scan_wifi(cfg, out=out.append)
        finally:
            cz.usb_ports, cz.Serial = saved
        self.assertEqual(rc, 0)
        self.assertEqual(out[0], 'WIFI aa:bb:cc:00:00:02 -40 1 open cafe "free"')
        self.assertEqual(out[-2], "WIFI aa:bb:cc:00:00:04 -90 13 WPA/WPA2 ")
        self.assertEqual(out[-1], "OK 5 networks")

    def test_scan_wifi_needs_0_9(self):
        cyd = FakeCYD(fw="0.8.0")
        saved = (cz.usb_ports, cz.Serial)
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]
        cz.Serial = lambda p: FakePort(cyd)
        cfg = cz.Settings(os.path.join(__import__("tempfile").mkdtemp(), "s.conf"))
        cfg.values["link"] = "usb"
        out = []
        try:
            self.assertEqual(cz.scan_wifi(cfg, out=out.append), 1)
        finally:
            cz.usb_ports, cz.Serial = saved
        self.assertTrue(out[-1].startswith("FAIL"))
        self.assertNotIn(cz.SCAN, cyd.log)


class ScanService(unittest.TestCase):
    """The request file: the service asks the CYD on its live link and writes scan.json."""

    def setUp(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.saved = (cz.SCAN_REQUEST, cz.SCAN_PATH)
        cz.SCAN_REQUEST, cz.SCAN_PATH = os.path.join(d, "scan.request"), os.path.join(d, "scan.json")
        self.svc = cz.Service.__new__(cz.Service)
        self.svc.cfg = cz.Settings(os.path.join(d, "settings.conf"))
        self.svc.status, self.svc.scan_asked, self.svc.scan_check_at, self.svc.touch_sent = {}, 0, 0.0, False

    def tearDown(self):
        cz.SCAN_REQUEST, cz.SCAN_PATH = self.saved

    def link(self, fw="0.9.0"):
        cyd, link, info = linked_cyd(fw, on_touch=self.svc.on_touch, on_scan=self.svc.on_scan)
        self.svc.info = info
        return cyd, link, types.SimpleNamespace(link=link)

    def touch_request(self):
        with open(cz.SCAN_REQUEST, "w"):
            pass

    def read(self):
        import json
        with open(cz.SCAN_PATH) as f:
            return json.load(f)

    def test_request_file_writes_scan_json(self):
        cyd, link, m = self.link()
        cyd.networks = NETS
        self.svc.scan_tick(m, 100.0)
        self.assertNotIn(cz.SCAN, cyd.log)   # no request: nothing asked
        self.touch_request()
        self.svc.scan_tick(m, 101.0)
        pump_until(link, lambda: os.path.exists(cz.SCAN_PATH))
        j = self.read()
        self.assertEqual([n["rssi"] for n in j["networks"]], [-40, -55, -60, -70, -90])   # strongest first
        self.assertEqual(j["networks"][0]["ssid"], 'cafe "free"')
        self.assertLess(abs(j["at"] - time.time()), 5)
        self.assertNotIn("error", j)
        self.assertGreater(os.stat(cz.SCAN_PATH).st_mtime_ns, os.stat(cz.SCAN_REQUEST).st_mtime_ns - 1)
        with open(cz.SCAN_PATH) as f:   # one network per line, for the C app
            self.assertEqual(sum(1 for l in f if '"bssid"' in l), 5)
        self.svc.scan_tick(m, 102.0)
        self.assertEqual(cyd.log.count(cz.SCAN), 1)   # answered: not asked again

    def test_old_firmware_writes_an_error(self):
        cyd, link, m = self.link("0.8.0")
        self.touch_request()
        self.svc.scan_tick(m, 100.0)
        j = self.read()
        self.assertEqual(j["networks"], [])
        self.assertIn("0.9", j["error"])
        self.assertNotIn(cz.SCAN, cyd.log)

    def test_touch_setting_and_status(self):
        cyd, link, m = self.link()
        self.svc.touch_tick(m)
        self.assertNotIn(cz.TOUCH_MODE, cyd.log)   # default off: the CYD already is
        self.svc.cfg.values["touch"] = "on"
        self.svc.touch_tick(m)
        self.assertEqual(cyd.touch_mode, 1)
        cyd.touch(10, 20, 1)
        pump_until(link, lambda: "touch_x" in self.svc.status)
        self.assertEqual((self.svc.status["touch_x"], self.svc.status["touch_y"], self.svc.status["touch_down"]),
                         (10, 20, 1))

    def test_settings_and_candidates_unaffected(self):
        self.assertEqual(cz.DEFAULTS["touch"], "off")
        for k in ("mode", "link", "wifi"):
            self.assertIn(k, cz.DEFAULTS)
        self.assertNotIn("touch", cz.RELINK)
        saved = cz.usb_ports
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]
        try:
            self.svc.cfg.values["touch"] = "on"
            self.assertEqual(self.svc.candidates(), [(cz.GROVE_PORT, "grove")])
        finally:
            cz.usb_ports = saved


# ---- Wi-Fi monitor (firmware 0.10): hand-built 802.11 frames ----
def mac(s):
    return bytes.fromhex(s.replace(":", ""))


BCAST = "ff:ff:ff:ff:ff:ff"


def ie(tag, v):
    return bytes([tag, len(v)]) + v


def beacon(bssid, ssid, ch, probe_resp=False):
    return (bytes([0x50 if probe_resp else 0x80, 0, 0, 0]) + mac(BCAST) + mac(bssid) + mac(bssid) + b"\0\0" +
            bytes(12) + ie(0, ssid.encode()) + ie(1, b"\x82\x84") + ie(3, bytes([ch])))


def probe_req(client, ssid):
    return bytes([0x40, 0, 0, 0]) + mac(BCAST) + mac(client) + mac(BCAST) + b"\0\0" + ie(0, ssid.encode())


def deauth(bssid, client, disassoc=False):
    return bytes([0xA0 if disassoc else 0xC0, 0, 0, 0]) + mac(client) + mac(bssid) + mac(bssid) + b"\0\0\x07\x00"


def data(bssid, client, to_ap=True):
    a1, a2 = (bssid, client) if to_ap else (client, bssid)
    return bytes([0x08, 1 if to_ap else 2, 0, 0]) + mac(a1) + mac(a2) + mac("02:00:00:00:00:99") + b"\0\0"


AP1, AP2, EVIL = "aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02", "12:34:56:00:00:01"
PHONE, LAPTOP = "dc:a6:32:11:22:33", "f0:18:98:44:55:66"


def fr(d, t=0.0, ch=6, rssi=-50):
    return {"t": t, "channel": ch, "rssi": rssi, "len": len(d), "data": d}


def read_pcap(path):
    with open(path, "rb") as f:
        b = f.read()
    magic, vmaj, vmin, _, _, snap, linktype = struct.unpack_from("<IHHiIII", b)
    recs, i = [], 24
    while i < len(b):
        sec, usec, incl, orig = struct.unpack_from("<IIII", b, i)
        body = b[i + 16:i + 16 + incl]
        assert len(body) == incl, "record cut short"
        ver, _, rtlen, present = struct.unpack_from("<BBHI", body)
        recs.append({"t": sec + usec / 1e6, "orig": orig, "rtlen": rtlen, "present": present,
                     "freq": struct.unpack_from("<H", body, 8)[0], "rssi": struct.unpack_from("<b", body, 12)[0],
                     "data": body[rtlen:]})
        i += 16 + incl
    return (magic, vmaj, vmin, snap, linktype), recs


class Summarise(unittest.TestCase):
    def test_aps_clients_associations_and_channels(self):
        s = cz.summarise([fr(beacon(AP1, "home", 6), rssi=-40), fr(beacon(AP2, "cafe", 11, True), ch=11, rssi=-70),
                          fr(probe_req(PHONE, "home")), fr(probe_req(PHONE, "work")), fr(probe_req(PHONE, "")),
                          fr(data(AP1, LAPTOP, True), rssi=-55), fr(data(AP1, LAPTOP, False)),
                          fr(data(AP1, BCAST, False)), fr(bytes([0xD4, 0]) + mac(AP1) + b"\0\0", ch=1)])
        self.assertEqual([(a["bssid"], a["ssid"], a["channel"], a["rssi"]) for a in s["aps"]],
                         [(AP1, "home", 6, -40), (AP2, "cafe", 11, -70)])
        self.assertEqual(s["aps"][0]["clients"], [LAPTOP])
        c = {x["mac"]: x for x in s["clients"]}
        self.assertEqual(set(c), {PHONE, LAPTOP})   # not the broadcast address
        self.assertEqual(c[PHONE]["probes"], ["home", "work"])
        self.assertEqual((c[LAPTOP]["bssid"], c[LAPTOP]["rssi"]), (AP1, -55))
        self.assertEqual(s["channels"], {1: 1, 6: 7, 11: 1})
        self.assertEqual((s["deauth"], s["alerts"]), ({}, []))

    def test_cut_ies_and_hidden_ssids(self):
        cut = beacon(AP1, "home", 6)[:24 + 12 + 3]   # the SSID element cut by the capture
        hidden = beacon(AP2, "\0\0\0\0", 1)
        s = cz.summarise([fr(cut), fr(hidden), fr(b"\x80\x00")])
        self.assertEqual([(a["ssid"], a["channel"]) for a in s["aps"]], [("", 6), ("", 1)])

    def test_deauth_flood(self):
        def run(n, spacing, disassoc=False):
            return cz.summarise([fr(deauth(AP1, PHONE, disassoc), t=100 + i * spacing) for i in range(n)])
        s = run(11, 0.5)
        self.assertEqual(s["deauth"], {AP1: 11})
        self.assertEqual(len(s["alerts"]), 1)
        self.assertIn("deauth flood", s["alerts"][0])
        self.assertIn(AP1, s["alerts"][0])
        self.assertEqual(run(10, 0.5)["alerts"], [])        # 10 is not more than 10
        self.assertEqual(run(11, 3.0)["alerts"], [])        # 11 over 30 s: not a flood
        self.assertEqual(len(run(12, 0.1, True)["alerts"]), 1)   # disassociations count too

    def test_evil_twin_is_a_hint(self):
        s = cz.summarise([fr(beacon(AP1, "home", 6)), fr(beacon(EVIL, "home", 6))])
        self.assertEqual(len(s["alerts"]), 1)
        self.assertIn("evil twin?", s["alerts"][0])
        self.assertIn("check", s["alerts"][0])
        same_vendor = cz.summarise([fr(beacon(AP1, "home", 6)), fr(beacon(AP2, "home", 11))])
        self.assertEqual(same_vendor["alerts"], [])   # one vendor, two radios: normal


class Monitor(unittest.TestCase):
    """The capture over a fake CYD: FRAME/MON_STATS in, a valid pcap out."""
    AIR = [(1000, 6, -40, beacon(AP1, "home", 6)), (2500, 6, -60, probe_req(PHONE, "home")),
           (4000, 6, -55, data(AP1, LAPTOP)), (0xFFFFFF00, 6, -50, deauth(AP1, PHONE)),
           (0x40, 6, -50, deauth(AP1, PHONE))]   # the CYD's clock wraps between the last two

    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp()

    def test_frames_packets_parse(self):
        recs = [struct.pack("<IBbHH", 7, 3, -20, 30, 2) + b"ab", struct.pack("<IBbHH", 9, 4, -90, 2, 2) + b"cd"]
        self.assertEqual(cz.parse_frames(bytes([2]) + b"".join(recs)),
                         [{"us": 7, "channel": 3, "rssi": -20, "len": 30, "data": b"ab"},
                          {"us": 9, "channel": 4, "rssi": -90, "len": 2, "data": b"cd"}])
        self.assertEqual(len(cz.parse_frames(bytes([3]) + recs[0][:5])), 0)   # cut short: nothing made up
        self.assertEqual(cz.monitor_payload(True, 0, 250, True), b"\x01\x00\xfa\x00\x01")
        self.assertEqual(cz.parse_mon_stats(struct.pack("<BIII", 6, 10, 8, 2)),
                         {"channel": 6, "seen": 10, "sent": 8, "dropped": 2})

    def test_capture_writes_a_valid_pcap(self):
        cyd, link, _ = linked_cyd("0.10.0")
        cyd.air = self.AIR
        path = os.path.join(self.dir, "sub", "c.pcap")
        frames, stats = cz.monitor(link, channel=6, seconds=0.5, full=True, pcap=path)
        self.assertEqual(cyd.monitor[:1], b"\x00")   # off again at the end
        self.assertEqual(stats, {"channel": 6, "seen": 7, "sent": 5, "dropped": 2})
        head, recs = read_pcap(path)
        self.assertEqual(head, (0xA1B2C3D4, 2, 4, 65535, 127))
        self.assertEqual(len(recs), len(self.AIR))
        for r, (_, ch, rssi, d) in zip(recs, self.AIR):
            self.assertEqual((r["rtlen"], r["present"], r["freq"], r["rssi"], r["data"]),
                             (13, 1 << 3 | 1 << 5, 2437, rssi, d))
            self.assertEqual(r["orig"], 13 + len(d) + 4)
        self.assertAlmostEqual(recs[0]["t"], time.time(), delta=5)
        self.assertAlmostEqual(recs[2]["t"] - recs[0]["t"], 0.003, places=5)
        self.assertGreater(recs[4]["t"], recs[3]["t"])   # past the wrap
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(os.path.dirname(path)).st_mode & 0o777), "0o700")
        self.assertEqual(cz.summarise(frames)["deauth"], {AP1: 2})

    def test_headers_only_by_default_and_hop(self):
        cyd, link, _ = linked_cyd("0.10.0")
        cz.monitor(link, seconds=0.1)
        self.assertEqual(cyd.monitors, [b"\x01\x00" + struct.pack("<H", cz.MON_DWELL_MS) + b"\x00",   # hop, headers
                                        b"\x00\x00" + struct.pack("<H", cz.MON_DWELL_MS) + b"\x00"])  # then off

    def test_monitor_cli(self):
        cyd = FakeCYD(fw="0.10.0")
        cyd.air = self.AIR
        saved = (cz.usb_ports, cz.Serial)
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]
        cz.Serial = lambda p: FakePort(cyd)
        cfg = cz.Settings(os.path.join(self.dir, "s.conf"))
        cfg.values["link"] = "usb"
        out, path = [], os.path.join(self.dir, "cli.pcap")
        try:
            rc = cz.monitor_cli(cfg, channel=6, seconds=2.3, pcap=path, out=out.append)
        finally:
            cz.usb_ports, cz.Serial = saved
        self.assertEqual(rc, 0)
        self.assertEqual(out[-1], "OK 5 frames, 2 dropped, " + path)
        self.assertTrue(any(l.startswith("ch 6: 1 APs, 2 clients, 2 deauth, 5 frames (2 dropped)") for l in out), out)
        self.assertEqual(len(read_pcap(path)[1]), 5)

    def test_monitor_cli_needs_0_10(self):
        cyd = FakeCYD(fw="0.9.0")
        saved = (cz.usb_ports, cz.Serial)
        cz.usb_ports = lambda vids=None: [("/dev/ttyUSB0", "x")]
        cz.Serial = lambda p: FakePort(cyd)
        cfg = cz.Settings(os.path.join(self.dir, "s.conf"))
        cfg.values["link"] = "usb"
        out = []
        try:
            self.assertEqual(cz.monitor_cli(cfg, out=out.append), 1)
        finally:
            cz.usb_ports, cz.Serial = saved
        self.assertIn("0.10", out[-1])
        self.assertNotIn(cz.MONITOR, cyd.log)


class MonitorService(unittest.TestCase):
    """monitor.request -> a capture on the live link, ~/captures/cyd-*.pcap and monitor.json."""

    def setUp(self):
        import tempfile
        d = self.dir = tempfile.mkdtemp()
        self.saved = (cz.MONITOR_REQUEST, cz.MONITOR_PATH, cz.CAPTURES_DIR)
        cz.MONITOR_REQUEST, cz.MONITOR_PATH = os.path.join(d, "monitor.request"), os.path.join(d, "monitor.json")
        cz.CAPTURES_DIR = os.path.join(d, "captures")
        self.svc = cz.Service.__new__(cz.Service)
        self.svc.cfg = cz.Settings(os.path.join(d, "settings.conf"))
        self.svc.status, self.svc.mon_check_at, self.svc.kind = {}, 0.0, "usb"
        self.svc.set_status = lambda **kw: None

    def tearDown(self):
        cz.MONITOR_REQUEST, cz.MONITOR_PATH, cz.CAPTURES_DIR = self.saved

    def request(self, **r):
        import json
        with open(cz.MONITOR_REQUEST, "w") as f:
            json.dump(r, f)

    def read(self):
        import json
        with open(cz.MONITOR_PATH) as f:
            return json.load(f)

    def run_tick(self, fw="0.10.0"):
        cyd, link, info = linked_cyd(fw)
        cyd.air = Monitor.AIR + [(5000, 6, -45, beacon(EVIL, "home", 6))]
        self.svc.info = info
        m = types.SimpleNamespace(link=link, reset=False)
        self.svc.monitor_tick(m, 100.0)
        return cyd, m

    def test_no_request_no_capture(self):
        cyd, _ = self.run_tick()
        self.assertNotIn(cz.MONITOR, cyd.log)
        self.assertFalse(os.path.exists(cz.MONITOR_PATH))

    def test_request_file_captures(self):
        self.request(hop=True, seconds=1)
        cyd, m = self.run_tick()
        self.assertFalse(os.path.exists(cz.MONITOR_REQUEST))   # taken
        self.assertEqual(cyd.monitor[:1], b"\x00")
        self.assertTrue(m.reset)
        j = self.read()
        self.assertFalse(j["running"])
        self.assertNotIn("error", j)
        self.assertEqual((j["ap_count"], j["client_count"], j["frames"], j["dropped"]), (2, 2, 6, 2))
        self.assertEqual(j["deauth"], {AP1: 2})
        self.assertEqual(len(j["alerts"]), 1)   # the twin
        self.assertEqual(j["aps"][0]["ssid"], "home")
        pcap = j["file"]
        self.assertEqual(os.path.dirname(pcap), cz.CAPTURES_DIR)
        self.assertRegex(os.path.basename(pcap), r"^cyd-\d{8}-\d{6}\.pcap$")
        self.assertEqual(len(read_pcap(pcap)[1]), 6)
        self.assertEqual(oct(os.stat(cz.CAPTURES_DIR).st_mode & 0o777), "0o700")
        self.assertEqual(oct(os.stat(pcap).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(cz.MONITOR_PATH).st_mode & 0o777), "0o600")
        with open(cz.MONITOR_PATH) as f:   # for the C app: the counts on the first line, an AP or client a line
            lines = f.read().splitlines()
        self.assertIn('"ap_count": 2', lines[0])
        self.assertIn('"running": false', lines[0])
        self.assertEqual(sum(1 for l in lines if l.startswith('{"bssid"')), 2)
        self.assertEqual(sum(1 for l in lines if l.startswith('{"mac"')), 2)

    def test_stop_request_ends_it(self):
        import threading
        self.request(channel=6, seconds=30)
        threading.Timer(1.0, lambda: self.request(stop=True)).start()
        t0 = time.monotonic()
        self.run_tick()
        self.assertLess(time.monotonic() - t0, 5)
        self.assertFalse(self.read()["running"])
        self.assertFalse(os.path.exists(cz.MONITOR_REQUEST))

    def test_old_firmware_and_wifi_link_write_an_error(self):
        self.request(hop=True)
        cyd, _ = self.run_tick("0.9.0")
        self.assertIn("0.10", self.read()["error"])
        self.assertNotIn(cz.MONITOR, cyd.log)
        self.svc.kind, self.svc.mon_check_at = "wifi", 0.0
        self.request(hop=True)
        cyd, _ = self.run_tick()
        self.assertIn("cable", self.read()["error"])
        self.assertNotIn(cz.MONITOR, cyd.log)


DIAG_V2 = struct.pack("<BBIIIBIBIBII", 2, 9, 7, 41500, 812, 2, 30, 1, 3, 201, 40000, 12)
DIAG_PAYLOAD = DIAG_V2
CRASH = (bytes([3]) + DIAG_V2[1:] + struct.pack("<IIIBIII", 30720, 10240, 2048, 1, 0x400d1234, 28, 0x10) +
         b"loopTask".ljust(16, b"\0") + bytes([3, 0]) + struct.pack("<16I", 0x400d1234, 0x400d5678, 0x400e0000,
                                                                     *[0] * 13))
CRASH4 = b"\x04" + CRASH[1:] + struct.pack("<IB", 22528, 1)
DIAG5 = b"\x05" + CRASH4[1:] + struct.pack("<BI", 1, 61440)
DIAG6 = b"\x06" + DIAG5[1:] + struct.pack("<iIIBBH", 0, 31500, 0, 0, 6, 2)
DIAG7 = b"\x07" + DIAG6[1:] + struct.pack("<I16I", 10000, *([0] * 5 + [2500000] + [0] * 3 + [4000000] + [0] * 6))
DIAG_LINE = ("CYD diag: reset brownout, boots 7, up 42 s, max loop 812 ms (mdns), recent 30 ms (uart), "
             "max gap 40000 ms (recent 12 ms), wifi drops 3 (last reason no AP found)")


class Diag(unittest.TestCase):
    """Firmware 0.12.1's DIAG: parsed, asked only of firmware that has it, logged at each handshake."""

    def test_parse_and_line(self):
        d = cz.parse_diag(DIAG_PAYLOAD + b"later fields")
        self.assertEqual(d, {"reset": "brownout", "reset_code": 9, "boots": 7, "uptime_s": 41.5, "max_loop_ms": 812,
                             "max_loop_tag": "mdns", "recent_loop_ms": 30, "recent_loop_tag": "uart", "wifi_drops": 3,
                             "wifi_reason": "no AP found", "wifi_reason_code": 201, "max_gap_ms": 40000,
                             "recent_gap_ms": 12})
        self.assertEqual(cz.diag_line(d), DIAG_LINE)
        d = cz.parse_diag(struct.pack("<BBIIIBIBIB", 1, 77, 1, 0, 0, 99, 0, 0, 0, 0))   # format 1 (25 bytes)
        self.assertEqual((d["reset"], d["max_loop_tag"], d["wifi_reason"]), ("77", "99", "0"))   # unknown: numbers
        self.assertNotIn("max_gap_ms", d)
        self.assertEqual(cz.diag_line(d), "CYD diag: reset 77, boots 1, up 0 s, max loop 0 ms (99), recent 0 ms "
                                          "(other), wifi drops 0 (last reason 0)")
        for short in (DIAG_PAYLOAD[:24], DIAG_PAYLOAD[:-1], CRASH[:-1], b""):   # format 2 needs 33, format 3 140
            with self.assertRaises(ValueError):
                cz.parse_diag(short)

    def test_format_3_heap_and_crash(self):
        d = cz.parse_diag(CRASH)
        self.assertEqual((d["heap_free"], d["heap_min"], d["heap_min_last_boot"]), (30720, 10240, 2048))
        self.assertEqual(d["crash"], {"task": "loopTask", "pc": "0x400d1234", "cause": "LoadProhibited",
                                      "cause_code": 28, "vaddr": "0x00000010",
                                      "backtrace": ["0x400d1234", "0x400d5678", "0x400e0000"], "corrupted": False})
        self.assertTrue(cz.diag_line(d).endswith(
            ", heap 30 KB (min 10 KB, last boot's min 2 KB), last crash: LoadProhibited in task loopTask at 0x400d1234 "
            "(vaddr 0x00000010), backtrace 0x400d1234 0x400d5678 0x400e0000"))
        none = cz.parse_diag(CRASH[:45] + bytes(95))
        self.assertIsNone(none["crash"])
        self.assertTrue(cz.diag_line(none).endswith("wifi drops 3 (last reason no AP found), heap 30 KB (min 10 KB, "
                                                    "last boot's min 2 KB)"))
        self.assertEqual(cz.parse_diag(CRASH[:45] + b"\x02" + bytes(94))["crash"], {"unreadable": True})

    def test_format_5_profile(self):
        import re
        n = int(re.search(r"#define CYD_DIAG_LEN (\d+)", proto_h()).group(1))
        with open(os.path.join(os.path.dirname(__file__), "..", "firmware", "src", "main.cpp")) as f:
            fmt = int(re.search(r"uint8_t a\[CYD_DIAG_LEN\] = \{(\d+),", f.read()).group(1))
        self.assertEqual(fmt, 7)   # the firmware's format byte is the one whose length it sends
        self.assertEqual(len(DIAG7), n)
        d = cz.parse_diag(DIAG5)
        self.assertEqual((d["profile"], d["heap_largest_boot"]), ("wifi", 61440))
        self.assertIn("UART begins refused (no heap), wifi profile (largest block at boot 60 KB), last crash",
                      cz.diag_line(d))
        self.assertEqual(cz.parse_diag(DIAG5[:145] + b"\x00" + DIAG5[146:])["profile"], "cable")
        with self.assertRaises(ValueError):
            cz.parse_diag(DIAG5[:-1])
        self.assertNotIn("profile", cz.parse_diag(CRASH4))   # format 4 still reads

    def test_format_7_parts(self):
        d = cz.parse_diag(DIAG7)   # 10 s: 2.5 s reading TCP, 4 s decoding JPEGs on the loop's core
        self.assertEqual((d["window_ms"], d["parts_ms"]), (10000, {"tcp read": 2500.0, "jpeg": 4000.0}))
        self.assertNotIn("parts_ms", cz.parse_diag(DIAG6))   # format 6 still reads

    def test_format_6_station(self):
        d = cz.parse_diag(DIAG6)   # uptime 41.5 s: a begin 10 s ago, no station event since
        self.assertEqual(d["station"], {"connect_err": 0, "begin_age_s": 10.0, "event": None, "event_age_s": None,
                                        "status": "disconnected", "restarts": 2})
        self.assertIn(", station disconnected: begin 10 s ago (connect ok), last event none never, 2 watchdog restarts, "
                      "last crash", cz.diag_line(d))
        d = cz.parse_diag(DIAG5[:0] + b"\x06" + DIAG5[1:] + struct.pack("<iIIBBH", 12289, 40000, 41000, 5, 1, 0))
        self.assertEqual((d["station"]["connect_err"], d["station"]["event"], d["station"]["event_age_s"],
                          d["station"]["status"]), (12289, "disconnected", 0.5, "no SSID"))
        self.assertIn("(connect err 12289), last event disconnected 0 s ago", cz.diag_line(d))
        d = cz.parse_diag(DIAG6[:150] + struct.pack("<iIIBBH", 0, 41500, 41600, 7, 3, 0))   # an event after the uptime
        self.assertEqual((d["station"]["event_age_s"], d["station"]["begin_age_s"], d["station"]["event"]),
                         (0.0, 0.0, "got IP"))
        with self.assertRaises(ValueError):
            cz.parse_diag(DIAG6[:-1])
        self.assertNotIn("station", cz.parse_diag(DIAG5))

    def test_format_4_largest_block_and_refused_uarts(self):
        d = cz.parse_diag(CRASH4)
        self.assertEqual((d["heap_largest"], d["uart_refused"]), (22528, 1))
        self.assertIn(", heap 30 KB (min 10 KB, last boot's min 2 KB, largest block 22 KB), 1 UART begins refused "
                      "(no heap), last crash: LoadProhibited", cz.diag_line(d))
        d = cz.parse_diag(CRASH4[:-1] + b"\x00")
        self.assertIn("largest block 22 KB), last crash", cz.diag_line(d))
        with self.assertRaises(ValueError):
            cz.parse_diag(CRASH4[:-1])

    def test_tags_match_the_firmware(self):
        import re
        src = proto_h()
        tags = sorted((int(v), n) for n, v in re.findall(r"#define CYD_DT_(\w+) (\d+)", src))
        self.assertEqual([v for v, _ in tags], list(range(len(cz.DIAG_TAGS))))
        self.assertEqual([n.lower().replace("_", " ") for _, n in tags][:-1], list(cz.DIAG_TAGS[:-1]))

    def test_asked_of_firmware_0_12_1_only(self):
        for fw, want in (("0.12.1", True), ("0.12.0", False)):
            cyd = FakeCYD(fw=fw)
            link = cz.Link(FakePort(cyd))
            info, _ = cz.handshake(link, first_wait=2.0)
            self.assertEqual(cz.read_diag(link, info) is not None, want, fw)
            self.assertEqual(cz.DIAG in cyd.log, want, fw)

    def test_hello_ack_reports_the_wifi_profile_and_the_window_follows(self):
        for fw, prof, want in (("0.13.0", True, True), ("0.13.0", False, False), ("0.12.3", True, False)):
            cyd = FakeCYD(fw=fw)
            cyd.wifi_profile = prof
            info, _ = cz.handshake(cz.Link(FakePort(cyd)), first_wait=2.0)
            self.assertEqual(info["wifi_profile"], want, fw)
            self.assertEqual([cz.picture_window(info, k) for k in ("grove", "usb", "wifi")],
                             [1, 1, 4] if want else [2, 2, 4], fw)

    def test_cable_packets_are_small_in_the_wifi_profile(self):
        info = {"wifi_profile": True}
        self.assertEqual([cz.picture_limit(info, k) for k in ("grove", "usb", "wifi")],
                         [cz.CABLE_PACKET_WIFI_PROFILE, cz.CABLE_PACKET_WIFI_PROFILE, cz.MAX_PAYLOAD])
        self.assertEqual(cz.picture_limit({"wifi_profile": False}, "grove"), cz.MAX_PAYLOAD)
        cyd = FakeCYD(fw="0.13.0")
        cyd.wifi_profile = True
        port = FakePort(cyd)
        sizes, write = [], port.write
        port.write = lambda data: (sizes.append(len(data)), write(data))
        link = cz.Link(port)
        info, _ = cz.handshake(link, first_wait=2.0)
        f = frame(320, 170, 5)
        noise = bytes(random.Random(2).randrange(256) for _ in range(len(f)))
        m = cz.Mirror(link, Source([f, noise]), info, 0.01, False, False, window=cz.picture_window(info, "grove"))
        m.limit = min(m.limit, cz.picture_limit(info, "grove"))
        n = [0]
        m.run(lambda: n.__setitem__(0, n[0] + 1) or n[0] > 3)
        self.assertEqual(cyd.shown(320, 170), noise)
        self.assertLessEqual(max(sizes), cz.CABLE_PACKET_WIFI_PROFILE + cz.OVERHEAD)

    def test_a_nak_is_skipped(self):
        cyd = FakeCYD(fw="0.12.0")
        link = cz.Link(FakePort(cyd))
        info, _ = cz.handshake(link, first_wait=2.0)
        self.assertIsNone(cz.read_diag(link, dict(info, fw="0.12.1")))   # it says 0.12.1 but NAKs: nothing logged
        self.assertIn(cz.DIAG, cyd.log)

    def test_cyd_stats_for_home(self):
        """Home's CYD stats: DIAG at most once a minute, a refusal leaves uptime out, the link in words."""
        svc = types.SimpleNamespace(diag_at=float("-inf"), diag_up=None, info={}, kind="grove",
                                    status={"baud": 2500000, "fps": "12.5"}, top=types.SimpleNamespace(cyd=None))
        asked, reply = [], [{"uptime_s": 100}]
        m = types.SimpleNamespace(link=None)
        with mock.patch.object(cz, "read_diag", lambda link, info: asked.append(1) or reply[0]):
            stats = lambda now: (cz.Service.cyd_stats(svc, m, now), svc.top.cyd)[1]
            self.assertEqual(stats(1000), {"cyd_link": "Grove 2.5M", "cyd_fps": 12.5, "cyd_up": 100})
            self.assertEqual((stats(1059)["cyd_up"], len(asked)), (159, 1))   # counted on, not asked again
            reply[0] = None   # refused (older firmware)
            self.assertNotIn("cyd_up", stats(1060))
            self.assertEqual(len(asked), 2)
            for kind, baud, text in (("grove", 0, "Grove"), ("grove", None, "Grove"), ("usb", 0, "USB"),
                                     ("wifi", "", "Wi-Fi"), (None, 0, None)):
                svc.kind, svc.status["baud"] = kind, baud
                self.assertEqual(stats(1061)["cyd_link"], text, kind)


class SlowPort(FakePort):
    """A link with latency (a phone hotspot): what the CYD sends arrives `delay` s later."""
    delay = 0.8

    def __init__(self, cyd):
        super().__init__(cyd)
        self.queue = []

    def read(self, timeout):
        self.cyd.tick()
        now = time.monotonic()
        self.queue += [(now + self.delay, d) for _, d in self.cyd.out]
        self.cyd.out = []
        due = [d for t, d in self.queue if t <= now]
        self.queue = [(t, d) for t, d in self.queue if t > now]
        if not due:
            time.sleep(min(timeout, 0.01))
        return b"".join(due)


class WifiHello(unittest.TestCase):
    def test_short_tries_never_hear_a_slow_answer_long_ones_do(self):
        with self.assertRaises(cz.LinkError):   # every answer comes after its HELLO stopped waiting
            cz.handshake(cz.Link(SlowPort(FakeCYD())), cz.BASE_BAUD, first_wait=1.5, bauds=(cz.BASE_BAUD,))
        info, _ = cz.handshake(cz.Link(SlowPort(FakeCYD())), cz.BASE_BAUD, first_wait=cz.WIFI_HELLO_S,
                               bauds=(cz.BASE_BAUD,), try_wait=cz.WIFI_HELLO_TRY_S)
        self.assertEqual(info["fw"], "0.1.0")

    def test_the_service_waits_longer_on_wifi_only(self):
        svc = cz.Service.__new__(cz.Service)
        svc.cfg = cz.Settings(os.path.join(__import__("tempfile").mkdtemp(), "settings.conf"))
        svc.status, svc.keys, svc.mode, svc.relink_to, svc.wifi_ready = {}, None, None, None, False
        svc.ctl = types.SimpleNamespace(drain=lambda why: None)
        svc.set_status = lambda **kw: None
        svc.wifi_unreachable_now = lambda kind, port: None
        svc.on_key = svc.on_touch = svc.on_scan = None
        got = []

        def handshake(link, top, **kw):
            got.append(kw)
            raise cz.LinkError("no CYD answered")
        saved, cz.handshake = cz.handshake, handshake
        saved_serial, cz.Serial = cz.Serial, lambda port: FakePort(FakeCYD())
        try:
            svc.open_wifi = lambda port: FakePort(FakeCYD())
            svc.session("wifi:10.0.0.5", "wifi")
            svc.cfg.values["baud"] = ""
            svc.session("/dev/ttyUSB0", "usb")
        finally:
            cz.handshake, cz.Serial = saved, saved_serial
        self.assertEqual((got[0]["first_wait"], got[0]["try_wait"]), (6.0, 1.5))
        self.assertNotIn("try_wait", got[1])   # cables: as before (0.5 s a try)

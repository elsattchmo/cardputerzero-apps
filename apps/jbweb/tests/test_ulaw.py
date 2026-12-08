import array
import time
import unittest

from jbweb import ulaw


def pcm(*samples):
    return array.array("h", samples).tobytes()


class ULawTest(unittest.TestCase):
    def test_known_values(self):
        self.assertEqual(ulaw.encode(pcm(0)), b"\xff")
        self.assertEqual(ulaw.encode(pcm(32767)), b"\x80")
        self.assertEqual(ulaw.encode(pcm(-32768)), b"\x00")
        self.assertEqual(ulaw.decode(b"\xff"), pcm(0))
        self.assertEqual(ulaw.decode(b"\x80"), pcm(32124))
        self.assertEqual(ulaw.decode(b"\x00"), pcm(-32124))

    def test_roundtrip_error_bound(self):
        for v in range(-32635, 32636, 7):
            b = ulaw.encode(pcm(v))[0]
            step = 1 << (((~b >> 4) & 7) + 3)   # G.711 step size of the segment it landed in
            back = array.array("h", ulaw.decode(bytes([b])))[0]
            self.assertLessEqual(abs(back - v), step, v)

    def test_lengths(self):
        self.assertEqual(len(ulaw.encode(bytes(320))), 160)
        self.assertEqual(len(ulaw.decode(bytes(160))), 320)
        self.assertEqual(ulaw.encode(b""), b"")

    def test_odd_byte_count_rejected(self):
        with self.assertRaises(ValueError):
            ulaw.encode(b"\x00\x00\x00")

    def test_speed(self):
        one_second = pcm(*range(-16000, 16000, 4))[:16000]   # 8000 samples
        t = time.perf_counter()
        for _ in range(5):
            ulaw.decode(ulaw.encode(one_second))
        self.assertLess((time.perf_counter() - t) / 5, 0.02)


if __name__ == "__main__":
    unittest.main()

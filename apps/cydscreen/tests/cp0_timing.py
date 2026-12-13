"""Time crop/dirty_rects on this machine: python3 cp0_timing.py (from apps/cydscreen/tests; stdlib + numpy)."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "host"))
import cydscreen as cz

w, h = 800, 480
a = os.urandom(2 * w * h)


def case(name, x, y, rw, rh):
    b = bytearray(a)
    for r in range(y, y + rh):
        for c in range(x, x + rw, 1):
            b[2 * (r * w + c)] ^= 0x55
    b = bytes(b) if rw * rh else a
    n, t = 20, time.perf_counter()
    for _ in range(n):
        rects = cz.dirty_rects(a, b, w, h)
        for rx, ry, rrw, rrh in rects:
            cz.crop(b, w, rx, ry, rrw, rrh)
    print("%-14s %7.2f ms/frame (%d rects)" % (name, (time.perf_counter() - t) / n * 1000, len(rects)))


case("full change", 0, 0, w, h)
case("200x150 tile", 300, 100, 200, 150)
case("40x20 clock", 700, 10, 40, 20)
case("no change", 0, 0, 0, 0)

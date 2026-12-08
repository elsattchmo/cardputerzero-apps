"""Tests a CYD plugged into a PC (Windows too): handshake, the test pattern for a while, touch keys back.

    python pclink.py COM3 [seconds]        (needs pyserial; cyd.ps1 test runs it)
"""
import sys
import time

import serial

import cydscreen as cz


class Port:
    """pyserial behind the interface cydscreen.Link wants."""

    def __init__(self, name):
        self.s = serial.Serial()
        self.s.port, self.s.baudrate, self.s.timeout = name, cz.BASE_BAUD, 0
        self.s.dtr = self.s.rts = False   # before open: keeps the ESP32 out of reset
        self.s.open()

    def set_baud(self, b):
        self.s.baudrate = b
        self.s.reset_input_buffer()

    def drain(self):
        self.s.flush()

    def write(self, d):
        self.s.write(d)

    def read(self, timeout):
        end = time.monotonic() + timeout
        while True:
            d = self.s.read(65536)
            if d or time.monotonic() >= end:
                return d
            time.sleep(0.002)


def main():
    port, secs = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 20
    names = {1: "Esc", 2: "Up", 3: "Down", 4: "Left", 5: "Right", 6: "OK", 7: "wake"}
    link = cz.Link(Port(port), lambda k, d: print("key %s %s" % (names.get(k, k), "down" if d else "up")))
    info, baud = cz.handshake(link)
    print("CYD on %s at %d baud: %s panel, firmware %s" % (port, baud, info["panel"], info["fw"]))
    print("bars left to right: white, yellow, cyan, green, magenta, red, blue, black; touch the keys")
    m = cz.Mirror(link, cz.Pattern(), info, period=0.05, follow_backlight=False, status=False)
    link.request(cz.STATUS, b"cydscreen test: touch the keys")
    t0 = time.monotonic()
    m.run(lambda: time.monotonic() - t0 > secs)
    print("%.1f frames per second" % (m.src.t / (time.monotonic() - t0)))   # every pattern frame differs


if __name__ == "__main__":
    main()

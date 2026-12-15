#!/usr/bin/env python3
"""Bench sender. Default exercises only the CM0 JPEG encoder, never GPIO."""
import argparse
from collections import deque
import ctypes as c
import fcntl
import os
from pathlib import Path
import struct
import sys
import time
from p4stream import Encoder

BLOCK = 4096
POLL = 256


def blocks(data):
    for start in range(0, len(data), BLOCK - 4):
        yield data[start:start + BLOCK - 4]


def envelope(chunk):
    if len(chunk) > BLOCK - 4:
        raise ValueError("SPI chunk too long")
    n = max(POLL, (len(chunk) + 7) & ~3)
    return (struct.pack("<2sH", b"P4", len(chunk)) + chunk).ljust(n, b"\0")


def unpack(reply):
    magic, n = struct.unpack_from("<2sH", reply)
    if magic != b"P4" or n > POLL - 4 or len(reply) < POLL:
        raise OSError("invalid SPI response, check wiring and clock")
    return reply[4:4+n]


class SpiPort:
    def __init__(self, hz):
        import gpiod
        from gpiod.line import Direction, Value
        self.high = Value.ACTIVE
        self.hz = hz
        self.pending = bytearray()
        for label, expected in (("ext_usb_gpio_fun", "0"), ("ext_5v_out", "1")):
            actual = int(Path("/sys/class/leds", label, "brightness").read_text())
            if bool(actual) != bool(int(expected)):
                raise RuntimeError("check EXT GPIO mode and translation power before SPI")
        self.ready = gpiod.request_lines("/dev/gpiochip0", consumer="p4spi", config={
            26: gpiod.LineSettings(direction=Direction.INPUT)})
        self.dev = open("/dev/spidev0.1", "r+b", buffering=0)
        fcntl.ioctl(self.dev, 0x40016b01, bytes([1]))  # SPI_IOC_WR_MODE, mode 1

    def exchange(self, chunk):
        tx = c.create_string_buffer(envelope(chunk))
        n = len(tx) - 1
        rx = c.create_string_buffer(n)
        message = struct.pack("=QQIIHBBBBBB", c.addressof(tx), c.addressof(rx), n,
                              self.hz, 0, 8, 0, 0, 0, 0, 0)
        deadline = time.monotonic() + 0.5
        while self.ready.get_value(26) != self.high:
            if time.monotonic() > deadline:
                raise TimeoutError("no READY from P4 on G26")
            time.sleep(0.00005)
        fcntl.ioctl(self.dev, 0x40206b00, message)  # SPI_IOC_MESSAGE(1)
        self.pending.extend(unpack(rx.raw))

    def write(self, data):
        for block in blocks(data):
            self.exchange(block)

    def read(self, timeout):
        deadline = time.monotonic() + timeout
        while not self.pending:
            self.exchange(b"")
            if self.pending or time.monotonic() >= deadline:
                break
            time.sleep(0.0002)
        data = bytes(self.pending)
        self.pending.clear()
        return data

    def set_baud(self, baud):
        pass

    def drain(self):
        pass

    def close(self):
        self.dev.close()
        self.ready.release()


def frames(raw, w, h, jpeg, quality):
    # cydproto lengths are uint16. Split only oversized JPEGs into independent bands.
    if len(jpeg) <= 65531:
        yield 0, jpeg
        return
    from PIL import Image
    import io
    image = Image.frombuffer("RGB", (w, h), raw, "raw", "BGR;16", 0, 1)
    for y in range(0, h, 16):
        stream = io.BytesIO()
        image.crop((0, y, w, min(y+16, h))).save(stream, "JPEG", quality=quality)
        yield y, stream.getvalue()


def wireless(cy):
    # Use the service's existing pairing and address resolution, with no USB fallback.
    svc = cy.Service(argparse.Namespace(fb=None))
    svc.cfg.load()
    ip = svc.cfg.get("cyd_ip")
    if not ip:
        raise RuntimeError("Pair the P4 in CYD Screen first")
    port = svc.open_wifi("wifi:" + ip)
    print("TCP", port.sock.getsockname()[0], "->", port.sock.getpeername(), flush=True)
    return port


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    transport = ap.add_mutually_exclusive_group()
    transport.add_argument("--wifi", action="store_true", help="paired P4 over TCP only")
    transport.add_argument("--spi", action="store_true", help="use a wired P4 with SPI firmware")
    transport.add_argument("--usb", action="store_true", help="exercise the same JPEG packets over P4 USB CDC")
    transport.add_argument("--bulk", action="store_true", help="exercise JPEG over the P4 USB bulk interface")
    ap.add_argument("--hz", type=int, default=2000000)
    ap.add_argument("--count", type=int, default=120)
    ap.add_argument("--window", type=int, choices=(1, 2, 3, 4, 6), default=1)
    ap.add_argument("--repeat-raw", type=Path, help="loop up to 32 cached RGB565LE frames")
    ap.add_argument("--size", choices=("800x480", "640x384", "480x288", "400x240"),
                    default="800x480", help="raw input dimensions, scaled by the P4")
    ap.add_argument("--quality", type=int, choices=range(1, 101), default=75, metavar="1..100")
    ap.add_argument("--source", default="pattern", help="pattern, lcd, or - for 800x480 RGB565LE stdin")
    ap.add_argument("--dump", help="write first hardware JPEG for validation")
    args = ap.parse_args()
    if args.source not in ("lcd", "pattern", "-") or not 0 < args.hz <= 40000000 or args.count < 1:
        ap.error("invalid source, clock or frame count")
    lcd = args.source == "lcd"
    # The display's 170 rows need padding for the JPEG decoder.
    if args.size != "800x480" and not (args.repeat_raw or args.source == "-"):
        ap.error("custom size requires --repeat-raw or --source -")
    w, h = (320, 176) if lcd else tuple(map(int, args.size.split("x")))
    if args.repeat_raw:
        if args.source != "pattern":
            ap.error("--repeat-raw requires the default source")
        with args.repeat_raw.open("rb") as f:
            samples = [f.read(w*h*2) for _ in range(32)]
        samples = [raw for raw in samples if raw]
        if not samples or len(samples[-1]) != w*h*2:
            ap.error("need whole RGB565 frames")
    elif args.source == "pattern":
        palette = [0xf800, 0x07e0, 0x001f, 0xffff, 0xffe0]
        bars = b"".join(struct.pack("<H", colour)*160 for colour in palette)*410
        def pattern(i):
            x = i * 64 % 760
            row = bytes(2*x) + b"\xff"*80 + bytes(2*(760-x))
            return bars + row*60 + bytes(800*10*2)
        # Cache patterns outside the encoder timing loop.
        samples = [pattern(i) for i in range(min(args.count, 12))]
    port = bulk = None
    encoder = Encoder(w, h, args.quality)
    try:
        if args.spi or args.usb or args.bulk or args.wifi:
            import cydscreen as cy
            if args.wifi:
                port = wireless(cy)
            else:
                port = SpiPort(args.hz) if args.spi else cy.Serial("/dev/ttyACM0")
            link = cy.Link(port, on_touch=lambda x, y, down: print("touch", x, y, down))
            info, _ = cy.handshake(link, flags=cy.HELLO_NO_BAR, try_wait=1.5 if args.wifi else 0.5)
            if args.bulk:
                link, info = cy.bulk_link(link, flags=cy.HELLO_NO_BAR, info=info)
                bulk = link.port
            print(info["panel"], info["fw"])
            if (info["w"], info["h"]) != (800, 480):
                raise RuntimeError("expected P4")
            link.request(cy.VIEW, struct.pack("<HBH", h if h < 480 else 0, 0, w))
        start = time.monotonic()
        total = done = 0
        encode_time = 0
        pending = deque()
        for i in range(args.count):
            if lcd:
                with open("/dev/fb0", "rb") as fb:
                    raw = fb.read(320*170*2) + bytes(320*6*2)
            elif args.source == "-":
                raw = sys.stdin.buffer.read(w*h*2)
                if not raw:
                    break
            else:
                raw = samples[i % len(samples)]
            if len(raw) != w*h*2:
                raise ValueError("short RGB565 frame")
            t = time.monotonic()
            jpg = encoder.encode(raw)
            encode_time += time.monotonic() - t
            if i == 0 and args.dump:
                Path(args.dump).write_bytes(jpg)
            for y, part in frames(raw, w, h, jpg, args.quality):
                total += len(part)
                if port:
                    # Limit queued frames while overlapping encode and decode.
                    if len(pending) >= args.window:
                        link.wait(pending.popleft(), cy.JPEG, timeout=2)
                    pending.append(link.send(cy.JPEG, struct.pack("<HH", (800-w)//2, y) + part))
            done += 1
        for seq in pending:
            link.wait(seq, cy.JPEG, timeout=2)
        if done:
            elapsed = time.monotonic() - start
            label = ("Wi-Fi ACK" if args.wifi else "SPI ACK" if args.spi else
                     "bulk ACK" if args.bulk else "USB ACK" if args.usb else "encoder only")
            print(f"{label} {w}x{h} Q{args.quality} window={args.window} {done} frames, "
                  f"{done/elapsed:.2f} fps, {encode_time*1000/done:.2f} ms encode, "
                  f"{total/done:.0f} JPEG bytes/frame, {total/elapsed/1e6:.2f} MB/s")
    finally:
        encoder.close()
        if bulk:
            bulk.close()
        if port:
            port.close()


if __name__ == "__main__":
    main()

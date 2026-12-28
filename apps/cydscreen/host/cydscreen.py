#!/usr/bin/env python3
"""cydscreen: the CardputerZero's screen on a Cheap Yellow Display (ESP32-2432S028), and its touch keys back.

The CYD runs apps/cydscreen/firmware and is plugged into a USB port of the CardputerZero (USB switch on HUB). Its
USB serial chip (WCH CH340 or CH9102, vendor 1a86) appears as /dev/ttyUSBn. This program reads the LCD framebuffer
(as jbweb's screen mirror does), sends the parts that changed, RLE-compressed, and turns the CYD's touch keys into
key presses on a virtual keyboard (/dev/uinput) that the apps read like the built-in one.

Wire format, both directions (firmware/src/cydproto.h is the other half and documents the packet types):
  0xC5, type, seq, len (u16 LE), payload[len], crc (u16 LE) = binascii.crc_hqx(type..payload, 0)
The host sends one packet and waits for its ACK, so the CYD never has more than one packet to hold.

Standard library only. Runs as pi (groups video for the framebuffer and dialout for the serial port); the keys
need write access to /dev/uinput (see the README).
"""
import argparse
import base64
import binascii
import collections
import glob
import hashlib
import json
import logging
import os
import queue
import re
import select
import shutil
import socket
import socketserver
import subprocess
import struct
import sys
import threading
import time
import zlib

import cydbar
import cydbig
import cydcast
import cydhome
import cydtop
import cydvideo
import p4stream
from cydvideo import audio_sinks, start_video, video_why

try:
    import numpy as np
except ImportError:   # dirty_rects searches columns the slow way
    np = None
try:
    import fcntl
except ImportError:   # Windows: only the protocol code, for the tests
    fcntl = None

log = logging.getLogger("cydscreen")

SOF = 0xC5
HELLO, PING, RECT, FILL, BACKLIGHT, STATUS, ZRECT, JPEG = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08
HELLO_NO_BAR = 1   # HELLO flag (firmware 0.7): no touch-key bar; older firmware ignores it and keeps the bar
HELLO_NO_CRC = 2   # HELLO flag (P4 1.0.9, CAPS "no_crc"), on USB bulk only: that session's packets carry crc 0, unchecked
PANEL_WIFI_PROFILE = 2   # HELLO_ACK panel bit (firmware 0.13): the CYD's Wi-Fi memory profile (small cable buffers)
RESTART_S = 10.0   # a CYD restarting into its other memory profile is back on its cable within this long
HELLO_ACK, PONG, ACK, NAK, KEY = 0x81, 0x82, 0x83, 0x84, 0x85
WIFI_SET, WIFI_GET, WIFI_INFO = 0x0E, 0x0F, 0x86   # firmware 0.8: the Wi-Fi link
WIFI_KEEP_OFF = 1   # WIFI_SET flag (firmware 0.12): save the network, keep the radio off
TCP_PORT, TOKEN_LEN = 23456, 16
WIFI_STATES = ("off", "connecting", "connected")
SCAN, TOUCH_MODE, SCAN_RESULT, TOUCH = 0x10, 0x11, 0x87, 0x88   # firmware 0.9: the CYD's Wi-Fi scan, raw touch
SCAN_WIFI = 1
SCAN_MS_PER_CHANNEL = 200   # 13 channels: about 3 s a scan
AUTH_NAMES = ("open", "WEP", "WPA", "WPA2", "WPA/WPA2", "WPA2-EAP", "WPA3", "WPA2/WPA3", "WAPI")   # wifi_auth_mode_t
MONITOR, FRAME, MON_STATS = 0x12, 0x89, 0x8A   # firmware 0.10: Wi-Fi monitor mode (listen only)
MON_FULL = 1        # MONITOR flag: frames up to 256 bytes (else headers only)
MON_DWELL_MS = 250  # hopping: time on each channel
MON_STORE = 2       # MONITOR flag (firmware 0.12): kept in the CYD's RAM, off the network, for u16 seconds
MON_FETCH, MON_INFO, MON_DATA, MON_INFO_R = 0x15, 0x16, 0x8D, 0x8E   # the stored capture, read back
BAR = 0x18   # firmware 0.15.10: u8 on/off, the key bar without a HELLO (cydproto.h)
RADIO, RADIO_GET, RADIO_INFO = 0x1B, 0x1C, 0x91   # P4 firmware 1.1.0 (CAPS "radio"): u8 wifi_on, u8 bt_on
C6_FAILED = 3   # RADIO_INFO's c6_state: the radio co-processor failed to start (CYD_C6_FAILED)
BLE_SCAN, BLE_RESULT, BLE_DONE = 0x1D, 0x92, 0x93   # P4 firmware 1.1.2 (CAPS "ble_scan"): u16 seconds; results, done
SD_GET, SD_MODE, SD_INFO = 0x24, 0x25, 0x98   # P4 firmware 1.1.11 (CAPS "sd"): its microSD card; SD_INFO also unasked
SD_MODES = ("board", "cp0", "off")   # SD_MODE's u8 (CYD_SD_MODE_*), the setting sd_mode's values
SD_STATES = ("none", "mounted", "shared", "error", "off")   # CYD_SD_*
SD_BY_ID = "/dev/disk/by-id/usb-cydscrn_P4_microSD*"   # the board's MSC drive (INQUIRY "cydscrn" "P4 microSD") on cp0
SD_FS = ("", "FAT12", "FAT16", "FAT32", "exFAT")     # CYD_FS_*
# P4 firmware 1.2.0 (CAPS "vnc"): Cast, the board's VNC viewer (cydcast.py)
from cydcast import VNC_DONE, VNC_GET, VNC_KEY, VNC_RESULT, VNC_SCAN, VNC_START, VNC_STATE, VNC_STOP  # noqa: E402
from cydcast import NO_BOARD, NO_CAST, VNC_ALLOWED, VNC_ALLOWED_R, VNC_APPROVE, VNC_LISTEN  # noqa: E402
RAWRECT = 0x1A   # P4 firmware 1.0.4 (CAPS "raw"): x, y, w, h, the RGB565 LE pixels as they are (high-speed USB)
CAPS, CAPS_R = 0x19, 0x90   # boards whose HELLO_ACK has PANEL_HAS_CAPS (the ESP32-P4 board): limits and feature bits
PANEL_HAS_CAPS = 4
BOARD_IDS = {0: "cyd", 1: "cyd2usb", 2: "cyd2usb-ili", 16: "p4"}
CAPS_FEATURES = ("zlib", "sleep", "ota", "no_bar", "stretch", "zoom", "wifi_link", "scan", "touch_mode", "monitor",
                 "keep_off", "store", "diag", "profiles", "bar", "jpeg_hw", "multitouch", "ble_scan", "audio_out",
                 "audio_in", "camera", "io", "modbus", "view_fit", "raw", "bulk", "no_crc", "radio", "vnc", "log",
                 "sd", "vnc_listen")   # CYD_F_* bits
DIAG, DIAG_R = 0x17, 0x8F  # firmware 0.12.1: reset reason, boots, longest loop pass, Wi-Fi drops (cydproto.h)
DIAG_TAGS = ("other", "uart", "mdns", "accept", "tcp check", "tcp read", "tcp write", "wifi", "draw", "jpeg", "zlib",
             "touch", "scan", "monitor", "flash", "jpeg wait")   # CYD_DT_*
RESET_NAMES = {0: "unknown", 1: "power-on", 2: "external pin", 3: "software", 4: "panic", 5: "interrupt watchdog",
               6: "task watchdog", 7: "watchdog", 8: "deep sleep", 9: "brownout", 10: "SDIO"}   # esp_reset_reason_t
WIFI_REASONS = {2: "auth expired", 3: "auth leave", 4: "assoc expired", 8: "assoc leave", 15: "4-way handshake timeout",
                200: "beacon timeout", 201: "no AP found", 202: "auth failed", 203: "assoc failed",
                204: "handshake timeout", 205: "connection failed"}   # wifi_err_reason_t, the common ones


def join_reason(code):
    """A failed join in words, from the CYD's last Wi-Fi drop reason (DIAG; None or 0: not known)."""
    if code == 201:
        return "the CYD can't see it (out of range, or not WPA2: it skips WPA1 and WPA3-only networks)"
    if code in (2, 15, 202, 204):
        return "wrong password"
    return WIFI_REASONS.get(code, "reason %s" % code) if code else "wrong password or out of range"


STA_EVENTS = {2: "start", 3: "stop", 4: "connected", 5: "disconnected", 6: "authmode change", 7: "got IP",
              8: "got IPv6", 9: "lost IP"}   # arduino_event_id_t
WL_STATUS = {0: "idle", 1: "no SSID", 2: "scan done", 3: "connected", 4: "connect failed", 5: "connection lost",
             6: "disconnected", 255: "off"}   # wl_status_t
EXC_CAUSES = {0: "IllegalInstruction", 2: "InstructionFetchError", 3: "LoadStoreError", 6: "IntegerDivideByZero",
              9: "LoadStoreAlignment", 20: "InstFetchProhibited", 28: "LoadProhibited", 29: "StoreProhibited"}   # EXCCAUSE
MON_BACK_S = 60     # a stored monitor: lost when the CYD isn't back this long after its time is up
MON_REFETCH_S = 600  # ... or, once it was back with the capture done, when no fetch finished within this long
MAX_PAYLOAD = 26000
OVERHEAD = 7   # SOF, type, seq, len16 ... crc16
MAX_REPLY = 256    # the longest SCAN_RESULT
MAX_SEND = 272     # the longest packet the CYD sends (a FRAME): a longer length is noise
MAX_RECT_PIX = 320 * 40
BASE_BAUD = 115200
BAUDS = (2500000, 2000000, 1500000, 1000000, 921600, 460800, 115200)
USB_TOP_BAUD = 2000000   # the CYD's CH340: 2 Mbaud at most
# the Pi's mini UART on G14/G15. 2 and 2.5 Mbaud are exact on both ends, but at 2 Mbaud a whole packet now and then
# never reaches the CYD (no UART errors on either side: not found yet); 1.5 Mbaud ran clean
P4_UART_BAUD = 1500000
P4_RATES = (1500000, 2000000, 2500000, 3000000)
P4_SETUPS = ("p4_uart", "p4_auto")
GROVE_TOP_BAUD = 1500000
# with dtoverlay=miniuart-bt the PL011 (ttyAMA0) is on G14/G15 instead: 0 errors up to 2.5 Mbaud (48 MHz clock,
# 3 Mbaud doesn't link)
PL011_TOP_BAUD = 2500000
GROVE_PORT = "/dev/serial0"
# --ext: SPI at 3 clocks per bit, 400 MHz / even divider on the Pi, 50 MHz / n on the mini UART: exact at these
EXT_BAUDS = (4166667, 2083333, 1041667, 115200)
LEDS = "/sys/class/leds/%s/brightness"
NAK_REASONS = {1: "bad CRC", 2: "out of range", 3: "bad length", 4: "unknown type", 5: "bad RLE"}
CYD_VIDS = ("1a86", "303a:82aa")   # WCH CH340/CH9102 (any product: the CYD's USB serial chips); the P4 board's own
# USB (Espressif's vendor id, our product id; plain 303a would also catch any ESP32's USB-Serial/JTAG)


class LinkError(Exception):
    pass


class Nak(LinkError):
    pass


class LinkGone(LinkError):
    """The transport itself failed (the USB device went away), not a lost or late packet: no use asking again."""


# ---- packets ----
def pack(type_, seq, payload=b"", crc=True):
    head = struct.pack("<BBH", type_, seq, len(payload))
    return bytes([SOF]) + head + payload + struct.pack("<H", binascii.crc_hqx(head + payload, 0) if crc else 0)


class Parser:
    """Bytes in, (type, seq, payload) out; skips to the next 0xC5 after anything damaged. crc False: the crc field is
    not checked (a HELLO_NO_CRC bulk session)."""

    def __init__(self, cap=MAX_PAYLOAD, crc=True):
        self.buf, self.cap, self.crc = bytearray(), cap, crc

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(SOF)
            if i < 0:
                self.buf.clear()
                return out
            del self.buf[:i]
            if len(self.buf) < 5:
                return out
            n = self.buf[3] | self.buf[4] << 8
            if n > self.cap:
                del self.buf[:1]
                continue
            if len(self.buf) < 7 + n:
                return out
            body = bytes(self.buf[1:5 + n])
            if not self.crc or binascii.crc_hqx(body, 0) == self.buf[5 + n] | self.buf[6 + n] << 8:
                out.append((body[0], body[1], body[4:]))
                del self.buf[:7 + n]
            else:
                del self.buf[:1]


# ---- pixels ----
_RUNS = re.compile(rb"(..)\1*", re.S)   # every match starts on a pixel boundary: (..) matches any 2 bytes


def rle_encode(pix):
    """RGB565 LE bytes -> the CYD's RLE (runs of 2+ pixels as runs, the rest as literals)."""
    out = bytearray()
    lit = None

    def flush(end):
        for i in range(lit, end, 256):
            chunk = pix[i:min(i + 256, end)]
            out.append(len(chunk) // 2 - 1)
            out.extend(chunk)

    for m in _RUNS.finditer(pix):
        a, b = m.span()
        n = (b - a) // 2
        if n == 1:
            if lit is None:
                lit = a
            continue
        if lit is not None:
            flush(a)
            lit = None
        colour = pix[a:a + 2]
        while n:
            k = min(n, 128)
            out.append(0x80 | (k - 1))
            out += colour
            n -= k
    if lit is not None:
        flush(len(pix))
    return bytes(out)


def rle_decode(data, npix):
    """The CYD's decoder in Python (tests and the fake CYD)."""
    out, i = bytearray(), 0
    while len(out) < 2 * npix:
        h = data[i]
        i += 1
        k = (h & 0x7F) + 1
        if h & 0x80:
            out += data[i:i + 2] * k
            i += 2
        else:
            out += data[i:i + 2 * k]
            i += 2 * k
    if len(out) != 2 * npix or i != len(data):
        raise ValueError("bad RLE")
    return bytes(out)


def dirty_rects(prev, cur, w, h, band=10, tile=16, max_rows=40):
    """Rectangles (x, y, w, h) covering every pixel that differs between two w x h RGB565 frames (all of it when
    prev is None). Bands of `band` rows are compared, then the changed columns found in steps of `tile` pixels;
    neighbouring changed bands merge (union of columns) up to max_rows."""
    row = 2 * w
    rects = []
    flags = {}   # band index -> changed-tile flags, vectorised per run of changed bands (memcmp skips the rest)
    if prev is not None and np is not None:
        ch = [prev[y * row:min(y + band, h) * row] != cur[y * row:min(y + band, h) * row] for y in range(0, h, band)]
        i = 0
        while i < len(ch):
            if not ch[i]:
                i += 1
                continue
            j = i
            while j < len(ch) and ch[j]:
                j += 1
            y0, y1 = i * band, min(j * band, h)
            a, b = (np.frombuffer(f, "<u2", w * (y1 - y0), y0 * row).reshape(-1, w) for f in (prev, cur))
            fl = np.logical_or.reduceat(np.logical_or.reduceat(a != b, np.arange(0, y1 - y0, band), 0),
                                        np.arange(0, w, tile), 1)
            for k in range(i, j):
                flags[k] = fl[k - i]
            i = j
    for y in range(0, h, band):
        bh = min(band, h - y)
        if prev is None:
            x0, x1 = 0, w
        elif np is not None:
            if y // band not in flags:
                continue
            cols = np.flatnonzero(flags[y // band])
            x0, x1 = int(cols[0]) * tile, min((int(cols[-1]) + 1) * tile, w)
        else:
            lo, hi = y * row, (y + bh) * row
            if prev[lo:hi] == cur[lo:hi]:
                continue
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


def crop(frame, w, x, y, rw, rh):
    row = 2 * w
    if x == 0 and rw == w:
        return bytes(frame[y * row:(y + rh) * row])
    # numpy's strided copy lost to the plain row loop at every size measured except ~32 px wide (x86), so no numpy here
    return b"".join(frame[r * row + 2 * x:r * row + 2 * (x + rw)] for r in range(y, y + rh))


# ---- sources ----
class Framebuffer:
    """The CardputerZero's LCD framebuffer, RGB565, read whole each time."""

    def __init__(self, path=None):
        self.dev = path or self._find()
        n = re.search(r"fb(\d+)$", os.path.realpath(self.dev))
        if not n:
            raise OSError("%s is not a framebuffer" % self.dev)
        sysfs = "/sys/class/graphics/fb%s" % n.group(1)

        def rd(name):
            with open(os.path.join(sysfs, name)) as f:
                return f.read().strip()
        self.w, self.h = (int(v) for v in rd("virtual_size").split(","))
        self.stride, bpp = int(rd("stride")), int(rd("bits_per_pixel"))
        if bpp != 16:
            raise OSError("the screen is %d-bit, not RGB565" % bpp)

    @staticmethod
    def _find():
        """/dev/fb_lcd (the udev link), else the st7789 / mipi-dbi panel in /proc/fb (HDMI may own fb0), else fb0."""
        if os.path.exists("/dev/fb_lcd"):
            return "/dev/fb_lcd"
        try:
            with open("/proc/fb") as f:
                for line in f:
                    idx, _, name = line.strip().partition(" ")
                    if "st7789" in name or "mipi-dbi" in name:
                        return "/dev/fb%d" % int(idx)
        except (OSError, ValueError):
            pass
        return "/dev/fb0"

    def read(self):
        with open(self.dev, "rb") as f:
            raw = f.read(self.stride * self.h)
        if self.stride == 2 * self.w:
            return raw
        return b"".join(raw[y * self.stride:y * self.stride + 2 * self.w] for y in range(self.h))


class Noise:
    """Random pixels, a new screen every read: nothing compresses, so it measures the link (--pattern noise)."""

    def __init__(self, w=320, h=170):
        self.w, self.h, self.t = w, h, 0

    def read(self):
        self.t += 1
        return os.urandom(2 * self.w * self.h)


class Pattern:
    """Colour bars with a moving square: tests the CYD without the framebuffer (--pattern)."""
    BARS = (0xFFFF, 0xFFE0, 0x07FF, 0x07E0, 0xF81F, 0xF800, 0x001F, 0x0000)

    def __init__(self, w=320, h=170):
        self.w, self.h, self.t = w, h, 0
        bw = w // len(self.BARS)
        line = b"".join(struct.pack("<H", c) * bw for c in self.BARS)
        self.base = bytearray((line + b"\0\0" * (w - len(line) // 2)) * h)

    def read(self):
        f = bytearray(self.base)
        x0, y0 = (self.t * 6) % (self.w - 30), 70
        for y in range(y0, y0 + 30):
            f[2 * (y * self.w + x0):2 * (y * self.w + x0 + 30)] = b"\x00\x00" * 30
        self.t += 1
        return bytes(f)


# ---- the CardputerZero's side ----
SHIFT = 42
# CYD key -> (evdev code, shift): what the built-in keyboard sends (its arrows reach Linux as F/X/Z/C, as jbweb's
# screen mirror found); the wake key is a lone shift tap, which wakes the screen and types nothing
KEYMAP = {1: (1, False), 2: (33, False), 3: (45, False), 4: (44, False), 5: (46, False), 6: (28, False),
          7: (SHIFT, False)}


class Keys:
    """Presses KEYMAP's keys through an evdev device opened for writing (subclasses open it)."""
    EV_SYN, EV_KEY = 0, 1
    EVENT = struct.Struct("@llHHi")

    def key(self, cyd_key, down):
        code, shift = KEYMAP[cyd_key]
        if down:
            self.held.add(cyd_key)
            if shift:
                self._emit(SHIFT, 1)
            self._emit(code, 1)
        else:
            self.held.discard(cyd_key)
            self._emit(code, 0)
            if shift:
                self._emit(SHIFT, 0)

    def release_all(self):   # nothing stays pressed when the link drops: a held Esc would quit the app
        for k in list(self.held):
            self.key(k, False)

    def _emit(self, code, value):
        os.write(self.fd, self.EVENT.pack(0, 0, self.EV_KEY, code, value) + self.EVENT.pack(0, 0, self.EV_SYN, 0, 0))

    def close(self):
        os.close(self.fd)


class BuiltinKeys(Keys):
    """Writes the keys into the built-in keyboard's own evdev device, so every reader (the launcher, which reads only
    that device, and every app) gets them as if typed. Needs write access to it: group input, which pi is in."""
    PATHS = ("/dev/input/cardputer-zero-internal", "/dev/input/by-path/platform-3f804000.i2c-event")

    def __init__(self, path=None):
        self.path = path or next((p for p in self.PATHS if os.path.exists(p)), None)
        if not self.path:
            raise OSError("no built-in keyboard device")
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CLOEXEC)
        self.held = set()
        try:   # the kernel drops codes the keyboard doesn't have: check them now (EVIOCGBIT(EV_KEY)), pressing nothing
            bits = bytearray(96)
            fcntl.ioctl(self.fd, (2 << 30) | (len(bits) << 16) | (ord("E") << 8) | (0x20 + self.EV_KEY), bits)
            missing = sorted(c for c in {c for c, _ in KEYMAP.values()} | {SHIFT} if not bits[c // 8] >> (c % 8) & 1)
        except OSError:
            missing = []
        if missing:
            os.close(self.fd)
            raise OSError("the built-in keyboard has no key codes %s" % missing)


class SlotKeys(Keys):
    """Mode Apps: KEYMAP's keys into the top slot's keyboard (cydtop.Slot)."""

    def __init__(self, slot):
        self.slot, self.held = slot, set()

    def _emit(self, code, value):
        self.slot.key(code, value)


class UInput(Keys):
    """A virtual keyboard sending KEYMAP's codes (legacy uinput setup: works on every kernel). Only programs that
    look for it see it: not the CardputerZero launcher."""
    UI_SET_EVBIT, UI_SET_KEYBIT, UI_DEV_CREATE, UI_DEV_DESTROY = 0x40045564, 0x40045565, 0x5501, 0x5502

    def __init__(self, path="/dev/uinput", name=b"cydscreen-keys"):
        self.fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            fcntl.ioctl(self.fd, self.UI_SET_EVBIT, self.EV_KEY)
            for code in {c for c, _ in KEYMAP.values()} | {SHIFT}:
                fcntl.ioctl(self.fd, self.UI_SET_KEYBIT, code)
            os.write(self.fd, name.ljust(80, b"\0") + struct.pack("<4HI", 6, 0, 0, 1, 0) + bytes(4 * 64 * 4))
            fcntl.ioctl(self.fd, self.UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise
        self.held = set()

    def close(self):
        try:
            fcntl.ioctl(self.fd, self.UI_DEV_DESTROY)
        finally:
            os.close(self.fd)


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def backlight_level():
    """The LCD backlight as 0-255, or None when there is no backlight to follow."""
    for d in glob.glob("/sys/class/backlight/*"):
        b, m = _read(d + "/brightness"), _read(d + "/max_brightness")
        if b and m and b.isdigit() and m.isdigit() and int(m):
            return min(255, round(255 * int(b) / int(m)))
    return None


def status_text():
    parts = [socket.gethostname(), time.strftime("%H:%M")]
    for d in glob.glob("/sys/class/power_supply/*"):
        if _read(d + "/type") == "Battery" and (_read(d + "/capacity") or "").isdigit():
            st = _read(d + "/status") or ""
            parts.append("bat %s%%%s" % (_read(d + "/capacity"), " +" if st == "Charging" else ""))
            break
    return "   ".join(parts)


# ---- the serial link ----
class Serial:
    """A raw tty at a chosen baud rate. DTR/RTS are let go after opening: on the CYD they reset the ESP32."""

    def __init__(self, path):
        import termios
        self.termios = termios
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            self.set_baud(BASE_BAUD)
            try:
                fcntl.ioctl(self.fd, termios.TIOCEXCL)
                fcntl.ioctl(self.fd, termios.TIOCMBIC, struct.pack("I", termios.TIOCM_DTR | termios.TIOCM_RTS))
            except OSError:
                pass   # a pty in the tests has no modem lines
        except Exception:
            os.close(self.fd)
            raise

    def set_baud(self, baud):
        t = self.termios
        a = t.tcgetattr(self.fd)
        a[0], a[1], a[2], a[3] = 0, 0, t.CS8 | t.CREAD | t.CLOCAL, 0
        a[4] = a[5] = getattr(t, "B%d" % baud, t.B38400)
        a[6][t.VMIN], a[6][t.VTIME] = 0, 0
        t.tcsetattr(self.fd, t.TCSANOW, a)
        if not hasattr(t, "B%d" % baud):
            self._custom_baud(baud)
        t.tcflush(self.fd, t.TCIFLUSH)

    def _custom_baud(self, baud):
        """A rate termios has no constant for (4166667...): struct termios2 with BOTHER (Linux, 44 bytes)."""
        TCGETS2, TCSETS2, CBAUD, BOTHER = 0x802C542A, 0x402C542B, 0o010017, 0o010000
        buf = bytearray(fcntl.ioctl(self.fd, TCGETS2, bytes(44)))
        iflag, oflag, cflag, lflag = struct.unpack_from("4I", buf)
        struct.pack_into("4I", buf, 0, iflag, oflag, (cflag & ~CBAUD) | BOTHER, lflag)
        struct.pack_into("2I", buf, 36, baud, baud)
        fcntl.ioctl(self.fd, TCSETS2, bytes(buf))

    def drain(self):
        self.termios.tcdrain(self.fd)

    def pulse_reset(self):
        """Resets the CYD through its USB chip (RTS -> EN, as esptool does): wakes it from deep sleep."""
        t = self.termios
        fcntl.ioctl(self.fd, t.TIOCMBIC, struct.pack("I", t.TIOCM_DTR))
        fcntl.ioctl(self.fd, t.TIOCMBIS, struct.pack("I", t.TIOCM_RTS))
        time.sleep(0.12)
        fcntl.ioctl(self.fd, t.TIOCMBIC, struct.pack("I", t.TIOCM_RTS))

    def icount(self):
        """The kernel's counters for this port (TIOCGICOUNT): rx, tx, frame, overrun, buffer overrun; or None."""
        try:
            v = struct.unpack("20i", fcntl.ioctl(self.fd, 0x545D, bytes(80)))
        except OSError:
            return None
        return v[4], v[5], v[6], v[7], v[10]

    def write(self, data):
        view = memoryview(data)
        while view:
            try:
                view = view[os.write(self.fd, view):]
            except BlockingIOError:
                if not select.select([], [self.fd], [], 1.0)[1]:
                    raise LinkError("the serial port stopped taking data")
            except OSError as e:
                raise LinkError("serial write: %s" % e)

    def read(self, timeout):
        if not select.select([self.fd], [], [], max(0.0, timeout))[0]:
            return b""
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return b""
        except OSError as e:
            raise LinkError("serial read: %s" % e)
        if not data:
            raise LinkError("the serial port closed")
        return data

    def close(self):
        os.close(self.fd)


# the P4 board's vendor interface (firmware 1.0.5). BULK_PACKET: the full-speed max packet size; high speed's 512 is a
# multiple of it, so a ZLP after every multiple of 64 covers both (an extra ZLP ends an empty transfer: ignored)
BULK_ITF, BULK_OUT, BULK_IN, BULK_PACKET = 2, 0x03, 0x83, 64
LIBUSB_ERROR_TIMEOUT = -7


def load_libusb():
    """libusb-1.0 through ctypes (the .deb depends on libusb-1.0-0), with the argument types UsbBulk uses."""
    import ctypes as C
    try:
        lib = C.CDLL("libusb-1.0.so.0")
    except OSError:
        raise OSError("libusb-1.0 is not installed (apt install libusb-1.0-0)")
    lib.libusb_init.argtypes = lib.libusb_exit.argtypes = lib.libusb_close.argtypes = [C.c_void_p]
    lib.libusb_open_device_with_vid_pid.restype = C.c_void_p
    lib.libusb_open_device_with_vid_pid.argtypes = [C.c_void_p, C.c_uint16, C.c_uint16]
    lib.libusb_claim_interface.argtypes = lib.libusb_release_interface.argtypes = [C.c_void_p, C.c_int]
    lib.libusb_bulk_transfer.argtypes = [C.c_void_p, C.c_ubyte, C.c_void_p, C.c_int, C.POINTER(C.c_int), C.c_uint]
    lib.libusb_error_name.restype = C.c_char_p
    lib.libusb_error_name.argtypes = [C.c_int]
    return lib


class UsbBulk:
    """The P4 board's USB vendor bulk interface (CAPS "bulk"): the same packets as on its CDC tty, without the tty.
    A thread reads IN into a pipe, so read() waits in select() as Serial's does. Nothing more may go to the CDC tty
    meanwhile: the board answers on the transport it last heard from."""

    @classmethod
    def open(cls, vid=0x303A, pid=0x82AA, lib=None):
        """OSError (with the reason) when libusb is missing, the board isn't there or we may not open it."""
        lib = lib or load_libusb()
        r = lib.libusb_init(None)
        if r < 0:
            raise OSError("libusb_init: %s" % lib.libusb_error_name(r).decode())
        h = lib.libusb_open_device_with_vid_pid(None, vid, pid)
        if not h:
            lib.libusb_exit(None)
            raise OSError("cannot open %04x:%04x: unplugged, or no permission (udev rule 60-cydscreen-p4.rules, "
                          "group plugdev)" % (vid, pid))
        r = lib.libusb_claim_interface(h, BULK_ITF)
        if r < 0:
            lib.libusb_close(h)
            lib.libusb_exit(None)
            raise OSError("claiming the bulk interface: %s" % lib.libusb_error_name(r).decode())
        return cls(lib, h)

    def __init__(self, lib, h):
        import ctypes
        self.C, self.lib, self.h, self.error, self.closing = ctypes, lib, h, None, False
        self.rfd, self.wfd = os.pipe()
        self.thread = threading.Thread(target=self._reader, name="usb-bulk-in", daemon=True)
        self.thread.start()

    def _reader(self):
        C = self.C
        buf, n = (C.c_ubyte * 16384)(), C.c_int()
        try:
            while not self.closing:
                r = self.lib.libusb_bulk_transfer(self.h, BULK_IN, buf, len(buf), C.pointer(n), 100)
                if r < 0 and r != LIBUSB_ERROR_TIMEOUT:
                    self.error = "USB bulk read: %s" % self.lib.libusb_error_name(r).decode()
                    break
                if n.value:   # 0 bytes (a ZLP, or the timeout): no data yet
                    os.write(self.wfd, C.string_at(buf, n.value))
        except OSError:
            pass   # close() shut the pipe
        finally:
            os.close(self.wfd)   # read() sees EOF, then self.error

    def set_baud(self, baud):
        pass

    def drain(self):
        pass

    def pulse_reset(self):
        """Service.sleep's wake: no modem lines here, but any packet wakes the P4 board from SLEEP (firmware 1.1.8)."""
        self.write(pack(PING, 0))

    def _out(self, data):
        n = self.C.c_int()
        r = self.lib.libusb_bulk_transfer(self.h, BULK_OUT, data, len(data), self.C.pointer(n), 2000)
        if r < 0 or n.value != len(data):
            raise (LinkGone if r < 0 and r != LIBUSB_ERROR_TIMEOUT else LinkError)(
                "USB bulk write: %s" % (self.lib.libusb_error_name(r).decode() if r < 0 else "short"))

    def write(self, data):
        data = bytes(data)
        self._out(data)
        if data and len(data) % BULK_PACKET == 0:   # the board's OUT transfer ends at a short packet: a ZLP is one
            self._out(b"")

    def read(self, timeout):
        if not select.select([self.rfd], [], [], max(0.0, timeout))[0]:
            return b""
        data = os.read(self.rfd, 65536)
        if not data:
            raise LinkGone(self.error or "the USB bulk link closed")
        return data

    def close(self):
        if self.closing:
            return
        self.closing = True
        os.close(self.rfd)   # a reader blocked on a full pipe gets EPIPE
        self.thread.join()   # within its 100 ms IN timeout
        self.lib.libusb_release_interface(self.h, BULK_ITF)
        self.lib.libusb_close(self.h)
        self.lib.libusb_exit(None)

class SpiUartPort:
    """The EXT header with two wires: Pi -> CYD as UART frames drawn bit by bit into the SPI MOSI stream
    (/dev/spidev0.1, DMA; only MOSI is wired, to the CYD's UART RX), CYD -> Pi on the mini UART's RX (G15).

    Each SPI byte takes `cadence` clocks: 9 if the controller idles one clock between bytes (MOSI then holds the
    last bit), else 8. Each UART bit is `over` clocks. With cadence 9 and over 3 the held clock always falls in the
    middle of a UART bit, so the line comes out exact either way. A packet goes out as one SPI message, so the LCD
    (same bus, CE0) can't cut into it; its traffic between our packets reaches the CYD as noise that the CRC sorts
    out."""
    SPI_IOC_WR_MODE, SPI_IOC_WR_MAX_SPEED_HZ = 0x40016b01, 0x40046b04
    SPI_BUF = 4096   # spidev's default bufsiz: the most one message can carry

    def __init__(self, spidev="/dev/spidev0.1", rx=GROVE_PORT, cadence=9, over=3):
        self.cadence, self.over, self.table = cadence, over, [
            "".join(ch * over for ch in "0" + format(b, "08b")[::-1] + "1") for b in range(256)]
        self.fd = os.open(spidev, os.O_RDWR | os.O_CLOEXEC)
        try:
            fcntl.ioctl(self.fd, self.SPI_IOC_WR_MODE, struct.pack("B", 0))
            self.rx = Serial(rx)
        except Exception:
            os.close(self.fd)
            raise
        # the biggest payload that fits one message: a UART byte is 10 * over clocks, an SPI byte `cadence` clocks
        per_byte = 10 * over / cadence
        self.max_payload = int((self.SPI_BUF - 1 - 14 * over / cadence) / per_byte) - OVERHEAD
        self.set_baud(BASE_BAUD)

    def encode(self, data):
        o = self.over
        wave = "1" * (12 * o) + "".join(self.table[b] for b in data) + "1" * (2 * o)
        if self.cadence == 9:   # SPI bit k lands on clock k + k // 8: skip every 9th clock, the held one
            wave = "".join(wave[i:i + 8] for i in range(0, len(wave), 9))
        wave += "1" * (-len(wave) % 8)
        return int(wave, 2).to_bytes(len(wave) // 8, "big")

    def set_baud(self, baud):
        self.baud = baud
        fcntl.ioctl(self.fd, self.SPI_IOC_WR_MAX_SPEED_HZ, struct.pack("I", int(baud * self.over)))
        self.rx.set_baud(baud)

    def drain(self):
        pass   # spidev writes return when the bits are out

    def write(self, data):
        spi = self.encode(data)
        if len(spi) > self.SPI_BUF:
            raise LinkError("%d bytes is too long for one SPI message" % len(data))
        try:
            os.write(self.fd, spi)
        except OSError as e:
            raise LinkError("spidev write: %s" % e)

    def read(self, timeout):
        return self.rx.read(timeout)

    def icount(self):
        return self.rx.icount()

    def close(self):
        self.rx.close()
        os.close(self.fd)


class TcpPort:
    """The CYD over Wi-Fi (firmware 0.8): a TCP connection to its port 23456, the pairing token sent first, then the
    same packets as on a wire. No baud rate; the CYD shares its 26 KB USB receive buffer with this link."""

    def __init__(self, host, token, port=TCP_PORT, timeout=3.0):
        if len(token) != TOKEN_LEN:
            raise ValueError("the token is %d bytes" % TOKEN_LEN)
        self.sock = socket.create_connection((host, port), timeout)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # replies and keys at once
            self.sock.settimeout(2.0)
            self.sock.sendall(token)
        except OSError:
            self.sock.close()
            raise

    def set_baud(self, baud):
        pass

    def drain(self):
        pass

    def write(self, data):
        try:
            self.sock.sendall(data)
        except OSError as e:
            raise LinkError("Wi-Fi write: %s" % e)

    def read(self, timeout):
        try:
            if not select.select([self.sock], [], [], max(0.0, timeout))[0]:
                return b""
            data = self.sock.recv(65536)
        except OSError as e:
            raise LinkError("Wi-Fi read: %s" % e)
        if not data:
            raise LinkError("the CYD closed the link (EXIT or a change chosen there, or a wrong token)")
        return data

    def close(self):
        self.sock.close()


def wifi_set_payload(ssid, password, token, keep_off=False):
    """WIFI_SET: u8 ssid_len, ssid, u8 pass_len, pass, token[16] [, u8 flags]; an empty ssid makes the CYD forget its
    network; keep_off (firmware 0.12) saves it but leaves the radio off."""
    s, p = ssid.encode(), password.encode()
    if not s:
        return bytes(2 + TOKEN_LEN)
    if len(s) > 32 or len(p) > 64 or len(token) != TOKEN_LEN:
        raise ValueError("SSID up to 32 bytes, password up to 64, token %d bytes" % TOKEN_LEN)
    return bytes([len(s)]) + s + bytes([len(p)]) + p + token + (bytes([WIFI_KEEP_OFF]) if keep_off else b"")


def parse_wifi_info(p):
    """WIFI_INFO -> {state, ip, rssi, ssid, name}; name (the mDNS host name) is empty if the CYD didn't send one."""
    state, rssi, n = p[0], struct.unpack_from("<b", p, 5)[0], p[6]
    ssid = p[7:7 + n].decode("utf-8", "replace")
    rest = p[7 + n:]
    name = rest[1:1 + rest[0]].decode("ascii", "replace") if rest else ""
    return {"state": WIFI_STATES[state] if state < 3 else "?", "ip": ".".join(str(b) for b in p[1:5]),
            "rssi": rssi, "ssid": ssid, "name": name}


def parse_scan_result(p):
    """SCAN_RESULT -> (what, index, count, [{bssid, rssi, channel, auth, ssid}])."""
    nets, i = [], 3
    while i + 10 <= len(p):
        n = p[i + 9]
        auth = p[i + 8]
        nets.append({"bssid": ":".join("%02x" % b for b in p[i:i + 6]), "rssi": struct.unpack_from("<b", p, i + 6)[0],
                     "channel": p[i + 7], "auth": AUTH_NAMES[auth] if auth < len(AUTH_NAMES) else str(auth),
                     "ssid": p[i + 10:i + 10 + n].decode("utf-8", "replace")})
        i += 10 + n
    return p[0], p[1], p[2], nets


def parse_sd_info(p):
    """SD_INFO -> {state, fs, size, free (bytes), error}."""
    st, fs, size, free = struct.unpack_from("<BBQQ", p)
    return {"state": SD_STATES[st] if st < len(SD_STATES) else "error", "fs": SD_FS[fs] if fs < len(SD_FS) else "",
            "size": size, "free": free, "error": p[18:].decode("utf-8", "replace")}


def sd_text(sd):
    """The card in a few words: "microSD 29.7 GB FAT32, 12.1 GB free", "... shared with cp0", "no microSD card"."""
    if sd and sd["state"] == "off":
        return "microSD slot off"
    if not sd or sd["state"] == "none":
        return "no microSD card"
    t = "microSD %.1f GB" % (sd["size"] / 1e9) + (" " + sd["fs"] if sd["fs"] else "")
    return t + {"mounted": ", %.1f GB free" % (sd["free"] / 1e9), "shared": ", shared with cp0"}.get(
        sd["state"], ": " + (sd["error"] or "error"))


def sd_drive_mounted(by_id=SD_BY_ID, mounts="/proc/mounts"):
    """Where cp0 has the board's microSD drive (or one of its partitions) mounted, or None."""
    devs = {os.path.realpath(p) for p in glob.glob(by_id)}   # the disk and its -partN links: /dev/sdX, /dev/sdXN
    disks = {re.sub(r"\d+$", "", d) for d in devs}
    if not devs:
        return None
    try:
        with open(mounts) as f:
            for line in f:
                src, at = (line.split() + ["", ""])[:2]
                if src.startswith("/") and re.sub(r"\d+$", "", os.path.realpath(src)) in disks:
                    return at.replace("\\040", " ")
    except OSError:
        return None
    return None


def sd_ota_why(info):
    """Why a firmware update must wait: it restarts the board, so a drive cp0 has mounted would vanish. None: it may go."""
    at = supports(info, "sd") and sd_drive_mounted()
    return "the board's microSD card is mounted on cp0 (%s): unmount it first" % at if at else None


def parse_ble_result(p):
    """BLE_RESULT: MAC[6] (most significant byte first, as written), u8 addr_type, i8 rssi, u16 company id (0xFFFF
    none), u8 name_len, name -> {mac, addr_type ("public" / "random"), rssi, company (None or int), name}."""
    mac, kind, rssi, company, n = struct.unpack_from("<6sBbHB", p)
    return {"mac": _mac(mac), "addr_type": "random" if kind else "public", "rssi": rssi,
            "company": None if company == 0xFFFF else company, "name": p[11:11 + n].decode("utf-8", "replace")}


def ble_line(d):
    """--scan-ble's line for a device: BLE mac rssi company name (company: 4 hex digits, "-" for none)."""
    return "BLE %s %d %s %s" % (d["mac"], d["rssi"], "-" if d["company"] is None else "%04x" % d["company"], d["name"])


def parse_frames(p):
    """FRAME -> [{us, channel, rssi, len, data}]: the CYD's microsecond clock, dBm, the frame's length on air (no
    FCS), and the bytes captured."""
    out, i = [], 1
    for _ in range(p[0] if p else 0):
        if i + 10 > len(p):
            break
        us, ch, rssi, n, cap = struct.unpack_from("<IBbHH", p, i)
        out.append({"us": us, "channel": ch, "rssi": rssi, "len": n, "data": bytes(p[i + 10:i + 10 + cap])})
        i += 10 + cap
    return out


def parse_mon_stats(p):
    ch, seen, sent, dropped = struct.unpack("<BIII", p)
    return {"channel": ch, "seen": seen, "sent": sent, "dropped": dropped}


def monitor_payload(on, channel=0, dwell=MON_DWELL_MS, full=False, store=0):
    """store: seconds the CYD keeps it in its RAM, off the network (MON_STORE); 0 streams it over this link."""
    p = struct.pack("<BBHB", int(on), channel, dwell, (MON_FULL if full else 0) | (MON_STORE if store else 0))
    return p + struct.pack("<H", store) if store else p


def unix_times(frames, clock):
    """fr["t"] from the CYD's microseconds (they wrap every 71 min); an empty clock puts the first frame at now."""
    for fr in frames:
        if clock.get("base") is None:
            clock.update(base=time.time() - fr["us"] / 1e6, last=0, wraps=0)
        elif fr["us"] < clock["last"] - (1 << 31):
            clock["wraps"] += 1
        clock["last"] = fr["us"]
        fr["t"] = clock["base"] + (fr["us"] + (clock["wraps"] << 32)) / 1e6
    return frames


def fetch_stored(link, start, first_us, pcap):
    """A capture stored on the CYD (MON_STORE), read with MON_FETCH from offset 0 until `more` is 0; into the pcap
    file (a path). The CYD's clock read first_us at `start` (the first frame it heard, also if it was dropped since).
    Returns the frames."""
    frames, off, more = [], 0, 1
    clock = {"base": start - first_us / 1e6, "last": first_us, "wraps": 0}
    w = Pcap(pcap)
    try:
        while more:
            p = link.request(MON_FETCH, struct.pack("<I", off), MON_DATA, timeout=2.0)
            got, more = struct.unpack_from("<IB", p)
            if got != off or more and len(p) == 5:
                raise LinkError("MON_DATA for offset %d, not %d" % (got, off))
            fs = unix_times(parse_frames(b"\xff" + p[5:]), clock)   # no count byte: as many as are there
            for fr in fs:
                w.write(fr)
            frames += fs
            off += len(p) - 5
    finally:
        w.close()
    return frames


class Link:
    """One CYD link: requests and their replies; KEY, TOUCH, SCAN_RESULT, FRAME, MON_STATS and BLE_RESULT/DONE packets
    come unasked and go to on_key(k, down), on_touch(x, y, down), on_scan(what, networks) (once a scan's packets are
    all there), on_frames(frames), on_mon_stats(stats) and on_ble(devices) (at BLE_DONE). Every SD_INFO (SD_GET's
    reply too: it may come unasked with any seq) goes to on_sd(card). Every VNC_STATE goes to on_vnc(state) and, as
    VNC_GET's reply, into the inbox; VNC_RESULTs go to on_vnc_scan(sources) at VNC_DONE."""

    def __init__(self, port, on_key=None, on_touch=None, on_scan=None, on_frames=None, on_mon_stats=None, on_ble=None,
                 on_sd=None, on_vnc=None, on_vnc_scan=None):
        self.port, self.on_key, self.on_touch, self.on_scan = port, on_key, on_touch, on_scan
        self.on_frames, self.on_mon_stats, self.on_ble, self.on_sd = on_frames, on_mon_stats, on_ble, on_sd
        self.on_vnc, self.on_vnc_scan = on_vnc, on_vnc_scan
        self.vnc_parts = []    # the Cast scan's sources so far
        self.parser, self.seq, self.inbox, self.last_send = Parser(MAX_SEND), 0, {}, 0.0
        self.scan_parts = {}   # index -> networks, of the scan coming in
        self.ble_parts = []    # the Bluetooth scan's devices so far
        self.crc = True   # False: packets go out with crc 0 (a HELLO_NO_CRC bulk session; self.parser.crc too)

    def send(self, type_, payload=b""):
        self.seq = (self.seq + 1) & 0xFF
        self.port.write(pack(type_, self.seq, payload, self.crc))
        self.last_send = time.monotonic()
        return self.seq

    def pump(self, timeout):
        """Reads what arrives within timeout; keys go to on_key at once, replies to the inbox."""
        for t, s, p in self.parser.feed(self.port.read(timeout)):
            if t == KEY:
                if len(p) == 2 and self.on_key:
                    self.on_key(p[0], bool(p[1]))
            elif t == TOUCH:
                if len(p) == 5 and self.on_touch:
                    x, y, down = struct.unpack("<HHB", p)
                    self.on_touch(x, y, bool(down))
            elif t == SCAN_RESULT:
                if len(p) < 3:
                    continue
                what, index, count, nets = parse_scan_result(p)
                if count == 0:   # firmware 0.14.2: the scan failed (before, a failure came as no networks)
                    self.scan_parts = {}
                    if self.on_scan:
                        self.on_scan(what, None)
                    continue
                if index == 0:
                    self.scan_parts = {}   # a new scan
                self.scan_parts[index] = nets
                if len(self.scan_parts) == count:
                    parts, self.scan_parts = self.scan_parts, {}
                    if self.on_scan:
                        self.on_scan(what, [n for i in sorted(parts) for n in parts[i]])
            elif t == FRAME:
                if p and self.on_frames:
                    self.on_frames(parse_frames(p))
            elif t == MON_STATS:
                if len(p) == 13 and self.on_mon_stats:
                    self.on_mon_stats(parse_mon_stats(p))
            elif t == BLE_RESULT:
                if len(p) >= 11:
                    self.ble_parts.append(parse_ble_result(p))
            elif t == BLE_DONE:
                devs, self.ble_parts = self.ble_parts, []
                if self.on_ble:
                    self.on_ble(devs)
            elif t == SD_INFO:
                if len(p) >= 18 and self.on_sd:
                    self.on_sd(parse_sd_info(p))
            elif t == VNC_STATE:
                try:
                    st = cydcast.parse_state(p)
                except ValueError:
                    st = None
                if st and self.on_vnc:
                    self.on_vnc(st)
                self.inbox.setdefault(s, (t, p))   # unasked ones use the board's own seqs: never over a real reply
            elif t == VNC_RESULT:
                try:
                    self.vnc_parts.append(cydcast.parse_result(p))
                except ValueError:
                    pass
            elif t == VNC_DONE:
                found, self.vnc_parts = self.vnc_parts, []
                if self.on_vnc_scan:
                    self.on_vnc_scan(found)
            else:
                if len(self.inbox) > 64:   # replies nobody waits for any more
                    self.inbox.clear()
                self.inbox[s] = (t, p)

    def wait(self, seq, type_, want=ACK, timeout=1.0):
        """The reply to packet seq (of type type_); other replies stay for their own waits."""
        deadline = time.monotonic() + timeout
        while True:
            if seq in self.inbox:
                t, p = self.inbox.pop(seq)
                if t == NAK:
                    raise Nak("CYD refused packet 0x%02x: %s" % (type_, NAK_REASONS.get(p[0] if p else 0, "?")))
                if t == want:
                    return p
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                raise LinkError("no reply to packet 0x%02x" % type_)
            self.pump(left)

    def request(self, type_, payload=b"", want=ACK, timeout=1.0):
        return self.wait(self.send(type_, payload), type_, want, timeout)


def handshake(link, top=BAUDS[0], first_wait=5.0, bauds=BAUDS, flags=0, try_wait=0.5, initial=BASE_BAUD):
    """HELLO at 115200 asking for the fastest rate that both ends can do; returns (info, baud). A CYD left at a high
    rate by a previous run falls back to 115200 by itself after 3 s of silence, hence the first, long wait. try_wait:
    how long each HELLO waits for its answer."""
    for baud in [b for b in bauds if b <= top]:
        link.port.set_baud(initial)
        deadline = time.monotonic() + first_wait
        info = None
        while info is None:
            try:
                info = link.request(HELLO, struct.pack("<IB", baud, flags), HELLO_ACK, try_wait)
            except LinkGone:   # the USB device went away: not a CYD still waking up
                raise
            except Nak:
                break
            except LinkError:
                if time.monotonic() > deadline:
                    raise LinkError("no CYD answered (is the cydscreen firmware on it?)")
        if info is None:
            continue
        link.port.drain()
        link.port.set_baud(baud)
        for _ in range(3):
            try:
                link.request(PING, b"", PONG, 0.6 * try_wait)   # 0.3 s on a cable, longer through a hotspot
                proto, w, h, bar_y, panel = struct.unpack_from("<BHHHB", info)
                out = {"proto": proto, "w": w, "h": h, "bar_y": bar_y, "panel": ("ILI9341", "ST7789")[panel & 1],
                       "fw": info[8:].decode("ascii", "replace"), "wifi_profile": bool(panel & PANEL_WIFI_PROFILE)}
                if panel & PANEL_HAS_CAPS:
                    out["caps"] = parse_caps(link.request(CAPS, b"", CAPS_R, max(1.0, try_wait)))
                    out["panel"] = out["caps"]["name"] or out["panel"]
                return out, baud
            except LinkGone:
                raise
            except LinkError:
                pass
        log.info("%d baud did not work, trying slower", baud)
        first_wait = 4.0
    raise LinkError("no baud rate worked")


def grove_resync(link):
    """Finish one truncated u16-length packet with harmless CRC-framed pings.

    Only used after losing a known P4 on the data UART. Old receivers have
    no idle parser reset. The first reply ends recovery immediately.
    """
    for _ in range(24):
        try:
            link.request(PING, bytes(3072), PONG, .06)
            return True
        except LinkGone:
            raise
        except LinkError:
            pass
    return False


def parse_caps(p):
    """CAPS_R -> {board, max_payload, max_rect_pix, queue_bytes, touch_points, bar_h, features (set), name}."""
    if len(p) < 36 or p[0] < 1:   # 20 bytes of fields, then the name
        raise LinkError("bad CAPS reply")
    _, board, max_payload, max_rect_pix, queue, touch, bar_h, bits = struct.unpack_from("<BBIIIBBI", p)
    return {"board": BOARD_IDS.get(board, "board %d" % board),
            "max_payload": min(max_payload, 0xFFFF),   # the packet length is a u16, whatever a board claims
            "max_rect_pix": max_rect_pix,
            "queue_bytes": queue, "touch_points": touch, "bar_h": bar_h,
            "features": {f for i, f in enumerate(CAPS_FEATURES) if bits >> i & 1},
            "name": p[20:36].split(b"\0")[0].decode("ascii", "replace"),
            "quality": p[36] if len(p) > 36 else None}   # chosen on the P4's Screen page: 0 best, 1 good, 2 fast


def picture_quality(cfg, info):
    """The JPEG quality: the setting, but no more than 40 when Fast is chosen on the P4's Screen page."""
    quality = cfg.num("quality", 30, 95)
    return min(quality, 40) if (info.get("caps") or {}).get("quality") == 2 else quality


def caps_value(info, key, default):
    """A CAPS limit when the board sent them, else the CYD's fixed one."""
    caps = info.get("caps")
    return caps[key] if caps is not None else default


def parse_diag(p):
    """DIAG_R -> {reset, reset_code, boots, uptime_s, max_loop_ms, max_loop_tag, recent_loop_ms, recent_loop_tag,
    wifi_drops, wifi_reason, wifi_reason_code, from format 2 (33 bytes) max_gap_ms, recent_gap_ms (the longest time
    between two loop passes), from format 5 (150 bytes, 0.13) profile (cable/wifi) and heap_largest_boot (before Wi-Fi
    started), from format 4 (145 bytes, 0.12.3) heap_largest (block) and uart_refused (UART begins
    refused for lack of heap), from format 3 (140 bytes, 0.12.2) heap_free, heap_min, heap_min_last_boot and crash:
    None or the last panic's {task, pc, cause, cause_code, vaddr, backtrace [hex], corrupted} ("unreadable": a dump
    that couldn't be read)}; ValueError if it is too short."""
    if len(p) < (25, 33, 140, 145, 150, 166, 234)[min(max(p[0], 1), 7) - 1] if p else True:
        raise ValueError("DIAG_R of %d bytes" % len(p))
    _, reset, boots, up, mx, mtag, rc, rtag, drops, why = struct.unpack_from("<BBIIIBIBIB", p)
    more = dict(zip(("max_gap_ms", "recent_gap_ms"), struct.unpack_from("<II", p, 25))) if p[0] >= 2 else {}
    if p[0] >= 3:
        more.update(zip(("heap_free", "heap_min", "heap_min_last_boot"), struct.unpack_from("<III", p, 33)))
        state, pc, cause, vaddr = struct.unpack_from("<BIII", p, 45)
        depth, bad = min(p[74], 16), p[75]
        more["crash"] = None if state == 0 else {"unreadable": True} if state != 1 else {
            "task": p[58:74].split(b"\0")[0].decode("ascii", "replace"), "pc": "0x%08x" % pc,
            "cause": EXC_CAUSES.get(cause, str(cause)), "cause_code": cause, "vaddr": "0x%08x" % vaddr,
            "backtrace": ["0x%08x" % a for a in struct.unpack_from("<%dI" % depth, p, 76)], "corrupted": bool(bad)}
    if p[0] >= 4:
        more["heap_largest"], more["uart_refused"] = struct.unpack_from("<IB", p, 140)
    if p[0] >= 5:
        prof, more["heap_largest_boot"] = struct.unpack_from("<BI", p, 145)
        more["profile"] = ("cable", "wifi")[prof] if prof < 2 else str(prof)
    if p[0] >= 6:   # the station (0.14.1); ages from the CYD's uptime, None: never
        err, begin, event, ev, st, restarts = struct.unpack_from("<iIIBBH", p, 150)
        more["station"] = {
            "connect_err": err, "begin_age_s": max(0, up - begin) / 1000 if begin else None,
            "event": STA_EVENTS.get(ev, str(ev)) if event else None,   # an event after DIAG's uptime: age 0
            "event_age_s": max(0, up - event) / 1000 if event else None,
            "status": WL_STATUS.get(st, str(st)), "restarts": restarts}
    if p[0] >= 7:   # 0.15.6: the main loop's own time per part since the last DIAG
        win, *us = struct.unpack_from("<I16I", p, 166)
        more["window_ms"] = win
        more["parts_ms"] = {(DIAG_TAGS[i] if i < len(DIAG_TAGS) else str(i)): u / 1000 for i, u in enumerate(us) if u}

    def tag(t):
        return DIAG_TAGS[t] if t < len(DIAG_TAGS) else str(t)
    return {"reset": RESET_NAMES.get(reset, str(reset)), "reset_code": reset, "boots": boots, "uptime_s": up / 1000,
            "max_loop_ms": mx, "max_loop_tag": tag(mtag), "recent_loop_ms": rc, "recent_loop_tag": tag(rtag),
            "wifi_drops": drops, "wifi_reason": WIFI_REASONS.get(why, str(why)), "wifi_reason_code": why, **more}


def diag_line(d):
    """One log line; the recent figures are since the CYD was last asked (asking starts them again)."""
    gap = ", max gap %(max_gap_ms)d ms (recent %(recent_gap_ms)d ms)" % d if "max_gap_ms" in d else ""
    return ("CYD diag: reset %(reset)s, boots %(boots)d, up %(uptime_s).0f s, max loop %(max_loop_ms)d ms "
            "(%(max_loop_tag)s), recent %(recent_loop_ms)d ms (%(recent_loop_tag)s)" % d + gap +
            ", wifi drops %(wifi_drops)d (last reason %(wifi_reason)s)" % d + crash_text(d))


def crash_text(d):
    """The format-3 tail of diag_line: heap, and the last crash if the CYD had one."""
    if "heap_free" not in d:
        return ""
    t = ", heap %d KB (min %d KB, last boot's min %d KB" % (d["heap_free"] // 1024, d["heap_min"] // 1024,
                                                            d["heap_min_last_boot"] // 1024)
    t += ", largest block %d KB)" % (d["heap_largest"] // 1024) if "heap_largest" in d else ")"
    if d.get("uart_refused"):
        t += ", %d UART begins refused (no heap)" % d["uart_refused"]
    if "profile" in d:
        t += ", %s profile (largest block at boot %d KB)" % (d["profile"], d["heap_largest_boot"] // 1024)
    s = d.get("station")
    if s:
        age = lambda a: "never" if a is None else "%.0f s ago" % a   # noqa: E731
        t += ", station %s: begin %s (connect %s), last event %s %s, %d watchdog restarts" % (
            s["status"], age(s["begin_age_s"]), "ok" if s["connect_err"] == 0 else "err %d" % s["connect_err"],
            s["event"] or "none", age(s["event_age_s"]), s["restarts"])
    c = d["crash"]
    if c and c.get("unreadable"):
        return t + ", last crash: a core dump that couldn't be read"
    if c:
        t += ", last crash: %s in task %s at %s (vaddr %s), backtrace %s%s" % (
            c["cause"], c["task"], c["pc"], c["vaddr"], " ".join(c["backtrace"]), " (corrupted)" if c["corrupted"] else "")
    return t


def read_diag(link, info, timeout=1.0):
    """The CYD's DIAG, or None: firmware before 0.12.1, or no answer (the link itself is left to the caller)."""
    if not supports(info, "diag"):
        return None
    try:
        return parse_diag(link.request(DIAG, b"", DIAG_R, timeout))
    except (Nak, LinkError, ValueError):
        return None


def picture_window(info, kind):
    """Packets in flight for the picture: 1 (stop and wait) on a cable to a CYD in its Wi-Fi memory profile, whose
    cable receive buffers are small (firmware 0.13); 4 over Wi-Fi (0.15: two frames of two bands, so the next frame
    is already there when the CYD finishes one; TCP keeps the bytes in check), and over USB to a big board (view_fit:
    the P4, whose high-speed USB and receive buffer keep several bands coming while it draws); else 2."""
    if kind == "wifi" or (kind == "usb" and supports(info, "view_fit")):
        return 4
    return 1 if info.get("wifi_profile") else 2


CABLE_PACKET_WIFI_PROFILE = 6000   # a picture packet on a cable to a CYD in its Wi-Fi profile: its Grove ring is 8 KB


def picture_limit(info, kind):
    """The largest picture packet payload: small on a cable to a CYD in its Wi-Fi memory profile (one packet in
    flight must still fit its 8 KB Grove ring while its loop is busy with Wi-Fi), else MAX_PAYLOAD."""
    return CABLE_PACKET_WIFI_PROFILE if picture_window(info, kind) == 1 else caps_value(info, "max_payload", MAX_PAYLOAD)


def wifi_profile_after(ssid, keep_off):
    """The memory profile a CYD (firmware 0.13) boots into with this network saved: Wi-Fi when the radio is on."""
    return bool(ssid) and not keep_off


def fw_at_least(info, *version):
    try:
        return tuple(int(v) for v in info["fw"].split(".")[:3]) >= version
    except (KeyError, ValueError):
        return False


# What a CYD can do. Firmware without CAPS (every CYD so far): by its version, the release that brought it. A board
# that answers CAPS (the ESP32-P4 "CYD XL"): by its feature bits only, whatever its version string says.
FEATURE_SINCE = {"zlib": (0, 3, 0), "sleep": (0, 5, 0), "ota": (0, 6, 0), "no_bar": (0, 7, 0), "stretch": (0, 7, 1),
                 "zoom": (0, 7, 2), "wifi_link": (0, 8, 0), "scan": (0, 9, 0), "touch_mode": (0, 9, 0),
                 "monitor": (0, 10, 0), "keep_off": (0, 12, 0), "store": (0, 12, 0), "diag": (0, 12, 1),
                 "profiles": (0, 13, 0), "bar": (0, 15, 10)}


def use_raw(info, kind):
    """RAWRECT only for a board with CAPS "raw" on USB; Wi-Fi keeps zlib/JPEG."""
    return supports(info, "raw") and kind == "usb"


def use_bulk(info):
    """The board's USB vendor bulk interface (P4 firmware 1.0.5) instead of its CDC tty."""
    return supports(info, "bulk")


def bulk_link(link, flags=0, lib=None, info=None):
    """The board behind link (a USB CDC tty) over its vendor bulk interface: (a new Link with link's callbacks,
    info), handshaken there. link's port stays open and silent, for the caller to close or keep. OSError, LinkError.
    info: the CDC handshake's; with CAPS "no_crc" the bulk session goes without cydproto's CRC (USB has its own)."""
    port = UsbBulk.open(lib=lib)
    no_crc = info is not None and supports(info, "no_crc")
    try:
        bl = Link(port, link.on_key, link.on_touch, link.on_scan, link.on_frames, link.on_mon_stats, link.on_ble,
                  link.on_sd, link.on_vnc, link.on_vnc_scan)
        bl.parser.crc = not no_crc   # the board's replies may already come without it; the HELLO itself still has one
        info, _ = handshake(bl, BASE_BAUD, first_wait=2.0, bauds=(BASE_BAUD,), flags=flags | (HELLO_NO_CRC if no_crc else 0))
        bl.crc = not no_crc
    except BaseException:
        port.close()
        raise
    return bl, info


def supports(info, feature):
    caps = info.get("caps")
    if caps is not None:
        return feature in caps["features"]
    since = FEATURE_SINCE.get(feature)
    return since is not None and fw_at_least(info, *since)


def set_bar(link, info, on):
    """The key bar on or off without a HELLO; False (nothing sent) before firmware 0.15.10: HELLO again instead."""
    if not supports(info, "bar"):
        return False
    link.request(BAR, bytes([bool(on)]), ACK)
    info["bar_y"] = info["h"] - caps_value(info, "bar_h", info["h"] - 192) if on else info["h"]
    return True


def jpeg_encoder():
    """A function (RGB565 LE bytes, w, h, quality) -> baseline JPEG, or None without Pillow."""
    try:
        import io
        from PIL import Image
    except ImportError:
        return None

    def encode(pix, w, h, quality):
        out = io.BytesIO()   # Pillow unpacks RGB565 LE itself ("BGR;16"): 0.15.8, ~2.4 ms a band less than numpy
        Image.frombuffer("RGB", (w, h), pix, "raw", "BGR;16", 0, 1).save(out, "JPEG", quality=quality,
                                                                       subsampling=0 if quality >= 85 else 2)
        return out.getvalue()
    return encode


class Mirror:
    """Sends the screen as it changes.

    Encodings (firmware 0.3+): FILL for one colour, ZRECT (zlib) for everything else, lossless. With codec "auto", a
    change that compresses badly losslessly (photos, gradients) and at least twice as well as JPEG goes as JPEG
    instead, and once the screen has rested for `refine_after` s that area is sent again losslessly, so it ends up
    exact. Up to `window` packets are in flight (the CYD decodes one while the next arrives). Older firmware: RLE,
    one packet at a time."""
    JPEG_MIN_LOSSLESS = 6000   # smaller changes always go lossless: text and boxes stay sharp
    # While the CYD decodes the oldest packet in flight (already out of its UART ring: 32 KB on Grove, 8 KB on USB), the
    # ones behind it wait in that ring: those may add up to this much (window 2; the Wi-Fi profile uses window 1)
    QUEUED_BYTES = 14000

    def __init__(self, link, source, info, period=0.1, follow_backlight=True, status=True, codec="auto",
                 quality=80, window=2, refine_after=0.4, fast_period=0.03, motion_quality=60, report=60,
                 wifi_stream=None):
        self.link, self.src, self.info, self.period = link, source, info, period
        self.fast_period, self.report = fast_period, report
        self.motion_quality = min(motion_quality, quality)
        self.idle_wake = None
        self.redraw_after_input = False
        self.recent = []         # changed or not, the last 5 reads: motion lowers the JPEG quality
        self.key_at = None       # when a CYD key was last pressed: the next update tells the key-to-screen time
        self.frame_ms, self.key_ms = [], []
        on_key = link.on_key

        def key_hook(k, down):
            if down:
                self.key_at = time.monotonic()
            if on_key:
                on_key(k, down)
        link.on_key = key_hook
        self.follow_backlight, self.status = follow_backlight, status
        self.note = ""   # put before the status line's text (mode Apps: "Keyboard: here")
        self.w, self.h = source.w, source.h
        self.vw, self.vh = min(self.w, info["w"]), min(self.h, info["bar_y"])   # what fits above the keys
        self.ox = (info["w"] - self.vw) // 2
        self.oy = 0   # set_status(False) (the service) centres the picture when there is no status line
        self.view_h = 0   # set_fill(): the CYD scales our vh rows to its whole area (firmware 0.7.1; zoom 0.7.2)
        self.zoom = False
        self.video_q, self.half, self.vid = None, False, None   # set_source(): a video's JPEG quality, half size, stats
        self.bar, self.bar_state, self.bar_pix, self.bar_due = None, None, None, False   # show_bar(): the tap bar
        self.frames = self.sent = self.acked = 0
        self.stream = None
        zlib_ok = supports(info, "zlib")
        self.jpeg = jpeg_encoder() if zlib_ok and codec in ("auto", "jpeg") else None
        if codec == "rle" or not zlib_ok:
            self.codec = "rle"
        else:
            self.codec = codec if codec == "zlib" or self.jpeg else "zlib"
        self.quality, self.refine_after = quality, refine_after
        self.window = window if zlib_ok else 1   # older firmware has an 8 KB receive buffer
        self.limit = min(getattr(link.port, "max_payload", MAX_PAYLOAD) if not info.get("caps") else
                         getattr(link.port, "max_payload", info["caps"]["max_payload"]), caps_value(info, "max_payload", MAX_PAYLOAD))
        self.queued = caps_value(info, "queue_bytes", self.QUEUED_BYTES)   # what may wait in the CYD's receive buffer
        self.rect_rows = max(1, caps_value(info, "max_rect_pix", MAX_RECT_PIX) // max(1, info["w"]))   # 40 on a CYD
        self.pending = []   # (seq, type, bytes) sent, not acknowledged yet
        self.out = None     # a list: _put collects a frame's packets here (encoded while the last one decodes)
        self.resend = False  # settle() lost a packet: the whole screen goes again
        self.lossy = None   # (x0, y0, x1, y1) shown as JPEG: to send again losslessly
        self.by_codec = {}
        self.raw = False    # RAWRECT, no zlib: the service sets it for a board with CAPS "raw" on USB
        self.held = False   # a cast owns the board's screen (the service sets it): nothing drawn, keys and PINGs only

        if wifi_stream is not None:
            self.configure_stream("wifi", wifi_stream)

    def _crop_source(self, frame):
        if (self.src.w, self.src.h) != (self.w, self.h):   # its size changed (Apps mode's virtual screen): it all again
            if getattr(self.src, "adaptive", None) and self.video_q is not None:
                # The next JPEG carries its VIEW. Keep the player, timing and quality
                # intact, without clearing the panel between adaptive sizes.
                self.w, self.h = self.vw, self.vh = self.src.w, self.src.h
                self.view_h = self.vh if self.vh < self.info["bar_y"] else 0
                self.zoom = bool(self.view_h)
                self.ox, self.oy = (self.info["w"] - self.vw) // 2, 0
                self.bar, self.bar_state, self.bar_due = None, None, False
                self.shown = self.lossy = None
                return frame
            self.set_source(self.src)
            return None
        return frame if (self.vw, self.vh) == (self.w, self.h) else crop(frame, self.w, 0, 0, self.vw, self.vh)

    # ---- packets in flight ----
    def _put(self, type_, payload, kind):
        if self.out is not None:
            return self.out.append((type_, payload, kind))
        queued = float("inf") if isinstance(self.link.port, TcpPort) else self.queued   # a UART ring's room
        while self.pending and (len(self.pending) >= self.window or
                                sum(n for _, _, n in self.pending[1:]) + len(payload) + OVERHEAD > queued):
            self._ack_oldest()
        self.pending.append((self.link.send(type_, payload), type_, len(payload) + OVERHEAD))
        self.sent += len(payload)
        self.by_codec[kind] = self.by_codec.get(kind, 0) + len(payload)

    def _ack_oldest(self):
        seq, type_, size = self.pending.pop(0)
        try:
            if self.stream and self.stream.transport == "p4_uart":
                # Allow for serialization and decoding, without a one-second
                # stall when the legacy P4 dropped a byte.
                self.link.wait(seq, type_, timeout=.25 + 10*size/getattr(self.stream, "baud", P4_UART_BAUD))
            else:
                self.link.wait(seq, type_)
        except Nak:
            self.pending = []   # the rest of this frame is resent with the whole screen
            raise
        self.acked += 1

    def flush(self):
        while self.pending:
            self._ack_oldest()

    def settle(self):
        """Nothing in flight, for a job that uses the link (the service's control socket): a refused or lost packet
        has the whole screen sent again (resend)."""
        try:
            self.flush()
        except Nak as e:
            log.warning("%s; sending the whole screen again", e)
            self.resend = True
        except LinkError as e:
            self.recover(e)
            self.resend = True

    def _ack_ready(self):
        """The replies already in for the packets in flight (the screen still: a refused last frame is caught)."""
        while self.pending and self.pending[0][0] in self.link.inbox:
            self._ack_oldest()

    # ---- encodings ----
    def lossless(self, frame, x, y, w, h):
        pix = crop(frame, self.vw, x, y, w, h)
        head = struct.pack("<4H", x + self.ox, y + self.oy, w, h)
        if pix == pix[:2] * (w * h):
            return self._put(FILL, head + pix[:2], "fill")
        if self.raw:   # its size is known: bands of as many whole rows as fit a packet, in one go
            rows = max(1, (self.limit - 8) // (2 * w))
            for r in range(0, h, rows):
                n = min(rows, h - r)
                band = struct.pack("<4H", x + self.ox, y + self.oy + r, w, n)
                self._put(RAWRECT, band + pix[2 * w * r:2 * w * (r + n)], "raw")
            return
        type_, body = (RECT, rle_encode(pix)) if self.codec == "rle" else (ZRECT, zlib.compress(pix, 1))
        if 8 + len(body) > self.limit and h > 1:   # compressed, so its size isn't known before: top half, then bottom half
            self.lossless(frame, x, y, w, h // 2)
            return self.lossless(frame, x, y + h // 2, w, h - h // 2)
        self._put(type_, head + body, "rle" if type_ == RECT else "zlib")

    def _jpeg_parts(self, frame, x, y, w, h, halve=True):
        """[(y, JPEG)] covering the area: in two bands of whole 16-row blocks (firmware 0.4 decodes them on its two
        cores at once), each split further until it can wait in the CYD's receive buffer behind another."""
        if halve and h >= 32:
            half = max(16, h // 2 // 16 * 16)   # the top band to core 0, the rest to core 1 (0.15.7: even again)
            return self._jpeg_parts(frame, x, y, w, half, False) + self._jpeg_parts(frame, x, y + half, w, h - half,
                                                                                   False)
        moving = sum(self.recent) >= 3 or getattr(self.src, "motion", False)
        q = self.video_q or (self.motion_quality if moving else self.quality)
        body = self.jpeg(crop(frame, self.vw, x, y, w, h), w, h, q)
        if 4 + len(body) <= min(self.limit, self.queued - OVERHEAD) or h <= 16:
            return [(y, body)]
        half = max(16, h // 2 // 16 * 16)
        return self._jpeg_parts(frame, x, y, w, half, False) + self._jpeg_parts(frame, x, y + half, w, h - half,
                                                                               False)

    def configure_stream(self, kind, mode):
        caps = self.info.get("caps") or {}
        if kind not in ("wifi", "usb", "spi", "p4_uart") or caps.get("board") != "p4" or not all(
                supports(self.info, f) for f in ("jpeg_hw", "view_fit")):
            return
        if not self.stream:
            self.stream = p4stream.Stream()
            self.stream.transport = kind
            if kind == "wifi":
                self.window = 3
            elif kind == "p4_uart":
                self.window = 1  # no flow control on the UART pair
        mode = mode if mode in p4stream.MODES else "auto"
        if self.video_q is not None and getattr(self.src, "direct_mode", None):
            if self.src.adaptive:
                self.src.adaptive.policy.mode = mode
            else:
                mode = self.src.direct_mode   # a fixed rawvideo pipe keeps its dimensions until the next play
        if mode != self.stream.mode:
            self.stream.mode = mode
            self.reset = True

    def _stream_view(self, size):
        if self.stream.size == size:
            return
        w, h = size or (self.vw, self.view_h)
        view = struct.pack("<HBH", 0 if h == 480 else h, self.zoom, w)
        if (size and self.video_q is not None and self.stream.transport == "wifi"
                and self.stream.fps == 30 and self.info["bar_y"] == 480
                and self.info["w"] == 800 and fw_at_least(self.info, 1, 3, 0)):
            view += bytes([30])  # independent P4 presentation clock for wireless video only
        self._put(VIEW, view, "view")
        self.stream.size = size
        self.view_active = bool(size or self.view_h)

    def exact(self):
        """Best chosen on the P4's Screen page, Encoding left at Auto: cp0's own screen goes without loss."""
        return (self.codec == "auto" and self.video_q is None and (self.vw, self.vh) != (800, 480)
                and (self.info.get("caps") or {}).get("quality") == 0)

    def _stream_frame(self, cur, motion):
        s = self.stream
        if s.transport != "wifi" and self.video_q is None:
            return False  # retain native wired UI and lossless edits
        if self.bar or self.codec not in ("jpeg", "auto") or s.failed or self.exact():
            return False
        if self.video_q is not None and getattr(self.src, "direct_mode", None):
            size = self.vw, self.vh
            if size not in p4stream.SIZES.values() or len(cur) != 2*self.vw*self.vh:
                return False
        elif (self.vw, self.vh) == (800, 480):
            size = s.choose(time.monotonic(), motion)
            if not size:
                return False
        elif (self.vw, self.vh) == (320, 170) and self.view_h:
            # CM0's encoder requires aligned rows. VIEW crops the padding.
            size = (320, 170)
            cur = bytes(cur) + bytes(320 * 6 * 2)
        elif self.half and (self.vw, self.vh) == (400, 240):
            size = (400, 240)
        else:
            return False
        encode_size = (320, 176) if size == (320, 170) else size
        quality = self.video_q or self.quality
        if s.grove and s.mode == "auto" and self.video_q is not None:
            quality = min(quality, s.grove.quality)
        jpg = s.compress(cur, encode_size, quality, self.limit)
        if s.grove and self.video_q is not None:
            s.grove.observe(len(jpg) + OVERHEAD + 4 if jpg else self.limit)
        if not jpg:
            return False
        self._stream_view(size)
        # VIEW reads a horizontally centred region of the board's canvas.
        self._put(JPEG, struct.pack("<HH", (self.info["w"] - size[0]) // 2, 0) + jpg, "jpeg_hw")
        self.lossy = (0, 0, self.vw, self.vh) if s.mode == "auto" and self.video_q is None else None
        return True

    def send_frame(self, prev, cur):
        """Sends what changed from prev to cur (all of cur when prev is None); returns the number of rectangles."""
        hud = getattr(self.src, "pattern_hud", None)
        if self.video_q is not None and isinstance(hud, p4stream.PatternHUD):
            mode = "half" if self.half else self.stream.mode if self.stream else "full"
            cur = hud.draw(cur, self.vw, self.vh, mode, self.stream.fps if self.stream else 30, time.monotonic())
        motion = self.video_q is not None or getattr(self.src, "motion", False)   # 0.18.3: the maze too
        if self.stream:
            if self._stream_frame(cur, motion):
                return 1
            if self.stream.size:
                self._stream_view(None)
                prev = self.lossy = None   # redraw all rows at native coordinates
        if motion and prev is not None:
            # a video: all JPEG, only the changed rows' span counts (static letterbox bars stay out); comparing rows
            # costs ~0.1 ms where dirty_rects took ~8 ms a frame on cp0
            rb = 2 * self.vw
            rows = [y for y in range(self.bar["top"] if self.bar else self.vh)   # the tap bar's rows stay out
                    if prev[y * rb:(y + 1) * rb] != cur[y * rb:(y + 1) * rb]]
            rects = [(0, rows[0], self.vw, rows[-1] - rows[0] + 1)] if rows else []
        else:
            rects = dirty_rects(prev, cur, self.vw, self.bar["top"] if self.bar else self.vh, max_rows=self.rect_rows)
            self.bar_due = self.bar_due or self.bar is not None   # all of it again: the bar too, after the picture
        if not rects:
            return 0
        if self.jpeg and not self.exact():
            x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
            x1, y1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
            always = self.codec == "jpeg" or motion   # a video or the maze: no zlib try
            exact = (sum(len(zlib.compress(crop(cur, self.vw, *r), 1)) for r in rects)
                     if self.codec == "auto" and not always else 0)
            if always or exact > self.JPEG_MIN_LOSSLESS:
                parts = self._jpeg_parts(cur, x0, y0, x1 - x0, y1 - y0)
                fits = max(len(b) for _, b in parts) + 4 <= self.limit   # a 16-row part isn't split further
                if fits and (always or 2 * sum(len(b) for _, b in parts) < exact):
                    for yy, body in parts:
                        self._put(JPEG, struct.pack("<2H", x0 + self.ox, yy + self.oy) + body, "jpeg")
                    if self.video_q is None:   # a video is never refined; the maze once it stops (left)
                        l = self.lossy or (x0, y0, x1, y1)
                        self.lossy = (min(l[0], x0), min(l[1], y0), max(l[2], x1), max(l[3], y1))
                    return len(rects)
        for r in rects:
            self.lossless(cur, *r)
        return len(rects)

    def show_bar(self, state):
        """The tap bar (cydbar) over the bottom of the video, from this pass on: its rows are left out of the frames
        and it is sent losslessly after them, again whenever state changes."""
        if self.bar is None:
            self.bar = cydbar.layout(self.vw, self.vh, self.info["bar_y"] / self.view_h if self.view_h else 1.0)
        elif state == self.bar_state:
            return
        self.bar_state, self.bar_pix, self.bar_due = state, cydbar.draw(self.vw, self.bar, state), True

    def hide_bar(self):
        if self.bar is not None:   # the next frame is sent whole: video over the bar's rows again
            self.bar, self.bar_state, self.bar_due, self.resend = None, None, False, True

    def _send_bar(self):
        self.bar_due = False
        top, h = self.bar["top"], self.bar["height"]
        pix = bytes(2 * self.vw * top) + self.bar_pix   # lossless() crops from a whole picture
        for y in range(top, top + h, self.rect_rows):   # max_rect_pix: 40 rows of 320 on a CYD
            self.lossless(pix, 0, y, self.vw, min(self.rect_rows, top + h - y))

    def screen_to_source(self, x, y):
        """A tap on the CYD's screen -> our picture's pixel: the inverse of the CYD's VIEW (firmware mapY, zoomCols)."""
        bar_y, sw = self.info["bar_y"], self.info["w"]
        if self.view_h and supports(self.info, "view_fit"):
            sx, sy, x0, y0 = self.fitted()
            return int((x - x0) / sx), int((y - y0) / sy)
        if self.view_h:
            if self.zoom:
                x = (x + (sw * bar_y // self.view_h - sw) // 2) * self.view_h // bar_y
            y = y * self.view_h // bar_y
        return x - self.ox, y - self.oy

    def fitted(self):
        """VIEW_FIT (the P4 board): the scale both ways and the top-left of our picture on its screen, as its firmware
        works them out (display_view: steps of 1/16; zoom the smaller of the two)."""
        sw, area = self.info["w"], self.info["bar_y"]
        if (sw, area, self.vw, self.view_h) == (800, 480, 480, 288) and fw_at_least(self.info, 1, 2, 7):
            return 5/3, 5/3, 0, 0
        sx, sy = int(sw / self.vw * 16) / 16, int(area / self.view_h * 16) / 16
        if self.zoom:
            sx = sy = min(sx, sy)
        return sx, sy, (sw - int(self.vw * sx)) // 2, (area - int(self.view_h * sy)) // 2

    def source_to_screen(self, x, y):
        """Our picture's pixel -> the CYD's screen: screen_to_source's inverse (jbweb's mirror taps the picture)."""
        bar_y, sw = self.info["bar_y"], self.info["w"]
        if self.view_h and supports(self.info, "view_fit"):
            sx, sy, x0, y0 = self.fitted()
            return int((x + 0.5) * sx) + x0, int((y + 0.5) * sy) + y0   # the middle of its scaled pixel
        x, y = x + self.ox, y + self.oy
        if self.view_h:
            if self.zoom:
                x = x * bar_y // self.view_h - (sw * bar_y // self.view_h - sw) // 2
            y = y * bar_y // self.view_h
        return x, y

    def refine(self, cur):
        """Sends the JPEG-shown area again, losslessly."""
        if self.stream and self.stream.size:
            self._stream_view(None)
            self.stream.reset()
        x0, y0, x1, y1 = self.lossy
        self.lossy = None
        for y in range(y0, y1, self.rect_rows):
            self.lossless(cur, x0, y, x1 - x0, min(self.rect_rows, y1 - y))

    # ---- the loop ----
    def set_source(self, source, quality=None, half=False):
        """Show something else from the next frame on (the service's modes): the area is cleared and sent whole.
        quality: a video: every change goes as JPEG at this quality (4:2:0), never refined losslessly. half: its frames
        are half the area's width and height, and the CYD draws each pixel 2x2 (VIEW zoom; the caller checks 0.7.2)."""
        self.src, self.w, self.h = source, source.w, source.h
        self.vw, self.vh = min(self.w, self.info["w"]), min(self.h, self.info["bar_y"])
        self.ox = (self.info["w"] - self.vw) // 2
        self.lossy, self.reset = None, True
        self.video_q, self.half = quality, half
        if self.stream and quality:
            stream = self.stream
            stream.grove = (p4stream.GroveBudget(getattr(stream, "baud", P4_UART_BAUD), stream.fps)
                            if stream.transport == "p4_uart" else None)
            if getattr(source, "adaptive", None):
                source.adaptive.policy.grove = stream.grove
                if stream.grove and stream.mode == "auto":
                    source.target = p4stream.SIZES["performance"]
        self.bar, self.bar_state, self.bar_due = None, None, False
        self.vid = {"frames": 0, "bytes": 0, "ms": 0.0, "next": 0.0, "b0": None, "b1": None} if quality else None
        if quality and not self.jpeg and self.codec != "rle":
            self.jpeg = jpeg_encoder()
        if half or getattr(source, "direct_mode", None):
            self.set_fill("zoom")
        self.set_status(self.status)

    def set_fill(self, how):
        """Fill the CYD's whole picture area with ours, scaled on the CYD: "stretch" (both ways to fit), "zoom" (the
        same both ways, the sides cropped), or anything else for 1:1. Older firmware stays 1:1."""
        how = "zoom" if self.half or getattr(self.src, "direct_mode", None) else "stretch" if how is True else how   # half: 2x2, whatever the Fill setting
        fit = supports(self.info, "view_fit")   # a big board (P4): VIEW scales the width too
        if fit and how not in ("stretch", "zoom") and 2 * self.vw <= self.info["w"]:
            how = "zoom"   # 1:1 on a screen twice the picture's size is a stamp: fitted instead
        ok = how == "stretch" and supports(self.info, "stretch") or how == "zoom" and supports(self.info, "zoom")
        v = self.vh if ok and (self.vh < self.info["bar_y"] or fit and self.vw < self.info["w"]) else 0
        z = bool(v) and how == "zoom"
        if (v, z) != (self.view_h, self.zoom):
            self.view_h, self.zoom, self.reset = v, z, True
            self.bar = None   # show_bar() lays the tap bar out again for the new row height

    def set_status(self, on):
        """The status line under the picture, or none (the picture then centred in the area)."""
        self.status = on and not self.view_h   # a filled area leaves no room for it
        on = self.status
        oy = 0 if on or self.view_h else (self.info["bar_y"] - self.vh) // 2
        if oy != getattr(self, "oy", 0):
            self.reset = True   # everything moves: clear and send it all
        self.oy = oy

    def run(self, stop=lambda: False, hook=None):
        """The mirror loop. hook(self), if given, runs on every pass (the service: settings, modes, power)."""
        link = self.link
        self.reset, self.last_change = True, time.monotonic()
        prev, bl, text, next_status, t_report = None, None, None, 0.0, time.monotonic()
        note = ""
        still_since = time.monotonic()
        while not stop():
            # 0.15: this frame is read and encoded while the CYD still decodes the last ones (their packets in flight,
            # up to `window`); a job in the hook settles them first (Ctl.tick)
            t0 = time.monotonic()
            if self.held:   # a cast: no read, no picture, bar or status line; the reset when it ends redraws it all
                if hook:
                    hook(self)
                if self._idle(t0 + 0.02):
                    prev = None
                continue
            if getattr(self, "touch_pending", False) and hook:
                # Dispatch input before encoding the next frame. Press/release
                # events are kept in order by the service tap queue.
                self.touch_pending = False
                hook(self)
            cur, out = prev, None
            if not self.reset:
                try:
                    cur = self._crop_source(self.src.read())
                except OSError as e:
                    log.warning("screen read failed: %s", e)
            changed = cur is not None and cur != prev
            if changed:
                self.out = []
                try:
                    self.send_frame(prev, cur)
                finally:
                    out, self.out = self.out, None
            if hook:
                hook(self)
            if self.held:   # the hook learned of a cast: out stays unsent
                continue
            if self.resend:   # out was made against a screen the CYD didn't get
                prev, changed, self.resend = None, False, False
            if self.reset:   # a new source: clear and send it all (next pass; out was made against the old one)
                if self.stream:
                    self.stream.reset()
                    self.lossy = None
                if supports(self.info, "stretch"):
                    if (getattr(self, "preserve", False) and not self.view_h and
                            (self.vw, self.vh) == (self.info["w"], self.info["bar_y"]) and
                            not getattr(self, "view_active", False)):
                        # HELLO already selected native coordinates. Sending
                        # VIEW again would clear the last picture on 1.3.3.
                        pass
                    elif supports(self.info, "view_fit"):   # the picture's width too: scaled both ways
                        link.request(VIEW, struct.pack("<HBH", self.view_h, self.zoom, self.vw))
                    else:
                        link.request(VIEW, struct.pack("<HB", self.view_h, 1) if self.zoom else struct.pack("<H", self.view_h))
                self.view_active = bool(self.view_h)
                if not (getattr(self, "preserve", False) and (self.view_h or
                        (self.vw, self.vh) == (self.info["w"], self.info["bar_y"]))):
                    link.request(FILL, struct.pack("<5H", 0, 0, self.info["w"], self.info["bar_y"], 0))
                prev, text, self.reset, changed = None, None, False, False
            self.recent = (self.recent + [changed])[-5:]
            try:
                if changed:
                    sent0 = self.sent
                    for type_, payload, kind in out:
                        self._put(type_, payload, kind)
                        if getattr(self, "touch_pending", False) and hook and len(out) > 1:
                            # Discard the unsent tail and redraw from the new UI.
                            self.resend = True
                            break
                    prev, still_since, self.last_change = cur, t0, t0
                    self.shown = cur   # what the CYD shows now (Control's frame: jbweb's mirror)
                    self.frames += 1
                    done = time.monotonic()
                    self.frame_ms.append(1000 * (done - t0))
                    if self.vid is not None:
                        self._video_tick(self.sent - sent0, done - t0, done)
                    if self.key_at is not None and done - self.key_at < 2:
                        self.key_ms.append(1000 * (done - self.key_at))
                    self.key_at = None
                elif self.lossy and cur is not None and t0 - still_since >= self.refine_after:
                    self.refine(cur)
                    self.flush()
                if self.bar_due:   # after this pass's frame, which may still cover its rows
                    self._send_bar()
            except Nak as e:
                log.warning("%s; sending the whole screen again", e)
                prev = None
            except LinkError as e:   # a reply lost on the way back: catch up instead of starting over
                self.recover(e)
                prev = None
            if self.follow_backlight:
                lvl = backlight_level()
                if lvl is not None and lvl != bl:
                    link.request(BACKLIGHT, bytes([lvl]))
                    bl = lvl
            if self.status and self.vh + 20 <= self.info["bar_y"] and (t0 >= next_status or self.note != note):
                note = self.note
                s = (note + "   " if note else "") + status_text()
                if s != text:
                    link.request(STATUS, s.encode("ascii", "replace")[:60])
                    text = s
                next_status = t0 + 5
            if t0 - t_report >= self.report:
                self.log_report(t0 - t_report)
                t_report = t0
            # fast after a change (motion), unless the source says its changes aren't motion (Home's HUD each second)
            period = self.fast_period if t0 - still_since < 1.0 and getattr(self.src, "fast", True) else self.period
            if self.stream and self.stream.size and self.fast_period < .2:
                if self.video_q is not None and not changed and t0 - still_since < .1:
                    # FFmpeg paces playback. A poll just before the next frame must not cost a full frame.
                    period = .002
                elif changed:
                    period = min(period, 1/60)
            # The hook processes taps after the source read. Pick up its new pixels immediately.
            if self.redraw_after_input:
                self.redraw_after_input = False
                period = 0
            if self._idle(t0 + period):
                prev = None

    def _idle(self, until):
        """Until then: keys, PINGs to keep the link alive, the ACKs coming in. True: the whole screen goes again."""
        link, again = self.link, False
        while True:
            left = until - time.monotonic()
            if left <= 0:
                return again
            if time.monotonic() - link.last_send > 1.0:
                try:
                    link.request(PING, b"", PONG, 0.5)
                except LinkError as e:
                    self.recover(e)
                    again = True
            wake = self.idle_wake
            if wake and wake():
                return again
            link.pump(min(left, .05) if wake else left)
            try:
                self._ack_ready()
            except Nak as e:
                log.warning("%s; sending the whole screen again", e)
                again = True
            if wake and wake():
                return again

    def _video_tick(self, nbytes, secs, now):
        """A video frame went out: counted, and every 2 s the CYD's busy time (PONG) for its decode time per frame."""
        v = self.vid
        v["frames"] += 1
        v["bytes"] += nbytes
        v["ms"] += 1000 * secs
        if now >= v["next"]:
            v["next"] = now + 2.0
            b = cyd_busy(self.link)
            if b is not None:
                v["b0"] = v["b0"] or (v["frames"], b)
                v["b1"] = (v["frames"], b)

    def video_stats(self):
        """The video so far: bytes and host time per frame, the CYD's decode and draw time per frame (main loop, and
        its core-0 JPEG worker in the cable profile; null until two PONGs), and the picture (half: 2x2 on the CYD)."""
        v = self.vid
        if v is None:
            return {}
        n = max(v["frames"], 1)
        out = {"frame_bytes": v["bytes"] // n, "frame_ms": round(v["ms"] / n, 1), "cyd_ms": None, "worker_ms": None,
               "half": self.half, "quality": self.video_q}
        if v["b0"] and v["b1"][0] > v["b0"][0]:
            (f0, b0), (f1, b1) = v["b0"], v["b1"]
            wrap = 2 ** 32 / 1e6   # the CYD's u32 microsecond counters
            out["cyd_ms"] = round(1000 * ((b1[0] - b0[0]) % wrap) / (f1 - f0), 1)
            if b0[2] is not None and b1[2] is not None:
                out["worker_ms"] = round(1000 * ((b1[2] - b0[2]) % wrap) / (f1 - f0), 1)
        return out

    def recover(self, err):
        """After a missing reply: the CYD is usually still there (one reply lost). Re-sync with PINGs and go on;
        LinkError if it doesn't answer (then the link starts over)."""
        self.pending = []
        self.recoveries = getattr(self, "recoveries", 0) + 1
        ic = self.link.port.icount() if hasattr(self.link.port, "icount") else None
        if self.stream and self.stream.transport == "p4_uart" and grove_resync(self.link):
            log.warning("P4 UART resynchronised after %s", err)
            return
        for _ in range(3):
            try:
                self.link.request(PING, b"", PONG, 0.3)
                log.warning("%s; recovered, sending the whole screen again (host UART overruns so far: %s)",
                            err, ic[3] if ic else "?")
                return
            except LinkError:
                pass
        raise err

    def log_report(self, secs):
        def ms(v):
            return "avg %.0f / max %.0f ms" % (sum(v) / len(v), max(v)) if v else "-"
        log.info("last %ds: %d frames (%.1f/s), %d KB (%s); time per frame %s; key to screen %s (%d keys)",
                 secs, self.frames, self.frames / max(secs, 1e-6), self.sent // 1024,
                 ", ".join("%s %d KB" % (k, v // 1024) for k, v in sorted(self.by_codec.items())) or "-",
                 ms(self.frame_ms), ms(self.key_ms), len(self.key_ms))
        self.frames = self.sent = 0
        self.by_codec, self.frame_ms, self.key_ms = {}, [], []

    def bench(self, secs):
        """Sends the whole screen again and again for secs seconds: what the link really carries."""
        frame = self._crop_source(self.src.read())
        busy0 = cyd_busy(self.link)
        cpu0, t0, n, self.sent, self.by_codec = cpu_busy(), time.monotonic(), 0, 0, {}
        packets0, errors = self.acked, 0
        while time.monotonic() - t0 < secs:
            try:
                self.send_frame(None, frame)
                n += 1
            except LinkError as e:   # Nak included: count it, catch up as the live mirror does, go on
                errors += 1
                self.recover(e)
        self.flush()
        dt = time.monotonic() - t0
        cpu1, busy1 = cpu_busy(), cyd_busy(self.link)
        both = busy0 is not None and busy1 is not None
        return {"frames": n, "secs": dt, "fps": n / dt, "bytes": self.sent, "frame_bytes": self.sent // max(n, 1),
                "kbs": self.sent / dt / 1024, "packets": (self.acked - packets0) / dt, "codecs": dict(self.by_codec),
                "errors": errors, "mb": self.sent / 1e6,
                "cyd_busy": (busy1[0] - busy0[0]) / dt if both else None,
                "cyd_ms": 1000 * (busy1[0] - busy0[0]) / max(n, 1) if both else None,
                "push_ms": 1000 * (busy1[1] - busy0[1]) / max(n, 1) if both and busy1[1] is not None else None,
                "worker_ms": 1000 * (busy1[2] - busy0[2]) / max(n, 1) if both and busy1[2] is not None else None,
                "cpu": (cpu1[0] - cpu0[0]) / max(cpu1[1] - cpu0[1], 1) if cpu0 and cpu1 else None}


def cyd_busy(link):
    """(seconds decoding and drawing on this link, seconds of that handing pixels to the display) from the CYD
    (firmware 0.3+; the second from 0.3.1, else None), or None."""
    try:
        p = link.request(PING, b"", PONG, 0.5)
    except LinkError:
        return None
    if len(p) < 32:
        return None
    u = lambda off: struct.unpack_from("<I", p, off)[0] / 1e6 if len(p) >= off + 4 else None
    return u(28), u(32), u(36)   # main loop busy, display pushes (both cores), core-0 JPEG worker (0.4+)


def uart_errors(link):
    """The CYD's receive error counts on this link (firmware 0.2.2+ puts them in PONG), or why they are unknown."""
    for attempt in range(4):   # right after an error the CYD may still be inside a damaged packet (200 ms)
        try:
            p = link.request(PING, b"", PONG, 0.5)
            break
        except LinkError as e:
            if attempt == 3:
                return "unknown (%s)" % e
    if len(p) < 8:
        return "unknown (older firmware)"
    s = "frame %d, FIFO overflow %d, buffer full %d, other %d" % struct.unpack_from("<4H", p)
    if len(p) >= 14:
        s += "; packets ok %d, bad CRC %d, cut short %d" % struct.unpack_from("<3H", p, 8)
    if len(p) >= 28:
        s += " | other link: frame %d, FIFO overflow %d, buffer full %d, other %d; packets ok %d, bad CRC %d, " \
             "cut short %d" % struct.unpack_from("<7H", p, 14)
    ic = link.port.icount() if hasattr(link.port, "icount") else None
    if ic:
        s += "; host UART: rx %d tx %d, frame %d, overrun %d, buffer overrun %d" % ic
    return s


def cpu_busy():
    """(busy, total) jiffies over all CPUs from /proc/stat, interrupts included; None where there is none."""
    try:
        with open("/proc/stat") as f:
            v = [int(x) for x in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    idle = v[3] + (v[4] if len(v) > 4 else 0)
    return sum(v) - idle, sum(v)


def led_on(v):
    """A switch 'LED' brightness read as on: the kernel says 255 (max_brightness) for on, not 1."""
    return v not in (None, "", "0")


def led(name, value=None):
    """Reads (and with value, sets) one of the CardputerZero's switch 'LEDs' (grove_5v_out, grove_fun...)."""
    path = LEDS % name
    old = _read(path)
    if value is not None and led_on(old) != led_on(str(value)):
        with open(path, "w") as f:
            f.write(str(value))
    return old


# ---- finding the CYD ----
def usb_ports(vids=CYD_VIDS, sys_root="/sys"):
    """(tty path, USB identity) for each USB serial port of the given vendors ("vid", or "vid:pid" for one product);
    the identity changes on replug."""
    for tty in sorted(glob.glob(sys_root + "/class/tty/ttyUSB*") + glob.glob(sys_root + "/class/tty/ttyACM*")):
        d = os.path.realpath(os.path.join(tty, "device"))
        while d != "/" and not os.path.exists(os.path.join(d, "idVendor")):
            d = os.path.dirname(d)
        vid, pid = _read(os.path.join(d, "idVendor")), _read(os.path.join(d, "idProduct"))
        if vid in vids or "%s:%s" % (vid, pid) in vids:
            yield "/dev/" + os.path.basename(tty), (d, _read(os.path.join(d, "busnum")), _read(os.path.join(d, "devnum")))


MDNS = ("224.0.0.251", 5353)


def mdns_query(host, qid=0):
    """A one-question mDNS query for host's A record (sent from our own port: a "legacy unicast" query, so the answer
    comes back to that port)."""
    q = b"".join(bytes([len(label)]) + label for label in host.encode("ascii").split(b".")) + b"\0"
    return struct.pack(">6H", qid, 0, 1, 0, 0, 0) + q + struct.pack(">HH", 1, 1)   # type A, class IN


def _dns_name(p, o):
    """The (lower-case) name at offset o, compression pointers followed, and the offset after it there."""
    labels, end = [], None
    for _ in range(64):   # a pointer loop is malformed, not endless
        n = p[o]
        if n & 0xC0 == 0xC0:
            end = o + 2 if end is None else end
            o = (n & 0x3F) << 8 | p[o + 1]
            continue
        o += 1
        if not n:
            return ".".join(labels), o if end is None else end
        labels.append(p[o:o + n].decode("ascii", "replace").lower())
        o += n
    raise ValueError("DNS name pointer loop")


def mdns_answer(p, host):
    """host's IPv4 address from an mDNS response's records, or None (another name, no A record, malformed)."""
    try:
        _, flags, qd, an, ns, ar = struct.unpack_from(">6H", p)
        if not flags & 0x8000:   # a query, not a response
            return None
        o = 12
        for _ in range(qd):
            o = _dns_name(p, o)[1] + 4
        for _ in range(an + ns + ar):
            name, o = _dns_name(p, o)
            t, _, _, n = struct.unpack_from(">HHIH", p, o)
            o += 10
            if t == 1 and n == 4 and name == host.lower() and o + 4 <= len(p):
                return socket.inet_ntoa(p[o:o + 4])
            o += n
    except (IndexError, struct.error, ValueError):
        pass
    return None


def _ipv4_addrs():
    """This machine's IPv4 addresses (Linux SIOCGIFADDR per interface), loopback left out; [] where that fails."""
    import fcntl
    out = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for _, name in socket.if_nameindex():
            try:
                a = socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))[20:24])
            except OSError:
                continue
            if not a.startswith("127."):
                out.append(a)
    return out


def mdns_resolve(name, timeout=1.0, sock=None, addrs=None):
    """The IPv4 address of <name>.local by our own mDNS query, asked on every IPv4 interface (cp0's hotspot is
    rarely the default route), or None within timeout. For when avahi's tools aren't installed."""
    host = name + ".local"
    s = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        try:
            addrs = _ipv4_addrs() if addrs is None else addrs
        except (OSError, ImportError):
            addrs = []
        if sock is None:
            # The P4's responder answers to the group on port 5353 only, never back to the asker's port: share
            # 5353 with avahi-daemon (both reuse it) and join the group on each interface to hear that answer.
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_REUSEPORT", socket.SO_REUSEADDR), 1)
                s.bind(("", MDNS[1]))
            except OSError:
                pass   # 5353 not shareable: unicast-replying responders still answer
        for a in addrs or [None]:
            try:
                if a:
                    if sock is None:
                        try:
                            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                         socket.inet_aton(MDNS[0]) + socket.inet_aton(a))
                        except OSError:
                            pass
                    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(a))
                s.sendto(mdns_query(host), MDNS)
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            s.settimeout(left)
            ip = mdns_answer(s.recvfrom(9000)[0], host)
            if ip:
                return ip
    except OSError:   # socket.timeout too
        return None
    finally:
        s.close()


def avahi_resolve(name, run=subprocess.run):
    """The IPv4 address of <name>.local by mDNS (avahi-resolve-host-name, else our own query), or None (no name, no
    answer)."""
    tool = shutil.which("avahi-resolve-host-name")
    if not name:
        return None
    if not tool:
        return mdns_resolve(name)
    try:
        out = run([tool, "-4", name + ".local"], capture_output=True, text=True, timeout=3).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    return out[1] if len(out) >= 2 else None


# ---- the service: settings, modes, power (cydscreen --service, a systemd user unit; the CYD app edits the file) ----
def _xdg(var, default):
    return os.path.join(os.environ.get(var) or os.path.expanduser(default), "cydscreen")


SETTINGS_PATH = os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"), "settings.conf")
STATUS_PATH = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "status")
PAGES_DIR = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "pages")
SCAN_REQUEST = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "scan.request")   # touched: the service scans
SCAN_PATH = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "scan.json")         # its result (JBWEB.md)
DEFAULTS = {
    "mode": "mirror",          # mirror | extend | swap | apps | off
    "setup": "grove",          # grove | usb | grove_wifi | wifi: how the CYD is powered and where the picture goes
    # link, grove_power and wifi are read from the file only to migrate it; the service works from setup
    "link": "auto",            # auto (USB if a CYD is plugged in, else Grove) | usb | grove
    "grove_power": "off",      # on: the Grove 5V powers the CYD while the service runs (off: switched off again if we switched it on)
    "baud": "auto",            # auto or a rate
    "codec": "auto",           # auto | zlib | jpeg
    "quality": "80",
    "p4_stream": "auto",
    "p4_fps": "30",
    "app_idle": "on",
    "screen_ui": "easy",    # shared preference for the CP0 and P4 settings pages
    "keys": "on",              # the CYD's touch keys press the CardputerZero's keys
    "board": "auto",           # which firmware to flash: auto (CAPS board, else by panel) | cyd2usb | cyd2usb-ili | cyd | p4
    "key_bar": "on",           # off: no touch-key bar drawn (firmware 0.7; the keys still work where they were)
    "fill": "off",             # on: stretched to the CYD's whole area (fw 0.7.1), zoom: aspect kept, sides cropped (0.7.2), off: 1:1, full: on, an AnySize app at the CYD's size
    "status_line": "on",       # off: no name/time/battery line under the picture (it is then centred)
    "follow_backlight": "on",  # the CYD dims and darkens with the CardputerZero's screen
    "brightness": "60",        # the CYD's backlight, % (the most it gets): it is the CYD's biggest load
    "battery_brightness": "40",  # the cap while the CardputerZero runs on battery (its 5 V budget is small)
    "battery_low": "15",       # on battery below this %, the CYD sleeps (0: never)
    "sleep_after": "60",       # s of dark CardputerZero screen (swap: of nothing happening) before the CYD sleeps; 0 never
    "battery_sleep_after": "30",  # the same while the CardputerZero runs on battery
    "screensaver": "off",      # maze: mode Apps' Home left alone for half of sleep_after shows the maze
    "wake_touch": "on",        # a touch wakes the sleeping CYD, and the CardputerZero with it
    "wifi": "off",             # on: the CYD joins wifi_ssid (sent over the wire) and the link falls back to Wi-Fi
    "wifi_ssid": "",
    "wifi_pass": "",           # this file is mode 0600 for it
    "wifi_radio": "on",        # boards with radio switches (CAPS radio, the P4): its Wi-Fi (USB setup: a fallback link)
    "bt_radio": "on",          # ... and its Bluetooth
    "sd_mode": "board",        # boards with a microSD slot (CAPS sd, the P4): board | cp0 (a USB drive here) | off
    "cast_accept": "off",      # boards with Accept casts (CAPS vnc_listen, the P4): on: a PC or phone may start a cast
    "radio_board": "",         # board:name (CAPS) of the last board linked if it has radio switches and a Wi-Fi link
    "wifi_handed": "",         # sha256 hex of the network (ssid, pass, token) last handed to the CYD; never the password
    "wifi_token": "",          # 32 hex: the CYD only takes a TCP client that sends it (made once, by the service)
    "cyd_ip": "",              # learned from the CYD while linked
    "cyd_name": "",            # its mDNS host name (cyd-xxxxxx), to find it again when the address changes
    "touch": "off",            # on: touches on the picture go to cp0 as x,y (firmware 0.9; status touch_x/_y/_down)
    "layout": "auto",          # mode Apps' own screens: auto (big from 800x480) | big | classic (the CYD's 320x240)
    # mode Apps' Home (Customise Home on the CYD); comma lists, unknown or uninstalled entries dropped when read
    "home_stats": cydhome.HOME_DEFAULTS["home_stats"],      # 3 of cpu temp mem load uptime none
    "home_actions": cydhome.HOME_DEFAULTS["home_actions"],  # 4 of hotspot tailscale app:<id> none
    "app_order": cydhome.HOME_DEFAULTS["app_order"],        # az | recent: the grid's order after the pinned apps
    "app_pins": cydhome.HOME_DEFAULTS["app_pins"],          # app ids, first in the grid in this order
    "app_recent": cydhome.HOME_DEFAULTS["app_recent"],      # the last 8 opened on the CYD, newest first
}
RELINK = ("setup", "baud", "key_bar")   # changing these starts the link over
WIFI_NET = ("wifi_ssid", "wifi_pass")   # grove_wifi over Wi-Fi: changing these goes back to Grove to hand them over
SETUPS = ("grove", "usb", "grove_wifi", "wifi", "p4_uart", "p4_auto")
GROVE_SETUPS = ("grove", "grove_wifi")   # the Grove 5V powers the CYD


def usb_present():
    return any(True for _ in usb_ports())   # usb_ports is a generator: bool() of it is always True


def migrate(values, usb_present):
    """The setup that matches the old link setting, as the keys to save; None when setup is already there."""
    if "setup" in values:
        return None
    link = values.get("link", DEFAULTS["link"])
    return {"setup": "usb" if link == "usb" or (link == "auto" and usb_present) else "grove"}


class Relink(Exception):
    """Ends the session; to="grove": the next one goes over Grove (grove_wifi lends it to an op), None: by setup."""

    def __init__(self, to=None):
        super().__init__(to)
        self.to = to


class Settings:
    """key = value lines (# comments), DEFAULTS for what's missing; reloaded when the file changes."""

    def __init__(self, path=SETTINGS_PATH):
        self.path, self.mtime, self.values = path, None, dict(DEFAULTS)
        self.lock = threading.Lock()   # the control socket saves from its own threads

    def load(self):
        try:
            mtime = os.stat(self.path).st_mtime_ns
        except OSError:
            mtime = 0
        if mtime == self.mtime:
            return False
        self.mtime, values, raw = mtime, dict(DEFAULTS), None
        try:
            with open(self.path) as f:
                raw = {}
                for line in f:
                    if line.lstrip().startswith("#"):   # whole-line comments only: a password may hold a #
                        continue
                    k, eq, v = line.partition("=")
                    if eq and k.strip() in DEFAULTS:
                        values[k.strip()] = raw[k.strip()] = v.strip()
        except OSError:
            pass
        self.values = values
        if raw is not None and "setup" not in raw:
            m = migrate(raw, usb_present())   # the file's own keys, not the defaults
            values["setup"] = m["setup"]
            try:
                self._save(m)
            except OSError as e:
                log.warning("cannot save the setup setting: %s", e)
        if values["setup"] not in SETUPS:
            values["setup"] = DEFAULTS["setup"]
        return True

    def save(self, **kw):
        """Sets keys in the file (others and comments kept), written atomically and mode 0600: it holds the Wi-Fi
        password. Our own write doesn't count as a change for load()."""
        with self.lock:
            self._save(kw)

    def _save(self, kw):
        try:
            with open(self.path) as f:
                lines = f.read().splitlines()
        except OSError:
            lines = ["# cydscreen settings (the CYD+ app writes this; the service rereads it)"]
        left = dict(kw)
        for i, line in enumerate(lines):
            k = line.partition("=")[0].strip()
            if not line.lstrip().startswith("#") and k in left:
                lines[i] = "%s=%s" % (k, left.pop(k))
        lines += ["%s=%s" % kv for kv in left.items()]
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)   # a leftover tmp keeps its old mode otherwise
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, self.path)
        self.values.update(kw)
        self.mtime = os.stat(self.path).st_mtime_ns

    def get(self, key):
        return self.values.get(key, DEFAULTS[key])

    def num(self, key, lo, hi):
        try:
            return max(lo, min(hi, int(self.get(key))))
        except ValueError:
            return max(lo, min(hi, int(DEFAULTS[key])))

    def on(self, key):
        return self.get(key) == "on"


def battery():
    """(percent, on battery, mA: + charging / - discharging) from the fuel gauge, or None."""
    for d in glob.glob("/sys/class/power_supply/*"):
        if _read(d + "/type") == "Battery" and (_read(d + "/capacity") or "").isdigit():
            cur = _read(d + "/current_now") or "0"
            return (int(_read(d + "/capacity")), (_read(d + "/status") or "") == "Discharging",
                    int(cur) // 1000 if cur.lstrip("-").isdigit() else 0)
    return None


ASLEEP_WHY = "the CYD is asleep (it wakes while this page is open)"
FW_CURRENT = " is already on the CYD"   # the end of fw_why's reason when the bundled firmware is on it


def capabilities(setup, kind, linked, asleep, fw_why, video_why, busy):
    """What the CYD can do now: the setup table, then not linked, asleep, busy and the firmware's own reasons."""
    caps = {n: {"ok": True} for n in ("firmware", "scan", "monitor", "sleep", "bench", "video")}
    if setup == "wifi":
        caps["firmware"] = {"ok": False, "why": "needs a cable: plug in Grove or USB"}
        caps["sleep"]["note"] = "backlight off only: nothing could wake it"
    if setup == "p4_uart" or setup == "p4_auto" and kind == "grove":
        for k in ("firmware", "sleep", "monitor"):
            caps[k] = {"ok": False, "why": "unavailable on P4 UART"}
    if video_why:
        caps["video"] = {"ok": False, "why": video_why}
    if fw_why and caps["firmware"]["ok"]:   # already on it: nothing to do is no "can't" (the install says why)
        current = fw_why.endswith(FW_CURRENT)
        caps["firmware"] = {"ok": True, "note": "up to date"} if current else {"ok": False, "why": fw_why}
    for n in ("firmware", "scan", "monitor", "bench", "video"):
        if caps[n]["ok"] and busy != "none":
            caps[n] = {"ok": False, "why": "busy: " + busy}
        elif caps[n]["ok"] and asleep:
            caps[n] = {"ok": False, "why": ASLEEP_WHY}
    if not linked:
        caps = {n: {"ok": False, "why": "no CYD link"} for n in caps}
    return caps


JP1_GET, JP1_INFO = 0x29, 0x9A
JP1_PINS = {7: 52, 8: 33, 9: 51, 10: 31, 11: 50, 12: 30, 13: 49, 14: 29, 19: 32, 21: 28}


def read_jp1(link):
    raw = link.request(JP1_GET, b"", JP1_INFO)
    if len(raw) not in (24, 30):
        raise LinkError("bad JP1 length")
    rows = tuple(struct.iter_unpack("BBB", raw))
    expected = tuple(j for j in JP1_PINS if len(rows) == 10 or j not in (10, 12))
    if tuple(j for j, _, _ in rows) != expected or any(JP1_PINS[j] != p or v > 1 for j, p, v in rows):
        raise LinkError("bad JP1 pin map")
    return rows


NET_DIR = "/sys/class/net"
P4_USB_IP, P4_USB_MAC = "169.254.7.1", "02:50:34:00:00:02"   # the P4 board's usb-link.sh: the board, and this end


def p4_on_usb():
    """The P4 board's Screen app is plugged in as a USB network card. It answers there or on its Wi-Fi: as chosen on it."""
    for name in os.listdir(NET_DIR) if os.path.isdir(NET_DIR) else ():
        try:
            with open(os.path.join(NET_DIR, name, "address")) as f:
                if f.read().strip() == P4_USB_MAC:
                    return True
        except OSError:
            pass
    return False


def net_name(svc):
    """What the service's link over the network is called: the P4 board on its USB cable is one too."""
    return "USB" if getattr(svc, "net_ip", "") == P4_USB_IP else "Wi-Fi"


def connected_text(kind, baud, wifi):
    if kind == "grove":
        try:
            return "Grove, %g Mbaud" % (int(baud) / 1e6)
        except (TypeError, ValueError):
            return "Grove"
    if kind == "usb":
        return "USB"
    if kind == "wifi" and wifi.get("ip") == P4_USB_IP:
        return "USB"
    if kind == "wifi":
        return 'Wi-Fi "%s", %s dBm, %s' % (wifi.get("ssid", ""), wifi.get("rssi", "?"), wifi.get("ip", ""))
    return "not linked"


def powered(setup, grove_5v_on):
    """Who powers the CYD; a Grove 5V left on says so even on a Wi-Fi setup."""
    if setup in P4_SETUPS:
        return {"by": "own", "text": "separate P4 supply"}
    if setup in ("grove", "grove_wifi") or grove_5v_on:
        return {"by": "cp0_grove", "text": "by cp0 through Grove"}
    if setup == "usb":
        return {"by": "cp0_usb", "text": "by cp0 through USB"}
    return {"by": "own", "text": "by its own supply"}


def write_status(fields, path=STATUS_PATH):
    """The service's state for the CYD app, key=value lines, replaced atomically."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            f.write("".join("%s=%s\n" % kv for kv in fields.items()))
        os.replace(tmp, path)
    except OSError:
        pass


def write_scan(nets, error=None, path=None):
    """scan.json, replaced atomically: {"at": unix time, "networks": [...] strongest first, "error": text if none}.
    One network per line, so the C app can read it without a JSON parser."""
    path = path or SCAN_PATH
    nets = sorted(nets, key=lambda n: -n["rssi"])
    body = ",\n".join(json.dumps(n) for n in nets)
    text = '{"at": %d, %s"networks": [%s]}\n' % (time.time(), '"error": %s, ' % json.dumps(error) if error else "",
                                                 "\n" + body + "\n" if body else "")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


# ---- Wi-Fi monitor mode (firmware 0.10): the CYD's radio listens (never transmits), frames come back over the wire ----
MONITOR_REQUEST = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "monitor.request")   # JSON: the service captures
MONITOR_PATH = os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"), "monitor.json")         # live summary (JBWEB.md)
CAPTURES_DIR = os.path.expanduser("~/captures")
LINKTYPE_RADIOTAP = 127
FLOOD_FRAMES, FLOOD_SECS = 10, 10.0   # more deauth/disassoc frames than this within FLOOD_SECS for one BSSID: a flood


def capture_path(when=None):
    return os.path.join(CAPTURES_DIR, time.strftime("cyd-%Y%m%d-%H%M%S.pcap", time.localtime(when)))


def radiotap(channel, rssi):
    """A minimal radiotap header: channel (frequency, 2 GHz) and antenna signal (dBm)."""
    freq = 2484 if channel == 14 else 2407 + 5 * channel
    return struct.pack("<BBHIHHb", 0, 0, 13, 1 << 3 | 1 << 5, freq, 0x0080, rssi)


class Pcap:
    """A pcap file of 802.11 frames with radiotap headers, written as they come. Private: mode 0600, and the
    captures directory 0700 (frames carry MAC addresses and the networks people's phones look for)."""

    def __init__(self, path):
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, 0o700, exist_ok=True)
        if d == os.path.abspath(CAPTURES_DIR):
            os.chmod(d, 0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)
        self.f = os.fdopen(fd, "wb")
        self.f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, LINKTYPE_RADIOTAP))

    def write(self, fr):
        rt, sec = radiotap(fr["channel"], fr["rssi"]), int(fr["t"])
        self.f.write(struct.pack("<IIII", sec, int((fr["t"] - sec) * 1e6), len(rt) + len(fr["data"]),
                                 len(rt) + max(fr["len"], len(fr["data"]))) + rt + fr["data"])

    def close(self):
        self.f.close()


def _mac(b):
    return ":".join("%02x" % x for x in b)


def _ies(body):
    """802.11 information elements -> {id: the first one's value}; one cut short by the capture is left out."""
    out, i = {}, 0
    while i + 2 <= len(body) and i + 2 + body[i + 1] <= len(body):
        out.setdefault(body[i], bytes(body[i + 2:i + 2 + body[i + 1]]))
        i += 2 + body[i + 1]
    return out


def _ssid(v):
    return v.rstrip(b"\0").decode("utf-8", "replace") if v else ""


def summarise(frames):
    """What a capture shows. frames: dicts with t (s), channel, rssi and data (an 802.11 frame from its header on).
    Beacons and probe responses give the APs (SSID from tag 0, channel from tag 3), probe requests the clients and the
    networks they look for, data frames which client talks to which AP; deauth/disassoc frames are counted per BSSID;
    frames per channel. Alerts: a deauth flood (more than FLOOD_FRAMES in FLOOD_SECS for one BSSID), and "evil twin?"
    when one SSID comes from BSSIDs of different vendors (OUI): a hint to check, not proof (mesh systems do it too)."""
    aps, clients, kills, channels = {}, {}, {}, {}

    def client(mac):
        return clients.setdefault(mac, {"mac": mac, "bssid": "", "probes": [], "rssi": None})
    for fr in frames:
        d, ch = fr["data"], fr["channel"]
        channels[ch] = channels.get(ch, 0) + 1
        if len(d) < 24:   # control frames: counted only
            continue
        kind, sub, flags = (d[0] >> 2) & 3, d[0] >> 4, d[1]
        a1, a2, a3 = _mac(d[4:10]), _mac(d[10:16]), _mac(d[16:22])
        if kind == 0 and sub in (5, 8):   # probe response, beacon: fixed fields (12 bytes), then the IEs
            ie = _ies(d[36:])
            ap = aps.setdefault(a3, {"bssid": a3, "ssid": "", "channel": ch, "rssi": fr["rssi"], "clients": []})
            ap["ssid"] = _ssid(ie.get(0)) or ap["ssid"]
            ap["channel"] = ie[3][0] if len(ie.get(3, b"")) == 1 else ap["channel"]
            ap["rssi"] = fr["rssi"]
        elif kind == 0 and sub == 4:   # probe request
            c, s = client(a2), _ssid(_ies(d[24:]).get(0))
            c["rssi"] = fr["rssi"]
            if s and s not in c["probes"]:
                c["probes"].append(s)
        elif kind == 0 and sub in (10, 12):   # disassociation, deauthentication
            kills.setdefault(a3, []).append(fr["t"])
        elif kind == 2 and (flags & 3) in (1, 2):   # to or from an AP (not WDS, not ad hoc)
            bssid, mac = (a1, a2) if flags & 1 else (a2, a1)
            if int(mac[:2], 16) & 1:   # a group address: no client
                continue
            c = client(mac)
            c["bssid"] = bssid
            if flags & 1:
                c["rssi"] = fr["rssi"]
    for c in clients.values():
        if c["bssid"] in aps and c["mac"] not in aps[c["bssid"]]["clients"]:
            aps[c["bssid"]]["clients"].append(c["mac"])
    alerts = []
    for bssid, ts in sorted(kills.items()):
        ts, i = sorted(ts), 0
        for j in range(len(ts)):
            while ts[j] - ts[i] > FLOOD_SECS:
                i += 1
            if j - i + 1 > FLOOD_FRAMES:
                alerts.append("deauth flood: %s (%d frames)" % (bssid, len(ts)))
                break
    by_ssid = {}
    for ap in aps.values():
        if ap["ssid"]:
            by_ssid.setdefault(ap["ssid"], []).append(ap["bssid"])
    for ssid, bssids in sorted(by_ssid.items()):
        vendors = {b[:8] for b in bssids}
        if len(vendors) > 1:
            alerts.append("evil twin? check: %s from %d BSSIDs, %d vendors" % (ssid, len(bssids), len(vendors)))
    return {"aps": sorted(aps.values(), key=lambda a: -a["rssi"]),
            "clients": sorted(clients.values(), key=lambda c: c["mac"]),
            "deauth": {b: len(t) for b, t in sorted(kills.items())}, "channels": dict(sorted(channels.items())),
            "alerts": alerts}


def monitor_counts(s):
    """monitor.json's counts (the C app reads them from its first line) of a summarise() result."""
    return {"ap_count": len(s["aps"]), "client_count": len(s["clients"]), "alert_count": len(s["alerts"]),
            "deauth_count": sum(s["deauth"].values())}


def take_request(path):
    """A request file's JSON object, the file removed; None if there is none ({} if it isn't a JSON object)."""
    try:
        with open(path) as f:
            text = f.read()
        os.remove(path)
    except OSError:
        return None
    try:
        r = json.loads(text)
    except ValueError:
        return {}
    return r if isinstance(r, dict) else {}


def write_monitor(state, path=None):
    """monitor.json, replaced atomically, mode 0600 (MAC addresses, probed networks): real JSON, with the single
    values on the first line and one AP or client per line after, for the C app (JBWEB.md has the format)."""
    path = path or MONITOR_PATH
    first = ("at", "running", "file", "error", "ap_count", "client_count", "alert_count", "deauth_count", "frames",
             "dropped", "channel")   # the C app reads these from the start of the first line, before any SSID text
    head = dict(state, at=int(time.time()))
    head = dict([(k, head[k]) for k in first if k in head] +
                [(k, v) for k, v in head.items() if k not in first + ("aps", "clients", "alerts")])
    text = json.dumps(head)[:-1]
    for k in ("alerts", "aps", "clients"):
        rows = state.get(k, [])
        text += ', "%s": [%s]' % (k, ",".join("\n" + json.dumps(r) for r in rows) + ("\n" if rows else ""))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text + "}\n")
    os.replace(path + ".tmp", path)


def monitor(link, channel=0, seconds=60.0, full=False, pcap=None, tick=None, stop=lambda: False, every=2.0,
            dwell=MON_DWELL_MS):
    """The CYD's monitor mode on this link (firmware 0.10) for `seconds`: channel 0 hops 1..13. Frames go to the pcap
    file (a path) as they come; tick(summary) every `every` s, summary = summarise() + channel, frames, dropped and
    rates (frames/s per channel since the last tick). Returns (frames, last MON_STATS). Nak if the CYD refuses."""
    frames, stats, clock = [], {}, {}
    w = Pcap(pcap) if pcap else None

    def got(fs):
        for fr in unix_times(fs, clock):
            frames.append(fr)
            if w:
                w.write(fr)
    saved = link.on_frames, link.on_mon_stats
    link.on_frames, link.on_mon_stats = got, stats.update
    start = last = time.monotonic()
    prev = {}
    try:
        link.request(MONITOR, monitor_payload(True, channel, dwell, full))
        while not stop() and time.monotonic() - start < seconds:
            if time.monotonic() - link.last_send > 1.0:   # the CYD drops a quiet link after 3 s, the monitor with it
                link.request(PING, b"", PONG, 0.5)
            link.pump(0.1)
            now = time.monotonic()
            if tick and now - last >= every:
                s = summarise(frames)
                s.update(channel=stats.get("channel", channel), frames=len(frames), dropped=stats.get("dropped", 0),
                         rates={ch: round((n - prev.get(ch, 0)) / (now - last), 1) for ch, n in s["channels"].items()})
                prev, last = s["channels"], now
                tick(s)
    finally:
        link.on_frames, link.on_mon_stats = saved
        if w:
            w.close()
        try:
            link.request(MONITOR, monitor_payload(False))
        except LinkError:
            pass
    return frames, stats


def monitor_line(s):
    """The live summary line of --monitor."""
    return "ch %s: %d APs, %d clients, %d deauth, %d frames (%d dropped); %s" % (
        s["channel"] or "-", len(s["aps"]), len(s["clients"]), sum(s["deauth"].values()), s["frames"], s["dropped"],
        " ".join("ch%d %.1f/s" % kv for kv in sorted(s["rates"].items()) if kv[1]) or "no frames")


class Blank:
    """The 'off' mode: one black picture."""

    def __init__(self, w=320, h=192):
        self.w, self.h, self.frame = w, h, bytes(2 * w * h)

    def read(self):
        return self.frame


class Dashboard:
    """The 'extend' mode: the CYD's own pages (clock and battery, network, system, then each PNG an app has put in
    ~/.cache/cydscreen/pages, 320x192), drawn with Pillow once a second; the CYD's left/right keys turn them.
    Laid out for 320x192 and drawn at the screen's own size: every position and font size times k (1 on a CYD, 2.5 on
    the P4 board's 800x480), so text stays sharp."""
    FONTS = cydhome.FONTS

    def __init__(self, w=320, h=192):
        self.w, self.h, self.page, self.cache, self.drawn_at = w, h, 0, None, 0.0
        try:
            from PIL import Image, ImageDraw, ImageFont
            import numpy  # noqa: F401  (cydhome.rgb565 needs it)
            self.Image, self.ImageDraw = Image, ImageDraw
            self.ImageFont, self.fonts_k, self.font = ImageFont, None, {}
            self._fonts()
        except (ImportError, OSError):
            self.Image = None

    @property
    def k(self):
        return max(1.0, min(self.w / 320, self.h / 192))

    def S(self, v):
        return int(round(v * self.k))

    def _fonts(self):
        if self.fonts_k != self.k:   # the screen size changed: fonts at the new scale
            self.fonts_k = self.k
            self.font = {s: self.ImageFont.truetype(self.FONTS[b], self.S(s)) for s, b in ((14, 0), (18, 0), (22, 1), (56, 1))}

    def turn(self, step):
        self.page += step
        self.drawn_at = 0.0

    def _png_pages(self):
        try:
            return sorted(os.path.join(PAGES_DIR, f) for f in os.listdir(PAGES_DIR) if f.endswith(".png"))
        except OSError:
            return []

    def read(self):
        now = time.monotonic()
        if self.cache is not None and now - self.drawn_at < 1.0:
            return self.cache
        self.drawn_at = now
        if not self.Image:
            self.cache = bytes(2 * self.w * self.h)
            return self.cache
        pngs = self._png_pages()
        pages = [self._clock, self._network, self._system] + [lambda d, p=p: self._png(p) for p in pngs]
        self.page %= len(pages)
        self._fonts()
        img = self.Image.new("RGB", (self.w, self.h), (10, 12, 16))
        d = self.ImageDraw.Draw(img)
        out = pages[self.page](d)
        img = out or img
        d = self.ImageDraw.Draw(img)
        S = self.S
        for i in range(len(pages)):   # page dots, bottom right
            x = self.w - S(10) - S(12) * (len(pages) - 1 - i)
            d.ellipse((x - S(3), self.h - S(10), x + S(3), self.h - S(4)), fill=(0, 174, 239) if i == self.page else (70, 76, 88))
        self.cache = cydhome.rgb565(img)
        return self.cache

    def _title(self, d, text):
        d.text((self.S(10), self.S(6)), text, font=self.font[14], fill=(138, 146, 158))

    def _clock(self, d):
        self._title(d, socket.gethostname())
        d.text((self.S(10), self.S(28)), time.strftime("%H:%M"), font=self.font[56], fill=(232, 234, 238))
        d.text((self.S(12), self.S(96)), time.strftime("%A %d %B"), font=self.font[18], fill=(138, 146, 158))
        for p in glob.glob("/sys/class/power_supply/*"):
            if _read(p + "/type") == "Battery" and (_read(p + "/capacity") or "").isdigit():
                cap, st = int(_read(p + "/capacity")), _read(p + "/status") or ""
                col = (46, 204, 113) if cap > 40 else (243, 166, 40) if cap > 15 else (231, 76, 60)
                d.rectangle((self.S(12), self.S(134), self.S(12 + 2 * 100), self.S(152)), outline=(90, 96, 108))
                d.rectangle((self.S(14), self.S(136), self.S(14 + 2 * cap - 4), self.S(150)), fill=col)
                d.text((self.S(224), self.S(133)), "%d%%%s" % (cap, " +" if st == "Charging" else ""), font=self.font[18], fill=col)
                break
        d.text((self.S(12), self.h - self.S(26)), "cydscreen " + VERSION, font=self.font[14], fill=(90, 96, 108))

    def _network(self, d):
        self._title(d, "Network")
        y = self.S(28)
        try:
            import subprocess
            out = subprocess.run(["ip", "-4", "-br", "addr"], capture_output=True, text=True, timeout=2).stdout
            ssid = subprocess.run(["/usr/sbin/iwgetid", "-r"], capture_output=True, text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out, ssid = "", ""
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[0] != "lo":
                d.text((self.S(10), y), parts[0], font=self.font[18], fill=(0, 174, 239))
                d.text((self.S(110), y), parts[2], font=self.font[18], fill=(232, 234, 238))
                y += self.S(26)
        if ssid:
            d.text((self.S(10), y + self.S(6)), "Wi-Fi: " + ssid, font=self.font[14], fill=(138, 146, 158))

    def _system(self, d):
        self._title(d, "System")
        temp = _read("/sys/class/thermal/thermal_zone0/temp")
        load = (_read("/proc/loadavg") or "? ? ?").split()[:3]
        mem = {}
        for line in (open("/proc/meminfo").read() if os.path.exists("/proc/meminfo") else "").splitlines():
            k, _, v = line.partition(":")
            mem[k] = int(v.split()[0]) if v.split() else 0
        up = float((_read("/proc/uptime") or "0").split()[0])
        rows = [("CPU temp", "%.1f C" % (int(temp) / 1000) if temp and temp.isdigit() else "?"),
                ("Load", " ".join(load)),
                ("Memory", "%d MB free of %d" % (mem.get("MemAvailable", 0) // 1024, mem.get("MemTotal", 0) // 1024)),
                ("Up", "%dh %02dm" % (up // 3600, up % 3600 // 60))]
        for i, (k, v) in enumerate(rows):
            d.text((self.S(10), self.S(30 + 30 * i)), k, font=self.font[18], fill=(138, 146, 158))
            d.text((self.S(120), self.S(30 + 30 * i)), v, font=self.font[18], fill=(232, 234, 238))

    def _png(self, path):
        try:
            return self.Image.open(path).convert("RGB").resize((self.w, self.h))
        except OSError:
            return None


class Service:
    """cydscreen as a service: finds the CYD the settings say, keeps the link, applies the settings while it runs,
    and puts the CYD to sleep and wakes it with the CardputerZero's screen."""
    ctl = None          # the control socket (Control), for jbweb
    live = None         # the Mirror while linked
    info, kind = None, None
    mode = None         # the mode applied (apply_mode); None between links
    mon_req, mon_stop, mon_running = None, False, False   # a capture asked on the control socket; stop it; one runs
    mon_file = None
    mon_store = None        # a monitor stored on the CYD (setup wifi): {start, back_at, file, ...} until fetched or lost
    want_grove_for = None   # grove_wifi: the op (firmware update, scan, monitor) the Grove link is borrowed for
    borrow_at = 0.0         # ... asked then by a request file (the CYD+ app): given up GROVE_WAIT_S on
    wifi_ready = False      # grove_wifi: the CYD reported it joined with an address: link over Wi-Fi
    relink_to = None        # Relink.to, for run's next pass
    joining = False         # a switch to a Wi-Fi setup is being checked
    restart_at = None       # this session's WIFI_SET changed the CYD's memory profile then: it restarts (0.13)
    hand_since = None       # grove_wifi: the network handed over (or this Grove session began) then
    join_failed = None      # grove_wifi: the SSID it didn't join within JOIN_S; the picture stays on Grove
    join_failed_why = ""    # and why (join_reason)
    wifi_unreachable = None   # grove_wifi: (when, ip) a Wi-Fi link to the joined CYD failed; Grove for WIFI_RETRY_S
    last_setup = None
    radio_sent = None       # (wifi_on, bt_on) the board has, read (RADIO_GET) or set (RADIO) this session
    c6_state = None         # RADIO_INFO's radio co-processor state at link (3: failed to start)
    sd = None               # the board's microSD card (parse_sd_info) as its last SD_INFO said, this link
    sd_seen = 0             # SD_INFOs received (cmd_sd waits for the next)
    sd_mode_sent = None     # SD_MODE's value sent this link (None: not yet)
    sd_blocked = None       # why the sd_mode setting isn't applied (cp0 still has the drive mounted), or None
    sd_check_at = 0.0       # ... checked then
    fallback_sent = False   # the fallback's WIFI_SET went out this link (or since the settings changed)
    usb_at = 0.0            # the USB setup on its Wi-Fi fallback: USB last looked for then
    BAR_HIDE_S = 4.0        # the tap bar over a video hides this long after the last tap
    taps = ()               # (x, y, down) on the picture during a video, for bar_tick
    bar_hide_at = 0.0       # the tap bar is up until then (0: hidden)
    bar_press = None        # the bar's button a touch went down on (None: elsewhere, or the bar was hidden then)
    touching = False        # a touch is down (the CYD sends its moves as more downs)
    bar_last = (None, 0.0)  # the button that last acted, and when
    bar_label = (None, 0.0)  # the video bar's text for a moment (the scaling's name), until then
    diag_at, diag_up = float("-inf"), None   # cyd_stats: when DIAG was last asked, (uptime_s, then)
    top = None              # mode Apps: cydtop.Top (the slot, our launcher, touch); kept while the link comes and goes
    top_keys = None         # ... and the CYD's six keys into its slot
    cast = None             # CAPS vnc: the board's cast as its last VNC_STATE said (cydcast.parse_state), or None
    cast_asked = False      # VNC_GET sent this link
    cast_holder = None      # who had cp0's keyboard before a cast took it (mode Apps), while it has it
    listen_sent = None      # CAPS vnc_listen: VNC_LISTEN's value sent this link (None: not yet)
    allowed = None          # ... the board's devices allowed always ([{addr, name}]), None: to be read (VNC_ALLOWED)

    def __init__(self, args):
        self.a, self.cfg, self.keys = args, Settings(), None
        self.status = {"state": "starting"}
        self.fb, self.dash, self.blank = None, Dashboard(), Blank()
        self.mode = None
        self.dark_since = None      # the CardputerZero's screen has been dark (swap: idle) since then
        self.key_at = time.monotonic()
        self.saved_lcd = None       # the CardputerZero's backlight before swap took it
        self.bl_sent = None
        self.grove_powered = False  # we switched the Grove 5V on: we switch it off again
        self.stats = (time.monotonic(), 0, 0)
        self.bat, self.bat_at = None, 0.0
        self.kind = None            # the link in use: usb, grove, wifi
        self.wifi_net = None        # (ssid, pass) the settings had when wifi_sync last ran
        self.wifi_at = 0.0
        self.scan_asked = 0         # mtime (ns) of the scan request last asked for
        self.scan_check_at = 0.0
        self.mon_check_at = 0.0
        self.touch_sent = None      # touch mode the CYD has from this session
        self.bulk_why = None        # why the USB bulk link last failed (logged once)
        self.cast_keys = collections.deque()   # (keysym, down) for the cast, from cp0's keyboard; cast_tick sends them
        self.cast_syms = {}         # key code -> the keysym it went down as (it goes up as the same one)
        self.ctl = Control(self)
        try:
            self.fb = Framebuffer(args.fb)
        except OSError as e:
            log.warning("no framebuffer: %s", e)

    # ---- keys and status ----
    def on_key(self, k, down):
        self.key_at = time.monotonic()
        if self.mode == "apps" and self.top_keys and self.top.slot.alive():   # the six keys go to the top screen
            if k in KEYMAP and (self.cfg.on("keys") or k == 7):
                self.top_keys.key(k, down)
            return
        if self.mode == "extend" and k in (4, 5):   # left/right turn the CYD's own pages
            if down:
                self.dash.turn(-1 if k == 4 else 1)
            return
        if self.keys and k in KEYMAP and (self.cfg.on("keys") or k == 7):
            self.keys.key(k, down)

    def on_touch(self, x, y, down):   # the last one goes out with the status; a video's tap bar, or the top screen
        self.status.update(touch_x=x, touch_y=y, touch_down=int(down))
        if getattr(self, "kind", None) == "grove" and self.cfg.get("setup") in P4_SETUPS and self.live:
            self.live.touch_pending = True
        if self.ctl and self.ctl.vsrc is not None or self.mode == "apps":
            self.key_at = time.monotonic()   # a touch is activity for the sleep rule
            self.taps += ((x, y, down),)

    def bar_tick(self, m, now):
        """The tap bar over a video: a tap shows it for BAR_HIDE_S; a button acts when let go on it (a repeat of the
        same one within 0.1 s is a bounce). Here on the loop, not in on_touch: that runs inside the link's waits."""
        ctl = self.ctl
        v = ctl.vsrc
        # A touch arriving during top_tick belongs to the next Apps pass.
        if v is not None or self.mode != "apps":
            taps, self.taps = self.taps, ()
        if v is None:
            self.bar_hide_at, self.bar_press, self.touching = 0.0, None, False   # set_source() took the bar down
            return
        for x, y, down in taps:
            self.bar_hide_at = now + self.BAR_HIDE_S
            b = m.bar and cydbar.hit(m.bar, *m.screen_to_source(x, y))   # a hidden bar's buttons don't act
            if down:   # the first of a touch presses; the CYD's moves (down again, every 30 ms) don't
                if not self.touching:
                    self.touching, self.bar_press = True, b
                continue
            press, self.touching, self.bar_press = self.bar_press, False, None
            if b and b == press:   # released (at its last point) on the button it started on
                if b != self.bar_last[0] or now - self.bar_last[1] >= 0.1:
                    self.bar_last = (b, now)
                    if b == "scale":
                        self.bar_label = (self.scale(), now + cydtop.Top.LABEL_S)
                        continue
                    cmd, r = {"pause": ("pause", {}), "mute": ("mute", {}), "down": ("volume", {"step": -1}),
                              "up": ("volume", {"step": 1}), "stop": ("stop", {})}[b]
                    getattr(ctl, "cmd_video_" + cmd)(r)   # as the socket's commands; no sound output: nothing
        if now < self.bar_hide_at:
            m.show_bar({"paused": v.paused, "muted": v.muted, "volume": v.volume, "position_s": int(v.position_s()),
                        "length_s": v.length_s, "sound": bool(v.sound),
                        "text": self.bar_label[0] if now < self.bar_label[1] else None})
        elif self.bar_hide_at:
            self.bar_hide_at = 0.0
            m.hide_bar()

    def scale(self, to=None):
        """The Picture setting: `to` a choice, else the next (1:1 -> Fill screen -> Zoom, -> Full screen only with an
        AnySize app on the CYD, as its Menu); saved for the hook to apply; its name."""
        c, f = SCHEMA["fill"]["choices"], self.cfg.get("fill")
        if to not in c and not getattr(getattr(self, "top", None), "any_size", False):   # "next" or None
            c = c[:3]
        i = c.index(to) if to in c else (c.index(f) + 1) % len(c) if f in c else 0
        self.remember(fill=c[i])
        self.cfg.mtime = None   # our own save: reread and applied on the next pass
        return SCHEMA["fill"]["names"][i]

    def top_tick(self, m, now):
        """Mode Apps, no video: the touches to the top screen (cydtop.Top), the picture it shows; its error into the
        status."""
        taps, self.taps = self.taps, ()
        self.top.home.fill = self.cfg.get("fill")   # before tick: the virtual screen's mode follows it
        to = self.top.tick(taps, now, m)
        if any(not down for _, _, down in taps):
            m.redraw_after_input = True
        if to:
            self.top.label(self.scale(to), now)
        home = self.top.home
        if (isinstance(home, cydbig.BigSource) and home.has_gpio and home.view == "custom"
                and home.advanced and home.section == "GPIO" and now >= getattr(self, "jp1_next", 0)):
            self.jp1_next = now + .2
            m.flush()
            home.jp1 = read_jp1(m.link)
        self.cyd_stats(m, now)
        self.picture(m)
        if (self.top.error or "") != self.status.get("top_error"):
            self.set_status(top_error=self.top.error or "")

    def cyd_stats(self, m, now):
        """The CYD's own Home stats: link, fps (from the status) and DIAG's uptime, asked at most once a minute (not
        through the control socket, so it is never 'use'); the last values are kept, a refusal leaves uptime unknown."""
        if now - self.diag_at >= 60:
            self.diag_at = now
            d = read_diag(m.link, self.info)
            self.diag_up = d and (d["uptime_s"], now)
        baud = str(self.status.get("baud") or "")   # "bulk" on the P4's bulk link
        c = {"cyd_link": {"grove": "Grove %gM" % (int(baud) / 1e6) if baud.isdigit() else "Grove", "usb": "USB",
                          "wifi": net_name(self)}.get(self.kind)}
        try:
            c["cyd_fps"] = float(self.status.get("fps"))
        except (TypeError, ValueError):
            pass
        if self.diag_up:
            c["cyd_up"] = int(self.diag_up[0] + now - self.diag_up[1])
        self.top.cyd = c

    def video_top_why(self):
        """Mode Apps: why a video can't start (an app open on top, the memory floor), or None."""
        if self.mode != "apps" or not self.top or not self.top.slot.alive():
            return None
        app = self.top.app()
        if app:
            return "The CYD has %s: close it first" % app
        if cydtop.mem_available_kb() < cydtop.MEM_FLOOR_KB:
            c = cydtop.cp0_app()
            return "Not enough memory: close %s first" % (c[1] if c else "an app")
        return None

    def request_scan(self):
        """A Wi-Fi scan as jbweb asks for one (scan_tick picks it up; the result: scan.json and a label on Apps)."""
        try:
            os.makedirs(os.path.dirname(SCAN_REQUEST), exist_ok=True)
            with open(SCAN_REQUEST, "a"):
                pass
            os.utime(SCAN_REQUEST)
        except OSError as e:
            log.warning("cannot ask for a scan: %s", e)

    def on_scan(self, what, nets):   # nets None: the scan failed
        if self.top and self.mode == "apps" and isinstance(self.top.home, cydbig.BigSource):   # the CYD's screen as today
            best = nets and (max(nets, key=lambda n: n["rssi"]).get("ssid") or "(hidden)")
            self.top.src.label = "Wi-Fi scan failed" if nets is None else "Wi-Fi: %d networks%s" % (
                len(nets), ", strongest " + best if best else "")
            self.top.label_until = cydtop._now() + self.top.OPEN_LABEL_S
        if nets is None:
            log.warning("CYD scan failed")
        else:
            log.info("CYD scan: %d networks", len(nets))
            try:
                write_scan(nets)
            except OSError as e:
                log.warning("cannot write %s: %s", SCAN_PATH, e)
        if self.want_grove_for == "scan" and self.ctl and self.ctl.op != "scan":   # a request file's: Grove back
            self.want_grove_for = None
        if self.ctl:
            self.ctl.scanned(nets)

    def wifi_fallback(self):
        """The USB setup with a board that has radio switches (the P4): with its Wi-Fi radio on and a network set, the
        board joins it, and the link falls back to Wi-Fi while USB is gone."""
        return (self.cfg.get("setup") in ("usb", "p4_auto") and bool(self.cfg.get("radio_board")) and self.cfg.on("wifi_radio")
                and bool(self.cfg.get("wifi_ssid")))

    def check_radio_board(self, info, kind):
        """Which board linked: one with radio switches and a Wi-Fi link is remembered in the settings (radio_board,
        across restarts: the fallback then goes to its cyd_ip); a different board forgets it. On the USB setup's Wi-Fi
        fallback only that board may answer (LinkError)."""
        caps = info.get("caps") or {}
        ident = "%s:%s" % (caps.get("board"), caps.get("name")) if supports(info, "radio") and supports(
            info, "wifi_link") else ""
        if kind == "wifi" and self.cfg.get("setup") in ("usb", "p4_auto") and (not ident or ident != self.cfg.get("radio_board")):
            self.remember(radio_board="")
            raise LinkError("a different board answered on the Wi-Fi fallback")
        if ident != self.cfg.get("radio_board"):
            self.remember(radio_board=ident)

    def radio_tick(self, m):
        """A board with CAPS radio gets the Wi-Fi and Bluetooth radio settings (RADIO) when its own switches (RADIO_GET,
        read once a link) differ from them: on link and when they change. Each RADIO costs the board a radio restart."""
        if not supports(self.info, "radio"):
            return
        if self.radio_sent is None:
            try:
                p = m.link.request(RADIO_GET, b"", RADIO_INFO)
                self.radio_sent, self.c6_state = (bool(p[0]), bool(p[1])), p[2]
                if self.c6_state == C6_FAILED:
                    log.warning("the board's radio co-processor failed to start")
            except (Nak, IndexError) as e:
                log.warning("radio switches not read: %s", e)
                self.radio_sent = ()   # unknown: sent below
        want = (self.cfg.on("wifi_radio"), self.cfg.on("bt_radio"))
        if want == self.radio_sent:
            return
        # wifi_sync again: the fallback's join follows the Wi-Fi switch
        self.radio_sent, self.wifi_net, self.fallback_sent = want, None, False
        try:
            m.link.request(RADIO, bytes(want))
            log.info("radios: Wi-Fi %s, Bluetooth %s", *("on" if w else "off" for w in want))
        except Nak as e:
            log.warning("radio switches not taken: %s", e)

    def ble_start(self, m, seconds):
        """BLE_SCAN on this link (CAPS ble_scan); the devices come later through on_ble. None, or why not."""
        if not supports(self.info, "ble_scan"):
            return "this board has no Bluetooth scan"
        try:
            m.link.request(BLE_SCAN, struct.pack("<H", seconds))
        except Nak:
            return "Bluetooth is off or a scan is already running"
        log.info("Bluetooth scan for %d s", seconds)
        return None

    def request_ble(self):
        """The big screen's Tools "Bluetooth scan" (on the screen loop): asked as a job, the devices go to Top."""
        def go(m):
            why = self.ble_start(m, cydbig.BLE_TOOL_S)
            if why and self.top:
                self.top.ble_done(why)
            return {"ok": not why}
        r = self.ctl.run(go, 0)
        if not r["ok"] and self.top:
            self.top.ble_done(r["err"])

    def on_ble(self, devs):
        log.info("Bluetooth scan: %d devices", len(devs))
        devs = sorted(devs, key=lambda d: -d["rssi"])
        if self.top:
            self.top.ble_done(devs)
        self.ctl.ble_scanned(devs)

    # ---- Cast (CAPS vnc): the board shows a PC or phone over VNC on its own Wi-Fi ----
    def cast_busy(self):
        return bool(self.cast and self.cast["busy"])

    def on_vnc(self, state):
        """Every VNC_STATE (on the loop, inside the link's waits). While a cast is busy the mirror holds, and in mode
        Apps cp0's keyboard goes to it; when it ends the whole picture is sent again and the keyboard goes back. A
        source is saved when its cast reaches "on"."""
        was = self.cast or {}
        self.cast = state
        if (was.get("state"), was.get("why")) != (state["state"], state["why"]):
            log.info("cast %s%s", state["state"], " (%s)" % state["why"] if state["why"] else "")
        m = self.live
        if m is not None:
            if m.held and not state["busy"]:
                m.reset = True   # clear, the view, and the whole picture again
            m.held = state["busy"]
        top = self.top
        if state["busy"] and self.cast_holder is None and top and self.mode == "apps":
            self.cast_holder = top.keys.holder
            with top.keys.lock:   # keys the slot holds go up there now: their releases would come to the cast
                for c in sorted(top.keys.sent):
                    top.route_key(c, 0)
                top.keys.sent.clear()
                top.cast_key = self.cast_key
            top.keys.give("cyd")
        elif not state["busy"] and self.cast_holder is not None:
            holder, self.cast_holder = self.cast_holder, None
            if top:
                top.cast_key = None   # first: give()'s releases of the cast's keys go to the slot, not the cast
                top.keys.give(holder)
            self.cast_syms.clear()
        if state["state"] == "asking" and (was.get("state"), was.get("needs_password")) != ("asking", state["needs_password"]):
            log.info("cast from %s asks to be allowed%s (answer on the board, the Cast page or jbweb)", state["host"],
                     ", with its VNC password" if state["needs_password"] else "")
        if state["state"] == "on" and was.get("state") != "on" and state["incoming"]:
            self.allowed = None   # "always" may have added it: read again
        elif state["state"] == "on" and was.get("state") != "on":   # an incoming one can't be dialled: not a source
            try:
                cydcast.remember(cydcast.CAST_PATH, state["host"], state["port"], state["name"])
            except OSError as e:
                log.warning("cast source not saved: %s", e)
        tell = getattr(top, "cast_state", None)
        if tell:
            tell(state)

    def on_vnc_scan(self, sources):
        log.info("cast scan: %d sources", len(sources))
        self.ctl.vnc_scanned(sources)
        tell = getattr(self.top, "cast_scanned", None)   # the big screen's Cast page
        if tell:
            tell(sources)

    def cast_key(self, code, value):
        """cp0's keyboard while a cast has it (KeyRouter's thread, its lock held): keysyms for cast_tick. A key goes
        up as the keysym it went down as (Shift let go first)."""
        # cast_syms: written here and cleared on the loop (on_vnc); single dict ops, atomic under the GIL
        if value == 0:   # up as it went down; a key that went down before the cast: the server never saw it
            sym = self.cast_syms.pop(code, None)
            if sym is not None:
                self.cast_keys.append((sym, False))
            return
        evs = cydcast.key_events(code, value, bool(self.top and self.top.keys.down & {42, 54}))
        if value == 1 and len(evs) == 1:
            self.cast_syms[code] = evs[0][0]
        self.cast_keys.extend(evs)

    def cast_tick(self, m):
        """CAPS vnc: VNC_GET once a link (a cast may be on already: the mirror holds at once), then the keys queued
        (VNC_KEY; refused while no cast is on: dropped)."""
        if not supports(self.info, "vnc"):
            return
        if not self.cast_asked:
            self.cast_asked = True
            try:
                m.link.request(VNC_GET, b"", VNC_STATE)
            except Nak as e:
                log.warning("cast state not read: %s", e)
            tell = getattr(self.top, "cast_allowed", None)
            if tell and not supports(self.info, "vnc_listen"):   # the Cast page: no switch for this board
                tell(None)
        if supports(self.info, "vnc_listen"):   # Accept casts: the setting at link and when it changes
            want = self.cfg.on("cast_accept")
            if want != self.listen_sent:
                try:
                    m.link.request(VNC_LISTEN, bytes([want]))
                    log.info("accept casts: %s", "on" if want else "off")
                except Nak as e:
                    log.warning("accept casts not set: %s", e)
                self.listen_sent = want   # also after a NAK: not again this link
            if self.allowed is None:
                self.allowed = []   # a refusal: not asked again every pass
                self.cast_op(m, "allowed")
        while self.cast_keys:
            sym, down = self.cast_keys.popleft()
            try:
                m.link.request(VNC_KEY, struct.pack("<IB", sym, down))
            except Nak:
                pass

    def cast_op(self, m, op, host="", port=5900, password="", save=False, seconds=3, answer="deny", device=None):
        """On the loop: op scan, start, stop or resume on the board; with Accept casts approve (answer: deny, once,
        always; password and save for a cast asking for its password), allowed (read the list) and forget (device:
        {addr, name} as listed, found in the board's list as it is now; None: all), the list kept in self.allowed. None,
        or why not."""
        if self.info is None:
            return NO_BOARD
        if not supports(self.info, "vnc"):
            return NO_CAST
        if op in ("approve", "allowed", "forget") and not supports(self.info, "vnc_listen"):
            return "this board's firmware can't accept casts: update it"
        try:
            if op == "approve":
                m.link.request(VNC_APPROVE, cydcast.approve_payload(answer, password, save))
                self.allowed = None
            elif op in ("allowed", "forget"):
                p = bytes([0]) if op == "allowed" or device is not None else bytes([2])
                self.allowed = cydcast.parse_allowed(m.link.request(VNC_ALLOWED, p, VNC_ALLOWED_R))
                if op == "forget" and device is not None:   # by who it is, not a place a list shown earlier had
                    want = {"addr": device.get("addr"), "name": device.get("name")}
                    if want not in self.allowed:
                        return "no such device"
                    p = bytes([1, self.allowed.index(want)])
                    self.allowed = cydcast.parse_allowed(m.link.request(VNC_ALLOWED, p, VNC_ALLOWED_R))
                tell = getattr(self.top, "cast_allowed", None)
                if tell:
                    tell(self.allowed)
            elif op == "scan":
                m.link.request(VNC_SCAN, struct.pack("<H", 1000 * seconds))
            elif op == "stop":
                m.link.request(VNC_STOP)
            else:
                m.link.request(VNC_START, cydcast.start_payload(host, port, password, save) if op == "start" else
                               cydcast.start_payload("", 0, "", False))
        except ValueError:
            return "the board's list of allowed devices didn't read"
        except Nak as e:
            if not str(e).endswith(NAK_REASONS[2]):
                return str(e)
            if op == "approve":
                return "no cast is asking"
            if op == "forget":
                return "no such device"
            if op == "scan":
                return "the board isn't on a Wi-Fi network, or a scan is running"
            if op == "resume" and not self.cast_busy():
                return "no last source to resume"
            return "a cast is on: stop it first"
        return None

    def cast_request(self, op, **kw):
        """A cast op from the big screen (as request_ble: on the loop, not waited for); the state comes through
        on_vnc, a scan's sources through on_vnc_scan, a scan's network and a refusal to Top. None, or why not at
        once."""
        if self.live is None:
            return "no CYD link"
        if not supports(self.info, "vnc"):
            return NO_CAST
        top = self.top

        def go(m):
            if op == "scan" and top:   # the board's network for the page's head; no scan while it isn't joined
                w = parse_wifi_info(m.link.request(WIFI_GET, b"", WIFI_INFO))
                top.cast_network({"state": w["state"], "ssid": w["ssid"], "ip": w["ip"],
                                  "radio": self.cfg.on("wifi_radio")})
                if w["state"] != "connected":
                    top.cast_scanned([])
                    return {"ok": True}
            why = self.cast_op(m, op, **kw)
            if why:
                log.info("cast %s: %s", op, why)
                if top:
                    top.cast_refused(why)
            return {"ok": not why}
        r = self.ctl.run(go, 0)
        return None if r["ok"] else r["err"]

    def sd_tick(self, m, now=None):
        """A board with CAPS sd: SD_GET once a link (the card comes through on_sd), and SD_MODE as the setting says, on
        link and when it changes. Never cp0 over Wi-Fi (the drive is on USB). Leaving cp0 while cp0 still has the drive
        mounted is refused (the mode stays; it applies once the drive is unmounted): it is never unmounted for the user."""
        if not supports(self.info, "sd"):
            return
        now = time.monotonic() if now is None else now
        if self.sd_mode_sent is None and self.sd is None:
            m.link.send(SD_GET)
        v = self.cfg.get("sd_mode")
        want = SD_MODES.index(v) if v in SD_MODES else 0
        if want == self.sd_mode_sent or want == 1 and self.kind == "wifi":
            self.sd_blocked = None
            return
        if want != 1:
            if now - self.sd_check_at < 1.0 and self.sd_blocked:
                return
            self.sd_check_at = now
            at = sd_drive_mounted()
            if at:
                why = "the microSD card is still mounted on cp0 (%s): unmount it first" % at
                if why != self.sd_blocked:
                    log.warning("microSD card mode %s not applied: %s", v, why)
                    self.sd_blocked = why
                    self.set_status(sd_note=why)
                    if self.top and isinstance(self.top.home, cydbig.BigSource):
                        self.top.home.sd = "microSD: unmount it on cp0 first"
                return
        if self.sd_blocked:
            self.sd_blocked = None
            self.set_status(sd_note="")
        try:
            m.link.request(SD_MODE, bytes([want]))
            log.info("microSD card mode: %s", SD_MODES[want])
        except Nak as e:
            log.warning("microSD card mode not taken: %s", e)
        self.sd_mode_sent = want   # also after a NAK: not again this link

    def on_sd(self, sd):
        if sd != self.sd:
            log.info("board: %s", sd_text(sd))
        self.sd, self.sd_seen = sd, self.sd_seen + 1
        if self.top and isinstance(self.top.home, cydbig.BigSource):
            self.top.home.sd = sd_text(sd)

    def borrow_file(self, op, now):
        """grove_wifi, on Wi-Fi: a request file's op runs over Grove (as Control.borrow): True while it waits for the
        Grove session (the hook relinks for it), False once GROVE_WAIT_S has passed (Grove given back)."""
        if self.want_grove_for != op:
            self.want_grove_for, self.borrow_at = op, now
        if now - self.borrow_at <= GROVE_WAIT_S:
            return True
        self.want_grove_for = None
        return False

    def scan_tick(self, m, now):
        """A scan request (scan.request touched since the last result and the last ask): ask the CYD for a scan on
        this link; the result arrives later through on_scan. grove_wifi: over Grove (borrowed until the result)."""
        if self.want_grove_for == "scan" and self.kind == "grove" and self.ctl.op != "scan" and (
                now - self.borrow_at > GROVE_WAIT_S + 10):   # no result: Grove goes back
            self.want_grove_for = None
        if now - self.scan_check_at < 0.5:
            return
        self.scan_check_at = now
        try:
            req = os.stat(SCAN_REQUEST).st_mtime_ns
        except OSError:
            return
        try:
            done = os.stat(SCAN_PATH).st_mtime_ns
        except OSError:
            done = 0
        if req <= max(done, self.scan_asked):
            return
        if self.cfg.get("setup") == "grove_wifi" and self.kind == "wifi" and self.ctl.op != "scan":
            if self.borrow_file("scan", now):
                return   # the Grove session asks it
            self.scan_asked = req
            try:
                write_scan([], "the CYD did not link over Grove for the scan")
            except OSError:
                pass
            return
        self.scan_asked = req
        if self.want_grove_for == "scan":
            self.borrow_at = now   # on Grove now: until the result (on_scan), or 10 s on
        try:
            if not supports(self.info, "scan"):
                raise Nak("the CYD's firmware %s is older than 0.9" % self.info["fw"])
            m.link.request(SCAN, struct.pack("<BH", SCAN_WIFI, SCAN_MS_PER_CHANNEL))
            log.info("CYD scan asked for")
        except Nak as e:
            log.warning("no scan: %s", e)
            if self.want_grove_for == "scan" and self.ctl.op != "scan":
                self.want_grove_for = None
            try:
                write_scan([], str(e))
            except OSError:
                pass

    def monitor_tick(self, m, now):
        """A monitor request (monitor.request, JSON {"channel": N} or {"hop": true}, "seconds", "full"; taken and
        removed): a capture on this link, the mirror paused meanwhile, into ~/captures, with monitor.json rewritten
        every 2 s. Any request while it runs ({"stop": true}) ends it."""
        if now - self.mon_check_at < 0.5:
            return
        self.mon_check_at = now
        if self.mon_store:   # stored on the CYD: this is the first link since it left
            return self.stored_fetch(m)
        req = take_request(MONITOR_REQUEST)
        stop = req is not None and bool(req.get("stop"))
        if stop:
            req = None
        if req is None:   # one asked on the control socket (or a request file's waiting for Grove)
            req, self.mon_req = self.mon_req, None
        if req is None:
            return
        borrow = self.cfg.get("setup") == "grove_wifi" and self.kind == "wifi"   # a request file's: over Grove
        if borrow and not stop and self.borrow_file("monitor", now):
            self.mon_req, self.mon_running = req, True   # busy at once; the Grove session runs it
            return
        store = self.kind == "wifi" and self.cfg.get("setup") == "wifi"   # Wi-Fi is its only link: kept on the CYD
        err = ("stopped before it started" if borrow and stop
               else "the CYD did not link over Grove for the monitor" if borrow
               else "the CYD's firmware %s is older than 0.10" % self.info["fw"] if not supports(self.info, "monitor")
               else "the CYD's firmware %s is older than 0.12: monitor over Wi-Fi needs it" % self.info["fw"]
               if store and not supports(self.info, "store")
               else "the CYD is linked over Wi-Fi: monitor mode needs a cable" if self.kind == "wifi" and not store
               else None)
        if err:
            self.mon_running = False
            if self.want_grove_for == "monitor":
                self.want_grove_for = None
            log.warning("no monitor: %s", err)
            try:
                write_monitor({"running": False, "error": err})
            except OSError:
                pass
            return
        try:
            channel = 0 if req.get("hop") else max(0, min(13, int(req.get("channel") or 0)))
            seconds = max(1.0, min(3600.0, float(req.get("seconds") or 60)))
        except (TypeError, ValueError):
            channel, seconds = 0, 60.0
        path, full = capture_path(), bool(req.get("full"))
        if store:
            return self.stored_start(m, channel, int(seconds), full, path)
        state = {"running": True, "file": path, "full": full, "seconds": seconds}
        log.info("monitor: %s, %d s -> %s", "channel %d" % channel if channel else "hopping", seconds, path)

        def tick(s):
            state.update(s, **monitor_counts(s))
            write_monitor(state)
            self.set_status()   # still alive, for the app
        self.mon_running, self.mon_stop, self.mon_file = True, False, path
        try:
            write_monitor(state)
            frames, stats = monitor(m.link, channel, seconds, full, path, tick,
                                    stop=lambda: self.mon_stop or take_request(MONITOR_REQUEST) is not None)
            tick(dict(summarise(frames), channel=stats.get("channel", channel), frames=len(frames),
                      dropped=stats.get("dropped", 0), rates={}))
            log.info("monitor: %d frames, %d dropped, %s", len(frames), stats.get("dropped", 0), path)
        except Nak as e:
            state["error"] = str(e)
        except OSError as e:
            state["error"] = "cannot write the capture: %s" % e
        finally:
            state["running"] = self.mon_running = False
            if self.want_grove_for == "monitor":   # grove_wifi: Grove back, then Wi-Fi
                self.want_grove_for = None
            try:
                write_monitor(state)
            except OSError:
                pass
            m.reset = True   # the CYD showed the monitor's status line: draw it all again

    # ---- Own power + Wi-Fi: the radio is the only link, so the CYD keeps the capture in its RAM (firmware 0.12) ----
    def stored_start(self, m, channel, seconds, full, path):
        """MONITOR with STORE: the CYD leaves the network for `seconds`; this session ends (Relink: no link errors)
        and the run loop links again when it is back. Busy stays "monitor" until stored_fetch or stored_check."""
        self.mon_running, self.mon_stop = True, False   # also when monitor.request asked for it, not the socket
        try:
            m.link.request(MONITOR, monitor_payload(True, channel, MON_DWELL_MS, full, seconds), timeout=2.0)
        except Nak as e:
            return self.stored_end({"running": False, "error": str(e)})
        except LinkError as e:   # not busy for ever: the session ends as for any link error
            self.stored_end({"running": False, "error": str(e)})
            raise
        start = time.time()
        self.mon_store = {"start": start, "back_at": int(start + seconds + 1), "file": path, "full": full,
                          "seconds": seconds, "channel": channel}
        self.mon_file = path
        log.info("monitor stored on the CYD: %s, %d s; it is back at %s", "channel %d" % channel if channel else
                 "hopping", seconds, time.strftime("%H:%M:%S", time.localtime(self.mon_store["back_at"])))
        try:
            write_monitor({"running": True, "state": "stored", "back_at": self.mon_store["back_at"], "file": path,
                           "full": full, "seconds": seconds})
        except OSError:
            pass
        raise Relink()

    def stored_fetch(self, m):
        """Linked again: MON_INFO, and once its monitor is done (state 2) the whole ring into the capture file, then
        monitor.json as a finished run. A link error leaves it stored: the CYD keeps the ring, the next link fetches."""
        st = self.mon_store
        try:
            n, dropped, ring, state, first_us = struct.unpack("<IIIBI", m.link.request(MON_INFO, b"", MON_INFO_R))
        except Nak:
            n = dropped = ring = state = first_us = 0
        if state == 1:   # still listening: back by a wire meanwhile (a setup change); its time isn't up
            return
        if state == 0:
            return self.stored_lost("the CYD restarted: the capture is gone")
        st.setdefault("seen", time.time())   # back with it done: a fetch cut short isn't "didn't come back"
        out = {"running": False, "file": st["file"], "full": st["full"], "seconds": st["seconds"]}
        try:
            frames = fetch_stored(m.link, st["start"], first_us, st["file"])
            s = summarise(frames)
            out.update(s, channel=st["channel"], frames=len(frames), dropped=dropped, ring_bytes=ring, rates={},
                       **monitor_counts(s))
            log.info("monitor: %d frames fetched from the CYD, %d dropped, %s", len(frames), dropped, st["file"])
        except Nak as e:
            out["error"] = str(e)
        except OSError as e:
            out["error"] = "cannot write the capture: %s" % e
        self.stored_end(out)
        m.reset = True

    def stored_check(self, now):
        """The run loop, between links (now: Unix time): a stored monitor whose CYD isn't back MON_BACK_S after its
        time is up is given up; once it was back (a fetch cut short), only MON_REFETCH_S after that."""
        st = self.mon_store
        if st and "seen" not in st and now > st["back_at"] + MON_BACK_S:
            log.warning("monitor: the CYD didn't come back by %s", time.strftime("%H:%M:%S", time.localtime(now)))
            self.stored_lost("the CYD didn't come back")
        elif st and now > st.get("seen", now) + MON_REFETCH_S:
            self.stored_lost("the CYD didn't come back to finish sending the capture")

    def stored_lost(self, msg):
        """Given up: a partly fetched capture file goes too (it would look complete)."""
        try:
            os.remove(self.mon_store["file"])
        except OSError:
            pass
        self.stored_end({"running": False, "state": "lost", "msg": msg})

    def stored_end(self, state):
        self.mon_store, self.mon_running = None, False
        try:
            write_monitor(state)
        except OSError:
            pass

    def touch_tick(self, m):   # a video: taps show its bar; mode Apps: touches go to the top screen
        want = self.cfg.on("touch") or bool(self.ctl and self.ctl.vsrc is not None) or self.mode == "apps"
        if want != self.touch_sent and supports(self.info, "touch_mode"):
            self.touch_sent = want
            m.link.request(TOUCH_MODE, bytes([want]))

    def set_status(self, **kw):
        self.status.update(kw)
        self.status["mode"] = self.cfg.get("mode")
        self.status["updated"] = int(time.time())
        write_status(self.status_fields())

    def summary(self):
        """setup, connected, powered, caps: what the UIs show, computed once here."""
        st, cfg = self.status, self.cfg
        # asleep: the link is closed (live is None) but the CYD is still there
        asleep = st.get("state") == "asleep" and self.live is None
        linked = self.live is not None and self.info is not None
        setup = cfg.get("setup")
        try:
            fps = float(st.get("fps") or 0) if linked else 0.0
        except ValueError:
            fps = 0.0
        kind = self.kind if linked else None
        # the network the CYD says it is on (WIFI_GET), not the settings: a new one there may not be handed over yet
        wifi = {"ssid": st.get("wifi_ssid", ""), "rssi": st.get("wifi_rssi"),
                "ip": P4_USB_IP if net_name(self) == "USB" else st.get("cyd_ip") or cfg.get("cyd_ip")}
        text = connected_text(kind, st.get("baud"), wifi)
        if self.mon_store and not linked:   # expected: not "not linked"
            text = "monitoring off the network: back at %s" % time.strftime(
                "%H:%M:%S", time.localtime(self.mon_store["back_at"]))
        elif asleep:
            text = "asleep (on %s)" % {"usb": "USB", "wifi": net_name(self)}.get(self.kind, "Grove")
        elif setup == "grove_wifi" and self.want_grove_for:
            text = "on Grove for the %s" % self.want_grove_for
        elif setup == "grove_wifi" and kind == "grove" and self.join_failed:
            text = "on Grove: didn't join %s: %s" % (self.join_failed, self.join_failed_why or join_reason(None))
        elif setup == "grove_wifi" and kind == "grove" and self.wifi_unreachable:
            text = "on Grove: the CYD's Wi-Fi didn't answer at %s" % self.wifi_unreachable[1]
        elif self.joining or setup == "grove_wifi" and (kind == "grove" or kind is None and self.wifi_ready):
            text = "moving to Wi-Fi\u2026"
        try:
            on = led_on(led("grove_5v_out"))
        except OSError:
            on = self.grove_powered
        ctl = self.ctl
        fw = None if asleep else ctl.fw_why(False)[0]
        return {"setup": setup, "connected": {"kind": kind or "none", "text": text, "fps": fps},
                "powered": powered(setup, on),
                "caps": capabilities(setup, kind, linked or asleep, asleep, fw, video_why("pattern"), ctl.busy())}

    def status_fields(self):
        """The status file: the loop's own fields plus the summary as flat lines for the C app."""
        f = dict(self.status)
        info = getattr(self, "info", None) or {}
        if f.get("state") in ("linked", "asleep") and info.get("w") and info.get("h"):
            f.update(screen_w=info["w"], screen_h=info["h"], screen_board=(info.get("caps") or {}).get("board", ""),
                     screen_radio=int(supports(info, "radio")), screen_video=int(supports(info, "jpeg_hw") and supports(info, "view_fit")))
        stream = getattr(self.live, "stream", None)
        if stream:
            f.update(p4_stream=stream.mode, p4_fps=stream.fps, p4_size="%dx%d" % stream.size if stream.size else "native",
                     p4_hw_frames=stream.frames, p4_hw_failed=int(stream.failed))
        if getattr(self, "ctl", None):
            s = self.summary()
            c = s["caps"]
            f.update(radio=int(bool(self.cfg.get("radio_board"))),
                     sd=int(self.live is not None and bool(self.info) and supports(self.info, "sd")), setup=s["setup"], connected=s["connected"]["text"], powered=s["powered"]["text"],
                     busy=self.ctl.busy(),
                     can=",".join(n + (" (%s)" % c[n]["note"] if c[n].get("note") else "") for n in c if c[n]["ok"]),
                     cant=" | ".join("%s: %s" % (n, c[n]["why"]) for n in c if not c[n]["ok"]))
        return f

    def remember(self, **kw):
        """Settings the service learns (Wi-Fi token, the CYD's address): kept in memory even if the file can't be written."""
        try:
            self.cfg.save(**kw)
        except OSError as e:
            self.cfg.values.update(kw)
            log.warning("cannot save the settings: %s", e)

    # ---- while linked: called on every pass of the mirror loop ----
    def hook(self, m):
        now = time.monotonic()
        if self.top:
            self.top.linked(now)   # the CYD is there (not lost)
        from_screen = self.top and getattr(self.top, "display_changed", False) is True
        if self.cfg.load() or from_screen:
            if self.top:
                self.top.display_changed = False
            log.info("settings changed")
            if any(self.cfg.get(k) != self.linked_with.get(k) for k in RELINK):
                raise Relink()
            if self.kind == "wifi" and self.cfg.get("setup") == "grove_wifi" and any(
                    self.cfg.get(k) != self.linked_with.get(k) for k in WIFI_NET):
                self.wifi_ready = False   # a new network: Grove hands it over, then Wi-Fi again
                raise Relink()
            c = self.cfg.get("codec")
            if supports(self.info, "zlib") and c in ("auto", "zlib", "jpeg"):
                if c != "zlib" and not m.jpeg:
                    m.jpeg = jpeg_encoder()
                m.codec = c if c == "zlib" or m.jpeg else "zlib"
            m.quality = picture_quality(self.cfg, m.info)
            if self.top:
                self.top.set_screen(m.info["w"], m.info["h"], self.cfg.get("layout"))
                if not from_screen and self.top.home.view == "custom":
                    self.top.refresh_home()
            self.picture(m)
        if getattr(m, "stream", None):
            m.configure_stream(m.stream.transport, self.cfg.get("p4_stream"))
            if self.ctl.vsrc is None:
                m.stream.fps = p4stream.rate(self.cfg.get("p4_fps"))
        mode = self.cfg.get("mode")
        if mode != "apps" and self.top and self.top.wanted:   # the slot runs on while unlinked or asleep (mode None)
            app = self.top.app()
            if app:   # cp0's app wrote the file: the top app isn't closed without asking (the socket's set refuses)
                why = "Close %s on the CYD first" % app
                log.info("mode %s: %s", mode, why)
                self.remember(mode="apps")
                self.top.label(why, now)
                self.set_status(top_msg=why)
                mode = "apps"
        if mode != self.mode:
            self.apply_mode(m, mode)
            if getattr(self.ctl, "reconnect", None):
                self.ctl.check_reconnect(m)
        playing = self.ctl.video_playing()
        if mode == "swap":   # the CYD is the screen: keep the CardputerZero's LCD dark, unless a video plays on it
            self.lcd(None if self.ctl.vsrc is not None else 0)   # lit while a video is on the CYD, paused too
        # the CYD's backlight: capped lower on battery, and the CYD sleeps when the battery is low
        bat = self.bat if now - self.bat_at < 5 else None
        if bat is None:
            self.bat, self.bat_at = battery(), now
            bat = self.bat
        on_battery = bool(bat and bat[1])
        cap = self.cfg.num("battery_brightness" if on_battery else "brightness", 5, 100)
        low = self.cfg.num("battery_low", 0, 90)
        # not over Wi-Fi: nothing could wake it but a touch (no reset line, no Grove start bit); its backlight goes dark.
        # grove_wifi: a Grove session's start bit wakes it
        setup = self.cfg.get("setup")
        can_sleep = supports(self.info, "sleep") and (self.kind != "wifi" or setup == "grove_wifi")
        if on_battery and low and bat[0] < low and can_sleep:
            log.info("battery %d%%: putting the CYD to sleep", bat[0])
            raise CydSleep()   # everything paused, Accept casts too
        lcd = backlight_level()
        casting = self.cast_busy()
        if casting:   # the board's own picture: lit whatever cp0's LCD or the mode (off too) says
            want = 255 * cap // 100
        elif mode == "off":
            want = 0
        elif mode in ("swap", "apps") or playing or not self.cfg.on("follow_backlight") or lcd is None:   # a video: never a dark CYD
            want = 255 * cap // 100
        else:
            want = lcd * cap // 100
        if want != self.bl_sent:
            m.link.request(BACKLIGHT, bytes([want]))
            self.bl_sent = want
        # sleep: a dark CardputerZero screen (swap, apps: nothing changing, no key or touch) for sleep_after s
        after = self.cfg.num("battery_sleep_after" if on_battery else "sleep_after", 0, 86400)
        typed = self.top.keys.at if self.top else 0.0   # cp0's keyboard typing into the CYD
        if casting:   # a cast is activity: no idle sleep, no screensaver (a low battery still sleeps: above)
            self.key_at = now
        # mode Apps without an app shown (Home, the grid, the maze): only a touch or a key counts, the HUD keeps changing
        ours = mode == "apps" and bool(self.top) and self.top.home.view != "app"
        # an app at 1:1: the status line keeps changing the picture, so only the app's own bytes count
        app_shown = mode == "apps" and self.top and self.top.home.view == "app" and m.src is not self.top.src
        shown = self.top.home.app_changed_at if app_shown else m.last_change
        quiet = now - max(self.key_at, typed, 0.0 if ours else shown)
        idle = quiet > after if mode in ("swap", "apps") else (lcd == 0 or mode == "off")
        if ours and after and self.cfg.get("screensaver") == "maze" and quiet >= after / 2:
            self.top.screensaver()
        idle = idle and not playing and not casting   # a playing video is something to watch; the clock restarts when it ends or pauses
        self.dark_since = (self.dark_since or now) if idle else None
        if after and self.dark_since and now - self.dark_since >= after and can_sleep and not self.ctl.in_use(now):
            asked = self.ctl.used_at
            log.info("dark %d s, %s: the CYD sleeps", now - self.dark_since,
                     "no control command yet" if asked < 0 else "no control command for %.0f s" % (now - asked))
            raise CydSleep(keep_wifi=True)
        if (setup == "p4_auto" and not casting and self.ctl.busy() in ("none", "video")
                and self.p4_upgrade(now)):
            raise Relink()
        self.radio_tick(m)
        self.cast_tick(m)
        self.sd_tick(m)
        self.wifi_tick(m, now)
        self.scan_tick(m, now)
        if self.mode == "apps" and self.ctl.vsrc is None:
            self.top_tick(m, now)
        self.frame_cap(m, now)
        m.note = "Keyboard: here" if self.mode == "apps" and self.top and self.top.keys.holder == "cyd" else ""
        self.bar_tick(m, now)
        self.ctl.tick(m)   # the control socket's link work, here on the screen loop
        self.monitor_tick(m, now)
        self.touch_tick(m)
        if setup == "grove_wifi":   # one link at a time: Grove only to hand the network over, or lent to an op
            if self.kind == "wifi" and self.want_grove_for:
                raise Relink("grove")
            with self.ctl.lock:   # against borrow(): Grove isn't given back the moment an op asks for it
                if self.kind == "grove" and self.wifi_ready and not self.want_grove_for and self.ctl.busy() == "none":
                    self.live = None   # borrow() waits for the next Grove session
                    raise Relink()
        if now - self.stats[0] >= 2:   # status for the app, every 2 s
            t, f, b = self.stats
            self.set_status(state="linked", fps="%.1f" % ((m.frames - f) / (now - t)) if m.frames >= f else "0",
                            kbs="%.0f" % ((m.sent - b) / 1024 / (now - t)) if m.sent >= b else "0",
                            errors=getattr(m, "recoveries", 0), cyd_backlight=want * 100 // 255,
                            battery="%d" % bat[0] if bat else "", on_battery=int(on_battery),
                            battery_ma=bat[2] if bat else "")
            self.stats = (now, m.frames, m.sent)
            if m.frames < f:
                self.stats = (now, 0, 0)

    def frame_cap(self, m, now=None):
        """Slow quiet Apps screens. Input wakes the link pump without waiting for the next redraw."""
        if not hasattr(m, "periods"):
            m.periods = (m.period, m.fast_period)
        m.period, m.fast_period = m.periods
        m.idle_wake = None
        if self.mode != "apps" or self.ctl.vsrc is not None or not self.top or self.top.home.view == "maze":
            m.app_view = None
            return
        home = self.top.home
        hud = home.hud or {}
        # A full, plugged-in CP0 may say "Not charging". Use the same fuel-gauge
        # sample as brightness and sleep, never infer discharge from the icon.
        bat = getattr(self, "bat", None)
        battery = isinstance(home, cydbig.BigSource) and (bat[1] if bat else hud.get("discharging", False))
        floor = .2 if battery else 0
        now = time.monotonic() if now is None else now
        view = (home.view, id(m.src))
        if getattr(m, "app_view", None) != view or m.reset:
            m.app_view, m.app_motion = view, now
        # A HUD update once a second is not motion. Two consecutive changes wake moving apps.
        if m.recent[-2:] == [True, True]:
            m.app_motion = now
        last_input = max(self.key_at, self.top.keys.at)
        quiet = now - max(last_input, m.app_motion)
        if self.cfg.on("app_idle") and quiet >= 2:
            floor = .5 if quiet >= 8 else .2
        # A touch can arrive during a send or while the loop is already active.
        # Keep handling input at every cap, including the 5 Hz battery limit.
        m.idle_wake = lambda: bool(self.taps) or max(self.key_at, self.top.keys.at) > last_input
        m.period, m.fast_period = (max(p, floor) for p in m.periods)

    def hello_flags(self):
        """HELLO's: no key bar when the setting hides it, and in mode Apps (its own buttons are there)."""
        return 0 if self.cfg.on("key_bar") and self.cfg.get("mode") != "apps" else HELLO_NO_BAR

    def fit_bar(self, info):
        """extend's pages and off's black fill the whole area (no key bar: 240)."""
        if (self.dash.w, self.dash.h) != (info["w"], info["bar_y"]):   # the CYD's or the P4 board's size
            self.dash.w, self.dash.h, self.dash.cache = info["w"], info["bar_y"], None
            self.blank = Blank(info["w"], info["bar_y"])

    def picture(self, m):
        """The Picture (fill) and Status line settings on the mirror. Mode Apps: Top's own screens at 1:1 without the
        CYD's status line (Home has its own), or the app filled (TopSource), as Top picks by the Picture setting."""
        # full: an AnySize app's virtual screen is the CYD's size (so 1:1 when stretched), anything else stretched
        fill = self.mode in PICTURE_MODES and {"on": "stretch", "zoom": "zoom", "full": "stretch"}.get(
            self.cfg.get("fill"))
        status = self.mode in PICTURE_MODES and self.mode != "apps" and self.cfg.on("status_line")
        if self.mode == "apps" and self.top and self.ctl.vsrc is None:
            src = self.top.src_for(fill)
            if src is not m.src:
                m.set_source(src)
            if src is not self.top.src:
                fill = None
        m.set_fill(fill)
        m.set_status(status)

    def apply_mode(self, m, mode):
        log.info("mode %s", mode)
        bar = mode != "apps" and self.cfg.on("key_bar")   # mode Apps: its own buttons where the key bar was
        wrong = (m.info["bar_y"] < m.info["h"]) != bar
        if wrong or (mode == "apps") != (self.mode == "apps"):
            if set_bar(m.link, m.info, bar):   # firmware 0.15.10: at once; set_source below sends it all again
                self.fit_bar(m.info)
            elif wrong and supports(m.info, "no_bar"):   # older: a new HELLO (hello_flags); 0.7 has the flag
                log.info("mode %s: the key bar %s with a new HELLO", mode, "back" if bar else "off")
                raise Relink()
        ctl = self.ctl
        if self.mode is not None and mode != self.mode and ctl and ctl.vsrc is not None:   # it would hide the video
            ctl.video_close()
            ctl.video["msg"] = "stopped: mode changed"
        if self.mode == "swap" and mode != "swap":
            self.lcd(None)   # give the CardputerZero its screen back
        if mode == "apps":   # the slot runs on through a video and a lost link (start() is once per mode change)
            self.top = self.top or cydtop.Top(dash=Dashboard(320, cydhome.BAR_Y), cfg=self.cfg)
            self.top.scan, self.top.ble_scan = self.request_scan, self.request_ble
            self.top.cast = self.cast_request
            self.top.has_radios = supports(m.info, "radio")
            self.top.set_screen(m.info["w"], m.info["h"], self.cfg.get("layout"))
            if isinstance(self.top.home, cydtop.cydbig.BigSource):
                self.top.home.has_gpio = supports(m.info, "io")
                self.top.home.jp1 = ()
                self.top.home.connection = {"wifi": net_name(self), "usb": "USB", "grove": "Grove"}.get(self.kind, "")
                self.top.refresh_home()
            self.top_keys = self.top_keys or SlotKeys(self.top.slot)
            self.top.keys.watch()   # cp0's keyboard: watched for the chords, grabbed while the CYD has it
            self.top.start()   # off the loop; top_tick puts its error into the status
        elif self.top and self.top.wanted:
            self.top_keys.release_all()
            self.top.stop()
            self.set_status(top_error="", top_msg="")
        self.mode = mode
        src = {"extend": self.dash, "off": self.blank, "apps": self.top and self.top.home}.get(mode, self.fb or self.blank)
        m.set_source(src)
        self.picture(m)
        self.bl_sent = None

    def lcd(self, level):
        """Swap: the CardputerZero's backlight to 0, or back (None) to what it was."""
        for d in glob.glob("/sys/class/backlight/*"):
            try:
                cur = _read(d + "/brightness")
                if level is None:
                    if self.saved_lcd is not None:
                        with open(d + "/brightness", "w") as f:
                            f.write(self.saved_lcd)
                    self.saved_lcd = None
                elif cur != str(level):
                    if self.saved_lcd is None or cur != "0":
                        self.saved_lcd = cur
                    with open(d + "/brightness", "w") as f:
                        f.write(str(level))
            except OSError:
                pass
            return

    # ---- the link ----
    p4_seen = False
    p4_quiet_until = 0.0
    p4_retry = 0.0
    p4_probe_at = 0.0
    p4_ceiling = 2500000
    p4_actual = P4_UART_BAUD

    def p4_handshake(self, link, flags):
        # Discover at the recovery speed before changing baud. Old CN2 firmware
        # ignores baud requests, so never switch the host on those versions.
        base = P4_UART_BAUD
        def discover():
            return handshake(link, base, bauds=(base,), initial=base,
                             flags=flags, first_wait=.25, try_wait=.13)
        try:
            info, baud = discover()
        except LinkError:
            if not self.p4_seen or self.p4_actual != base or not grove_resync(link):
                raise
            info, baud = discover()
        if (info.get("caps") or {}).get("board") != "p4":
            raise LinkError("P4 UART requires a P4 receiver")
        value = self.cfg.get("baud")
        target = self.p4_ceiling if value == "auto" else int(value) if value.isdigit() else base
        if fw_at_least(info, 1, 3, 4) and target in P4_RATES and target != base:
            self.p4_actual = target
            info, baud = handshake(link, target, bauds=(target,), initial=base,
                                   flags=flags, first_wait=.25, try_wait=.15)
        self.p4_actual = baud
        self.p4_seen = True
        return info, baud

    def p4_upgrade(self, now):
        # CAPS does not take ownership of the picture. Only probe the side
        # UART while on Wi-Fi, and never cycle the Grove power output.
        if self.kind == "usb" or now < self.p4_probe_at or now < self.p4_retry:
            return False
        self.p4_probe_at = now + 3
        if any(usb_ports(("303a:82aa",))):
            return True
        if self.kind != "wifi":
            return False
        try:
            port = Serial(GROVE_PORT)
            try:
                port.set_baud(P4_UART_BAUD)
                reply = Link(port).request(CAPS, b"", CAPS_R, .035)
                return parse_caps(reply)["board"] == "p4"
            finally:
                port.close()
        except (OSError, LinkError):
            return False

    def candidates(self):
        """Ordered transport candidates. Only P4 Auto probes both cables."""
        setup = self.cfg.get("setup")
        if setup == "p4_auto":
            choices = [(p, "usb") for p, _ in usb_ports(("303a:82aa",))][:1]
            choices.append((GROVE_PORT, "grove"))
            ip = self.cfg.get("cyd_ip")
            if ip and self.wifi_fallback():
                choices.append(("wifi:" + ip, "wifi"))
            return choices
        if setup == "usb":
            ports = [(p, "usb") for p, _ in usb_ports()][:1]
            ip = self.cfg.get("cyd_ip")   # the radio board's own, from its WIFI_GET (check_radio_board guards it)
            return ports or ([("wifi:" + ip, "wifi")] if ip and self.wifi_fallback() else [])
        if setup == "wifi" or setup == "grove_wifi" and self.wifi_ready:
            ip = self.cfg.get("cyd_ip")
            ips = [P4_USB_IP] if setup == "wifi" and p4_on_usb() else []
            if ip and ip not in ips:
                ips.append(ip)
            return [("wifi:" + i, "wifi") for i in ips]
        return [(GROVE_PORT, "grove")]

    def wifi_sync(self, m, setup=None):
        """Over a wire (firmware 0.8+): reads WIFI_GET and sends WIFI_SET only if needed: the settings' network differs
        from the CYD's saved one (or it has none); on grove/usb (0.12+) also when its radio is on, to turn it off keeping
        the network; on a Wi-Fi setup (or `setup`, the one being switched to) when its radio is off. Returns the parsed
        WIFI_INFO (its state is what the CYD is now), None if it didn't answer."""
        cfg = self.cfg
        try:
            w = parse_wifi_info(m.link.request(WIFI_GET, b"", WIFI_INFO))
        except Nak:
            return None
        ssid, password = cfg.get("wifi_ssid"), cfg.get("wifi_pass")
        setup = setup or cfg.get("setup")
        fallback = setup in ("usb", "p4_auto") and self.wifi_fallback()   # the P4 on USB joins with its radio on
        if fallback and self.c6_state == C6_FAILED:
            return w   # its radio didn't start: nothing to join with
        keep = setup in ("grove", "usb") and supports(self.info, "keep_off") and bool(ssid) and not fallback
        token = cfg.get("wifi_token")
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            token = os.urandom(TOKEN_LEN).hex()
            self.remember(wifi_token=token)
        want = (ssid, password, token)
        if setup in ("grove", "usb") and not supports(self.info, "keep_off"):
            # firmware before 0.12 joins whatever it is given, and its radio costs Grove data: hand nothing over, make
            # it forget any network (no wifi_handed kept: the network goes over with KEEP_OFF once it is on 0.12)
            if w["ssid"] or w["state"] != "off":
                try:
                    m.link.request(WIFI_SET, wifi_set_payload("", "", b""), timeout=2.0)
                    w["ssid"], w["state"] = "", "off"
                    log.info("Wi-Fi: the CYD (firmware before 0.12) forgets its network")
                except (Nak, ValueError) as e:
                    log.warning("Wi-Fi settings not taken: %s", e)
            return w
        # the CYD only reports the SSID: a changed password is caught by the hash of what was last handed over
        handed = hashlib.sha256("\0".join(want).encode()).hexdigest() if ssid else ""
        if ssid != w["ssid"] or handed != cfg.get("wifi_handed") or (keep and w["state"] != "off") or (
                ssid and w["state"] == "off" and (setup in ("grove_wifi", "wifi") or
                                                  fallback and not self.fallback_sent)):   # kept off before
            try:
                m.link.request(WIFI_SET, wifi_set_payload(ssid, password, bytes.fromhex(token), keep), timeout=2.0)
                self.remember(wifi_handed=handed)
                self.fallback_sent = fallback   # once a link: a board that stays "off" isn't asked every poll
                w["state"] = "off" if keep or not ssid else "connecting"
                log.info("Wi-Fi: %s", ("network %s given to the CYD%s" % (ssid, ", radio off" if keep else ""))
                         if ssid else "the CYD forgets its network")
                prof = wifi_profile_after(ssid, keep)
                if supports(self.info, "profiles") and self.info.get("wifi_profile") != prof:
                    # it saved the network and restarts into the other memory layout: this link drops, as expected
                    self.restart_at, w["restarting"] = time.monotonic(), True
                    log.info("Wi-Fi: the CYD restarts into its %s memory layout", "Wi-Fi" if prof else "cable")
            except (Nak, ValueError) as e:
                log.warning("Wi-Fi settings not taken: %s", e)
        return w

    def join_why(self, m):
        """Why the CYD hasn't joined: its last Wi-Fi drop reason, read with DIAG (firmware 0.12.1+), in words."""
        if not supports(self.info, "diag"):
            return join_reason(None)
        try:
            return join_reason(parse_diag(m.link.request(DIAG, b"", DIAG_R))["wifi_reason_code"])
        except (Nak, ValueError):
            return join_reason(None)

    def wifi_tick(self, m, now):
        """While linked (firmware 0.8+): over a wire, wifi_sync once per link and when the network settings change;
        every 10 s on the Wi-Fi setups ask how its Wi-Fi is and keep its address."""
        if self.restart_at is not None:   # the CYD restarts into its other memory profile: link again
            raise Relink()
        if self.cfg.get("setup") == "p4_uart" or (self.cfg.get("setup") == "p4_auto" and not self.wifi_fallback()):
            return  # keep the saved wireless network available for recovery
        if not supports(self.info, "wifi_link") or self.joining and self.kind != "wifi":
            return   # joining: check_join drives the CYD's Wi-Fi meanwhile (also across a restart)
        cfg = self.cfg
        wifi_setup = cfg.get("setup") in ("grove_wifi", "wifi")
        fallback = self.wifi_fallback()
        if self.kind == "wifi" and cfg.get("setup") == "usb" and now - self.usb_at >= 2:   # on the fallback: USB back?
            self.usb_at = now
            if usb_present():
                log.info("USB is back: the link goes back to it")
                raise Relink()
        net = (cfg.get("wifi_ssid"), cfg.get("wifi_pass"))
        handing = self.kind != "wifi" and not self.wifi_ready   # grove_wifi's Grove session: joined yet?
        if self.kind != "wifi" and net != self.wifi_net:   # a new session or new network: a new join window, from now
            self.hand_since, self.join_failed = now, None
            if self.wifi_net is not None:
                self.fallback_sent = False   # a new network: handed over again
        # joined but unreachable over Wi-Fi is not a failed join: that reason stays on show
        if wifi_setup and handing and not (self.join_failed or self.wifi_unreachable) and self.hand_since is not None and (
                now - self.hand_since >= JOIN_S):
            self.join_failed, self.join_failed_why = cfg.get("wifi_ssid"), self.join_why(m)
            log.info("Wi-Fi: didn't join %s within %g s (%s): the picture stays on Grove", self.join_failed, JOIN_S,
                     self.join_failed_why)
        # not joined in time: asked again every 60 s (it may join later), and anew when the network settings change
        waiting = self.join_failed or self.wifi_unreachable
        poll = (wifi_setup or fallback) and now - self.wifi_at >= (
            WIFI_RETRY_S if waiting else 1 if handing and wifi_setup else 10)
        if self.kind == "wifi":   # a new network takes effect over a wire: WIFI_SET here would drop this link
            # An active stream already proves connectivity. Keep radio RPCs and
            # monitoring traffic out of the JPEG pipeline, especially on older P4 firmware.
            if getattr(m, "stream", None) and m.video_q is not None:
                return
            w = parse_wifi_info(m.link.request(WIFI_GET, b"", WIFI_INFO)) if poll else None
        elif net != self.wifi_net or poll:
            self.wifi_net = net
            w = self.wifi_sync(m)
            if self.restart_at is not None:
                raise Relink()
        else:
            return
        if poll or w:
            self.wifi_at = now
        if not w:
            return
        self.status.update(wifi_state=w["state"], wifi_rssi=w["rssi"] if w["state"] == "connected" else "",
                           wifi_ssid=w["ssid"])
        if w["state"] == "connected" and (w["ip"], w["name"]) != (cfg.get("cyd_ip"), cfg.get("cyd_name")):
            self.remember(cyd_ip=w["ip"], cyd_name=w["name"])
            self.status["cyd_ip"] = w["ip"]
        if wifi_setup and self.kind != "wifi" and w["state"] == "connected" and w["ip"] != "0.0.0.0" and (
                not self.wifi_unreachable or now - self.wifi_unreachable[0] >= WIFI_RETRY_S):
            self.wifi_ready, self.wifi_unreachable = True, None

    def grove_setup(self):
        try:
            led("grove_fun", 0)
            if self.cfg.get("setup") in GROVE_SETUPS and not led_on(led("grove_5v_out", 1)):
                self.grove_powered = True
                log.info("Grove 5V on")
                time.sleep(0.8)   # the CYD boots
        except OSError as e:
            log.warning("cannot set the Grove port up (%s): is pi in group gpio?", e)

    def grove_release(self, why):
        """Switches the Grove 5V off again if we switched it on (a 5V the user turned on elsewhere is left alone)."""
        if not self.grove_powered:
            return
        try:
            led("grove_5v_out", 0)
            self.grove_powered = False
            log.info("Grove 5V off (%s)", why)
        except OSError as e:
            log.warning("cannot switch the Grove 5V off (%s)", e)

    def run(self):
        for kind in (BuiltinKeys, UInput):
            try:
                self.keys = kind()
                break
            except OSError as e:
                log.warning("touch keys: %s failed (%s)", kind.__name__, e)
        self.cfg.load()
        self.set_status(state="searching")
        self.ctl.start()
        self.fast_join_until = time.monotonic() + 35
        try:
            while True:
                if not self.link_once():
                    self.set_status(state="searching", link="", port="")
                time.sleep(.25 if self.quick_join() else 1)
        finally:
            self.ctl.video_close("service stopped")
            if self.top:
                self.top.stop(wait=True)
            if self.mode == "swap":
                self.lcd(None)
            if self.keys:
                self.keys.release_all()
            if self.cfg.get("setup") in GROVE_SETUPS:   # usb / wifi: the 5V is left as found
                self.grove_release("service stopped")
            self.set_status(state="stopped")

    def link_once(self):
        """One pass: a session on each candidate (Grove when the last Relink asked for it); False if none."""
        self.cfg.load()
        self.ctl.check_reconnect()
        self.stored_check(time.time())
        if self.cfg.get("setup") in P4_SETUPS and self.grove_powered:
            self.grove_release("P4 data only")
        if self.cfg.get("setup") != self.last_setup:   # a new setup starts its own way (grove_wifi: Grove first)
            self.p4_retry = self.p4_probe_at = 0.0
            self.last_setup, self.wifi_ready, self.wifi_unreachable = self.cfg.get("setup"), False, None
        to, self.relink_to = self.relink_to, None
        cands = [(GROVE_PORT, "grove")] if to == "grove" else self.candidates()
        for port, kind in cands:
            if kind == "grove":
                # A failed speed change needs a silent interval. Repeated
                # wrong-baud probes would keep the receiver from timing out.
                if self.last_setup in P4_SETUPS and time.monotonic() < self.p4_quiet_until:
                    continue
                self.grove_setup()
            if self.session(port, kind) or self.cfg.get("setup") != self.last_setup:
                break  # planned change or sleep: discard the old candidates
        return bool(cands)

    def quick_join(self):
        # JumpBox local AP: the known peer will be on-link as soon as it associates.
        return ((self.cfg.get("setup") == "p4_auto" or
                 self.cfg.get("setup") == "wifi" and self.cfg.get("cyd_ip").startswith("10.77.0."))
                and time.monotonic() < getattr(self, "fast_join_until", 0))

    def open_wifi(self, port):
        """TcpPort to the CYD at wifi:<ip>; if that address doesn't answer, its mDNS name is looked up (avahi) and
        the new address kept. OSError if neither works."""
        try:
            token = bytes.fromhex(self.cfg.get("wifi_token"))
        except ValueError:
            token = b""
        if len(token) != TOKEN_LEN:
            raise OSError("no Wi-Fi token yet")
        if self.quick_join() or port[5:] == P4_USB_IP:
            # Don't block each retry on mDNS while the hotspot is starting. The USB cable needs no look-up.
            return TcpPort(port[5:], token, timeout=1.2)
        try:
            return TcpPort(port[5:], token)
        except OSError:
            ip = avahi_resolve(self.cfg.get("cyd_name"))
            if not ip or ip == port[5:]:
                raise
        s = TcpPort(ip, token)
        log.info("the CYD moved to %s", ip)
        self.remember(cyd_ip=ip)
        return s

    def session(self, port, kind):
        try:
            s = self.open_wifi(port) if kind == "wifi" else Serial(port)
        except OSError as e:
            log.debug("%s: %s", port, e)
            self.wifi_unreachable_now(kind, port)
            return
        linked = False
        try:
            link = Link(s, self.on_key, self.on_touch, self.on_scan, on_ble=self.on_ble, on_sd=self.on_sd,
                        on_vnc=self.on_vnc, on_vnc_scan=self.on_vnc_scan)
            self.linked_with = {k: self.cfg.get(k) for k in RELINK + WIFI_NET}
            self.kind, self.wifi_net, self.wifi_at, self.restart_at = kind, None, 0.0, None
            self.net_ip = port[5:] if kind == "wifi" else ""
            self.diag_at, self.diag_up = float("-inf"), None   # a new link: the CYD may have restarted, ask DIAG anew
            self.touch_sent = False   # HELLO turns the CYD's touch mode off
            flags = self.hello_flags()
            if kind == "wifi":   # no baud rate: HELLO's is ignored; a phone hotspot: ~1 s to connect, RTTs to 0.3 s
                info, baud = handshake(link, BASE_BAUD, first_wait=WIFI_HELLO_S, bauds=(BASE_BAUD,), flags=flags,
                                       try_wait=WIFI_HELLO_TRY_S)
            elif kind == "grove" and self.cfg.get("setup") in P4_SETUPS:
                info, baud = self.p4_handshake(link, flags)
            else:
                b = self.cfg.get("baud")
                top = USB_TOP_BAUD if kind == "usb" else int(b) if b.isdigit() else (
                    PL011_TOP_BAUD if "ttyAMA" in os.path.realpath(port) else GROVE_TOP_BAUD)
                info, baud = handshake(link, top, first_wait=3.0, flags=flags)
            if self.cfg.get("setup") == "p4_auto" and (info.get("caps") or {}).get("board") != "p4":
                raise LinkError("P4 Auto requires a P4 receiver")
            self.info, self.radio_sent, self.c6_state, self.fallback_sent = info, None, None, False
            self.sd = self.sd_mode_sent = self.sd_blocked = None
            self.cast_asked = False   # a cast may be on already (the board's own, across cp0's relinks): asked again
            self.listen_sent = self.allowed = None   # Accept casts: the switch sent again, the list read again
            self.check_radio_board(info, kind)
            self.fit_bar(info)
            log.info("CYD on %s at %s: %s panel, firmware %s", port, net_name(self) if kind == "wifi" else "%d baud" % baud,
                     info["panel"], info["fw"])
            if kind == "usb" and use_bulk(info):
                try:
                    link, info = bulk_link(link, flags, info=info)
                except (OSError, LinkError) as e:
                    if str(e) != self.bulk_why:   # once, not at every relink
                        log.info("USB bulk: %s; picture over CDC", e)
                    self.bulk_why = str(e)
                else:
                    cdc, s = s, link.port
                    cdc.close()   # the board now answers on bulk; a CDC byte would turn it back
                    self.info, self.bulk_why, baud = info, None, "bulk"   # the status: no CDC baud on bulk
                    log.info("picture over USB bulk")
            d = read_diag(link, info, WIFI_HELLO_TRY_S if kind == "wifi" else 0.3)
            if d:
                log.info("%s", diag_line(d))
            self.set_status(state="linked", link=kind, port=port[5:] if kind == "wifi" else port,
                            baud="" if kind == "wifi" else baud, fw=info["fw"], panel=info["panel"],
                            fps="0", kbs="0", errors=0)
            m = Mirror(link, self.fb or self.blank, info, follow_backlight=False, window=picture_window(info, kind),
                       codec=self.cfg.get("codec"), quality=picture_quality(self.cfg, info))
            m.configure_stream("p4_uart" if kind == "grove" and self.cfg.get("setup") in P4_SETUPS else kind,
                               self.cfg.get("p4_stream"))
            m.limit = min(m.limit, picture_limit(info, kind))
            if getattr(m, "stream", None) and m.stream.transport == "p4_uart":
                m.stream.baud = baud
                m.limit = min(m.limit, 24576)
            m.preserve = self.cfg.get("setup") in P4_SETUPS
            m.raw = use_raw(m.info, self.kind)
            self.mode, self.bl_sent, self.dark_since = None, None, None
            self.live, linked = m, True
            try:
                m.run(hook=self.hook)
            finally:
                if getattr(m, "stream", None):
                    m.stream.close()
        except CydSleep as e:
            self.live = None
            if self.cast_busy():   # the board ends it before it sleeps (SLEEP): the keyboard comes back now
                self.on_vnc(dict(self.cast, state="idle", why="stopped", busy=False))
            self.ctl.drain("no CYD link (asleep)")
            if self.top:
                self.top.asleep = True   # asleep isn't lost: the top screen runs on
            self.sleep(s, link, kind, e.keep_wifi)
            self.woken(time.monotonic())
            return True
        except Relink as e:
            if linked and self.cfg.get("setup") == "p4_auto" and getattr(m, "stream", None):
                self.ctl.hold_video(m)
            self.relink_to = e.to
            log.info("relinking%s", " over Grove for the %s" % self.want_grove_for if e.to else "")
            return True
        except LinkError as e:
            if self.cfg.get("setup") in P4_SETUPS:
                self.p4_retry = time.monotonic() + 8
                if kind == "grove":
                    self.p4_quiet_until = time.monotonic() + 2.7
                if kind == "grove" and self.cfg.get("baud") == "auto" and self.p4_actual > P4_UART_BAUD:
                    self.p4_ceiling = P4_RATES[P4_RATES.index(self.p4_actual) - 1]
                    self.p4_actual = P4_UART_BAUD
            if linked and (kind == "wifi" or self.cfg.get("setup") in P4_SETUPS) and getattr(m, "stream", None):
                self.fast_join_until = time.monotonic() + 8
                self.ctl.hold_video(m)
            log.info("%s: %s", port, e)
            self.set_status(state="searching", link="", port="")
            if not linked:
                self.wifi_unreachable_now(kind, port)
        finally:
            self.live = None
            self.ctl.drain("no CYD link")
            if self.top:
                self.top.ble_failed()   # a Bluetooth scan on the big screen won't answer now
            if self.keys:
                self.keys.release_all()
            if self.top_keys:
                self.top_keys.release_all()
            if self.mode == "swap":   # unplugged or lost: the CardputerZero gets its own screen back
                self.lcd(None)
            self.mode = None
            s.close()
            if kind == "wifi" and self.relink_to != "grove":   # lost, asleep, settings: grove_wifi starts on Grove
                self.wifi_ready = False

    def wifi_unreachable_now(self, kind, port):
        """A Wi-Fi link that didn't open or handshake: grove_wifi stays on Grove (with a reason) for WIFI_RETRY_S
        instead of bouncing between the two."""
        self.wifi_ready = False
        if kind == "wifi" and self.cfg.get("setup") == "grove_wifi":   # wifi: nothing else to try, it keeps trying
            self.wifi_unreachable = (time.monotonic(), port[5:])
            log.info("Wi-Fi: the CYD didn't answer at %s: on Grove for %g s", port[5:], WIFI_RETRY_S)

    def woken(self, now):
        """Awake again: waking is activity (or the maze is back at once), and Top is lost if no link within 10 s."""
        self.key_at = now
        if self.top:
            self.top.woke(now)

    def sleep(self, s, link, kind, keep_wifi=False):
        """Deep-sleeps the CYD, then waits (sending nothing: on Grove that would wake it) for the CardputerZero's
        screen to light again or for the CYD to report a touch (or a cast coming in). keep_wifi (an idle sleep) with
        Accept casts on: the P4 board keeps its Wi-Fi and listener up."""
        flags = (CYD_WAKE_TOUCH if self.cfg.on("wake_touch") else 0) | CYD_WAKE_LINK
        if keep_wifi and supports(self.info, "vnc_listen") and self.cfg.on("cast_accept"):
            flags |= CYD_WAKE_KEEP_WIFI
        try:
            link.request(SLEEP, bytes([flags]), timeout=0.5)
        except LinkError:
            pass
        if self.mode == "swap":
            self.lcd(None)
        self.mode = None
        log.info("CYD asleep")
        self.set_status(state="asleep", fps="0", kbs="0")
        s.set_baud(BASE_BAUD)
        p = Parser(MAX_REPLY, crc=link.parser.crc)   # a no-CRC P4 bulk session: its wake KEY comes with crc 0
        while True:
            try:
                data = s.read(0.5)
            except LinkGone:
                if kind == "usb":
                    return   # unplugged while asleep: the next session looks for it
                data = b""
                time.sleep(0.5)
            except LinkError:   # grove_wifi: its Wi-Fi went with it; the wake goes over Grove
                data = b""
                time.sleep(0.5)
            for t, _, payload in p.feed(data):
                if t == KEY and payload[:1] == bytes([7]):   # touched awake: wake the CardputerZero too
                    log.info("CYD woken by a touch")
                    if self.keys:
                        self.keys.key(7, True)
                        self.keys.key(7, False)
                    return
            bat, low = battery(), self.cfg.num("battery_low", 0, 90)
            if bat and bat[1] and low and bat[0] < low:
                continue   # on a low battery the CYD stays asleep until there is power again
            opened = self.ctl.in_use()
            if opened or ((backlight_level() or 0) > 0 and self.cfg.get("mode") != "off"):
                log.info("%s: waking the CYD", "jbweb's CYD page is open" if opened else "screen on")
                if kind == "usb":
                    s.pulse_reset()
                return   # on Grove the next HELLO's start bit wakes it
            if self.cfg.load() and any(self.cfg.get(k) != self.linked_with.get(k) for k in RELINK):
                return


class CydSleep(Exception):
    """Time for the CYD to sleep; keep_wifi: an idle sleep (not a low battery), so with Accept casts on the P4 board
    keeps its Wi-Fi and listener up (screen off only) and a cast coming in wakes it."""
    def __init__(self, keep_wifi=False):
        super().__init__()
        self.keep_wifi = keep_wifi


PICTURE_MODES = ("mirror", "swap", "apps")   # the Picture (fill) and Status line settings apply


# ---- the control socket: jbweb (another user, can't read our home) drives every CYD control through it ----
VERSION = "0.34.1"   # this package's version (app-builder.json)
APP_SOCK = "/run/cydscreen/app.sock"   # the directory: tmpfiles.d, 0750 pi:cydnet
JOIN_S = 20.0   # a Wi-Fi join (check_join, grove_wifi's handover) gets this long
WIFI_HELLO_S, WIFI_HELLO_TRY_S = 6.0, 1.5   # HELLO over Wi-Fi: how long in all, and each try (a phone hotspot)
WIFI_RETRY_S = 60.0   # grove_wifi: after a failed join or Wi-Fi link, Wi-Fi is tried again after this long
GROVE_WAIT_S = 15.0   # grove_wifi: an op waits this long for the Grove session it borrows
# s after a control command that the CYD is kept awake (woken if asleep). 10 s was too short: jbweb runs the CYD
# page's three requests a tick on a 4-thread pool it shares with every module, so the gaps can pass 10 s
IN_USE_S = 45.0
MAX_REQUEST = 4096
CAPTURE_NAME = re.compile(r"cyd-\d{8}-\d{6}\.pcap")


def _choice(label, vals, names, group):
    return {"type": "choice", "choices": list(vals), "names": list(names), "label": label, "group": group}


# what the CYD+ app's pages set (app/main.c OPTS, in its words; a test checks they agree), and its Wi-Fi row.
# group: the section jbweb's CYD page shows it in (GROUPS order); this dict's order is the order within a section.
GROUPS = ("Connection", "Picture", "Display", "Touch", "Power")
SCHEMA = {
    "setup": dict(_choice("Setup", SETUPS, ("Grove", "USB", "Grove power + Wi-Fi picture", "Own power + Wi-Fi", "P4 CN2 data only", "P4 Auto"),
                          "Connection"), help=[
        "cp0 powers the CYD and sends the picture through the Grove cable. Fastest and most reliable.",
        "cp0 powers the CYD and sends the picture through USB. Slower (about 50 KB/s).",
        "cp0 powers the CYD through Grove; the picture goes over Wi-Fi. Grove is used for updates, scans and monitor.",
        "The CYD runs on its own charger or power bank; everything goes over Wi-Fi. No firmware updates without a cable.",
        "CN2 data only. P4 1.3.3 stays at 1.5 Mbaud. Isolate Grove 5V and CN2 VIN.",
        "P4 Auto tries USB, CN2 data only, then saved Wi-Fi. Keep both power wires isolated."]),
    "baud": _choice("Grove speed", ("auto", "1500000", "2000000", "2500000", "3000000"),
                    ("Auto", "1.5 Mbaud", "2 Mbaud", "2.5 Mbaud", "3 Mbaud"), "Connection"),
    "wifi_ssid": {"type": "str", "min": 0, "max": 32, "label": "Wi-Fi network name (SSID)", "group": "Connection"},
    "wifi_pass": {"type": "str", "min": 0, "max": 64, "label": "Wi-Fi password", "group": "Connection"},
    "wifi_radio": dict(_choice("Wi-Fi radio", ("on", "off"), ("On", "Off"), "Connection"), help=[
        "Boards with radio switches only (the ESP32-P4 board): its Wi-Fi is on. On USB it joins the network, and the "
        "picture goes over Wi-Fi while the cable is out.", "Its Wi-Fi is off. A CYD ignores this setting."]),
    "bt_radio": dict(_choice("Bluetooth radio", ("on", "off"), ("On", "Off"), "Connection"), help=[
        "Boards with radio switches only (the ESP32-P4 board): Bluetooth is on, for the Bluetooth scan.",
        "Bluetooth is off. A CYD ignores this setting."]),
    "sd_mode": dict(_choice("SD card", SD_MODES, ("Board", "cp0 drive", "Off"), "Connection"), help=[
        "Boards with a microSD slot only (the ESP32-P4 board): the board keeps its card.",
        "The board hands its microSD card to cp0 as a USB drive (USB link only) and leaves it alone meanwhile. "
        "Unmount it on cp0 before changing this: until then the board keeps it as a drive.",
        "The slot is off and the card unpowered: safe to take out or swap. A CYD ignores this setting."]),
    "mode": _choice("Mode", ("mirror", "extend", "swap", "apps", "off"), ("Mirror", "Extend", "Swap", "Apps", "Off"),
                    "Picture"),
    "fill": _choice("Picture", ("off", "on", "zoom", "full"), ("1:1", "Fill screen", "Zoom", "Full screen"), "Picture"),
    "layout": _choice("Layout", ("auto", "big", "classic"), ("Auto", "Big screen", "Classic"), "Picture"),
    "codec": _choice("Encoding", ("auto", "zlib", "jpeg"), ("Auto", "Lossless", "JPEG"), "Picture"),
    "quality": _choice("JPEG quality", ("60", "70", "80", "90"), ("60", "70", "80", "90"), "Picture"),
    "p4_fps": _choice("P4 video FPS", p4stream.RATES, p4stream.RATES, "Picture"),
    "p4_stream": _choice("P4 video", tuple(p4stream.MODES), tuple(p4stream.MODES.values()), "Picture"),
    "board": _choice("CYD board", ("auto", "cyd2usb", "cyd2usb-ili", "cyd", "p4"),
                     ("Auto", "2-USB ST7789", "2-USB ILI9341", "Original", "ESP32-P4 4.3in"), "Picture"),
    "brightness": _choice("Brightness", ("25", "40", "60", "80", "100"), ("25%", "40%", "60%", "80%", "100%"),
                          "Display"),
    "follow_backlight": _choice("Follow the screen", ("on", "off"), ("On", "Off"), "Display"),
    "key_bar": _choice("Key bar", ("on", "off"), ("Shown", "Hidden"), "Display"),
    "status_line": _choice("Status line", ("on", "off"), ("Shown", "Hidden"), "Display"),
    "keys": _choice("Touch keys", ("on", "off"), ("On", "Off"), "Touch"),
    "touch": _choice("Touch to cp0", ("off", "on"), ("Off", "On"), "Touch"),
    "wake_touch": _choice("Wake on touch", ("on", "off"), ("On", "Off"), "Touch"),
    "sleep_after": _choice("Sleep after dark (plugged in)", ("0", "30", "60", "300", "900"),
                           ("Never", "30 s", "1 min", "5 min", "15 min"), "Power"),
    "battery_sleep_after": _choice("Sleep on battery", ("0", "30", "60", "300", "900"),
                                   ("Never", "30 s", "1 min", "5 min", "15 min"), "Power"),
    "screensaver": _choice("Screensaver", ("off", "maze"), ("Off", "Maze"), "Power"),
    "battery_brightness": _choice("On battery", ("20", "30", "40", "60"), ("20%", "30%", "40%", "60%"), "Power"),
    "battery_low": _choice("Battery low sleep", ("0", "10", "15", "25"), ("Off", "<10%", "<15%", "<25%"), "Power"),
}
SECRETS = ("wifi_pass",)   # never returned: "" and "set" in its schema entry


class BadArg(Exception):
    pass


def _err(text):
    return {"ok": False, "err": text}


def _cast_reply(why):
    return _err(why) if why else {"ok": True}


def _arg(r, key, kind, default=None, lo=None, hi=None):
    """r[key] checked: kind bool, int or float (a whole float passes as int), within lo..hi."""
    v = r.get(key, default)
    if kind is bool:
        ok = isinstance(v, bool)
    else:
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and (kind is float or v == int(v))
    if not ok or (lo is not None and not lo <= v <= hi):
        raise BadArg("%s: %s%s" % (key, {bool: "true or false", int: "a whole number", float: "a number"}[kind],
                                    " from %s to %s" % (lo, hi) if lo is not None else ""))
    return kind(v)


class Job:
    """Link work the screen loop does for a socket client (Control.tick); done is set with the reply."""

    def __init__(self, fn, on_fail=None):
        self.fn, self.on_fail, self.reply, self.done = fn, on_fail, None, threading.Event()

    def finish(self, reply):
        self.reply = reply
        self.done.set()


class Control:
    """/run/cydscreen/app.sock: one JSON object a line in, one a line out (README: "jbweb control socket"). Each
    client has its own thread; work on the link goes to the screen loop as a Job (as the request files do)."""

    def __init__(self, svc):
        self.svc, self.jobs, self.lock, self.cond = svc, queue.Queue(), threading.Lock(), threading.Condition()
        self.op = None   # scan, bench, firmware: running for a client
        self.scans, self.last_scan = 0, (0, [])
        self.ble_scans, self.last_ble = 0, (0, [])   # Bluetooth scans finished; the last one's (unix time, devices)
        self.vnc_scans, self.last_vnc = 0, (0, [])   # Cast scans finished; the last one's (unix time, sources)
        self.fw = {"state": "idle", "pct": 0, "msg": ""}
        self.server = None
        self.reconnect = None
        self.vsrc, self.vstop = None, False   # the VideoSource playing; Stop asked
        self.video = {"state": "idle", "source": "", "msg": "", "fps": 0.0, "dropped": 0, "frames": 0}
        self.sound_at, self.sound_thread = 0.0, None   # apply_sound runs on its own thread, at most once a second
        self.used_at = -IN_USE_S   # the last command: jbweb's CYD page asks every 2 s while it is open

    def video_playing(self):
        v = self.vsrc
        return v is not None and v.state == "playing" and not v.paused

    def in_use(self, now=None):
        """True while a client (jbweb's CYD page) has asked something lately: the CYD stays awake, or wakes."""
        return (time.monotonic() if now is None else now) - self.used_at < IN_USE_S

    # ---- the socket ----
    def start(self, path=APP_SOCK):
        """Listens on path (0660, the directory's group); False when the directory isn't there (an old install)."""
        d = os.path.dirname(path)
        if not os.path.isdir(d):
            log.info("no %s (tmpfiles.d not applied yet?): no control socket for jbweb", d)
            return False
        ctl = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                while True:
                    try:
                        line = self.rfile.readline(MAX_REQUEST + 1)
                        if not line:
                            return
                        if len(line) > MAX_REQUEST and not line.endswith(b"\n"):
                            reply = _err("request over 4 KB")
                            while line and not line.endswith(b"\n"):   # the rest of it
                                line = self.rfile.readline(65536)
                        else:
                            reply = ctl.handle_line(line)
                        self.wfile.write(json.dumps(reply).encode() + b"\n")
                    except OSError:
                        return

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        try:
            self.server = Server(path, Handler)
            os.chmod(path, 0o660)
            try:
                os.chown(path, -1, os.stat(d).st_gid)   # cydnet: jbweb is a member
            except OSError as e:
                log.warning("cannot give %s the group of %s: %s", path, d, e)
        except OSError as e:
            log.warning("no control socket %s: %s", path, e)
            return False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        log.info("control socket %s", path)
        return True

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()

    def handle_line(self, line):
        try:
            r = json.loads(line)
        except ValueError:   # UnicodeDecodeError too
            return _err("bad JSON")
        if not isinstance(r, dict):
            return _err("a request is one JSON object")
        cmd = r.get("cmd")
        fn = self.COMMANDS.get(cmd) if isinstance(cmd, str) else None
        if not fn:
            return _err("unknown command")
        if cmd not in self.READS or r.get("use") is True:   # Home's / JumpBox's status polls must let the CYD sleep
            self.used_at = time.monotonic()
        try:
            return fn(self, r)
        except BadArg as e:
            return _err(str(e))
        except Exception as e:   # never take the service down
            log.exception("control socket: %s", cmd)
            return _err("internal error: %s" % e)

    # ---- the screen loop's side ----
    def run(self, fn, wait, on_fail=None):
        """fn(mirror) on the screen loop; its reply (waiting up to `wait` s; 0: {"ok": true} at once)."""
        if self.svc.live is None:
            return _err("no CYD link")
        job = Job(fn, on_fail)
        self.jobs.put(job)
        if not wait:
            return {"ok": True}
        if not job.done.wait(wait):
            # shortcut: a late job still runs; fine for the commands we have (none undoes anything)
            return _err("the service did not get to it in time")
        return job.reply

    def tick(self, m):
        """The screen loop: the video's end, then the jobs waiting. A link error ends the session as usual, after the
        reply."""
        v = self.vsrc
        if v is not None and (self.vstop or v.state != "playing"):
            self.video_close(m=m)
        elif v is not None:   # pactl can block for seconds: not on this thread
            now = time.monotonic()
            if now - self.sound_at >= 1 and not (self.sound_thread and self.sound_thread.is_alive()):
                self.sound_at = now
                self.sound_thread = threading.Thread(target=v.apply_sound, daemon=True)
                self.sound_thread.start()
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            m.settle()   # the picture's packets in flight first: the job has the link to itself
            try:
                job.finish(job.fn(m))
            except Nak as e:
                job.finish(_err(str(e)))
            except LinkError as e:
                job.finish(_err(str(e)))
                raise
            except Exception as e:   # a bug in a job: the client hears, the screen goes on
                log.exception("control socket job")
                job.finish(_err("internal error: %s" % e))

    def hold_video(self, m):
        # Keep the same player clock for a short interruption. No replay of old frames.
        if (self.reconnect is None and self.video_playing() and not self.vstop and
                self.svc.cfg.get("setup") in ("wifi", "p4_auto", "p4_uart") and m.src is self.vsrc):
            self.reconnect = (time.monotonic() + 35, self.svc.mode, self.svc.cfg.get("cyd_ip"),
                              m.video_q, m.half, m.stream.fps)
            log.info("P4 link interrupted, holding video for up to 35 s")

    def check_reconnect(self, m=None):
        if self.reconnect is None:
            return
        deadline, mode, ip, quality, half, fps = self.reconnect
        cfg = self.svc.cfg
        if self.vstop or not self.video_playing():
            self.video_close()
        elif (time.monotonic() >= deadline or cfg.get("mode") != mode or cfg.get("setup") not in ("wifi", "p4_auto", "p4_uart")
              or (cfg.get("setup") == "wifi" and cfg.get("cyd_ip") != ip) or (m is not None and not getattr(m, "stream", None))):
            self.video_close("P4 reconnect expired or settings changed")
        elif m is not None:
            self.reconnect = None
            m.stream.fps = fps
            m.set_source(self.vsrc, quality, half)
            log.info("P4 link restored, continuing video")

    def drain(self, why):
        """Fail outstanding jobs. Only an interrupted wireless P4 player can wait."""
        if self.reconnect is None:
            self.video_close(why)
        else:
            self.check_reconnect()
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            job.finish(_err(why))
            if job.on_fail:
                job.on_fail(why)

    def scanned(self, nets):
        with self.cond:
            self.scans += 1
            self.last_scan = (int(time.time()), nets)
            self.cond.notify_all()

    def ble_scanned(self, devs):
        with self.cond:
            self.ble_scans += 1
            self.last_ble = (int(time.time()), devs)
            self.cond.notify_all()

    def vnc_scanned(self, sources):
        with self.cond:
            self.vnc_scans += 1
            self.last_vnc = (int(time.time()), sources)
            self.cond.notify_all()

    def busy(self):
        svc = self.svc
        if svc.mon_running:
            return "monitor"
        return self.op or "none"

    def claim(self, op):
        """The CYD for op, or why not ("busy: ...")."""
        with self.lock:
            b = self.busy()
            if b != "none":
                return "busy: " + b
            self.op = op
        return None

    def borrow(self, op):
        """grove_wifi: op (firmware update, scan, monitor) runs over Grove: the Wi-Fi session gives way (Relink to
        grove) and this waits for the Grove one. None when op may go ahead, else why not. The op gives Grove back
        with svc.want_grove_for = None (also when it fails); the Grove session then goes back to Wi-Fi."""
        svc = self.svc
        if svc.cfg.get("setup") != "grove_wifi":
            return None
        with self.lock:
            svc.want_grove_for = op
        deadline = time.monotonic() + GROVE_WAIT_S
        while svc.live is None or svc.kind != "grove":
            if time.monotonic() > deadline:
                svc.want_grove_for = None
                return "the CYD did not link over Grove for the %s" % op
            time.sleep(0.05)
        return None

    def off_grove(self):
        """Inside a borrowed op's job: why not, if this session isn't the Grove one (a give-back raced the borrow)."""
        svc = self.svc
        if svc.cfg.get("setup") == "grove_wifi" and svc.kind != "grove":
            return "the Grove link went: try again"
        return None

    def check_join(self, timeout=20.0):
        """A switch to a Wi-Fi setup: over the live cable link the CYD gets the network with its radio on, then
        WIFI_GET until it reports it joined with an address (each a short job on the screen loop, which goes on
        meanwhile). None, or why not."""
        svc, cfg = self.svc, self.svc.cfg
        ssid = cfg.get("wifi_ssid")
        # A setup command wakes a sleeping cable session. Allow HELLO to finish before WIFI_SET.
        if svc.live is None and svc.status.get("state") == "asleep" and svc.kind in ("usb", "grove"):
            deadline = time.monotonic() + min(6.0, timeout)
            while svc.live is None and time.monotonic() < deadline:
                time.sleep(.1)
        if svc.live is None or svc.kind not in ("grove", "usb"):
            return "plug the CYD in by Grove or USB to give it the network first"
        if not ssid:
            return "set the Wi-Fi network first"
        if not supports(svc.info, "wifi_link"):
            return "firmware older than 0.8"
        why = self.claim("join")   # scan, monitor, firmware, bench, video wait for it
        if why:
            return why
        svc.joining = True
        try:
            r = self.run(lambda m: {"ok": True, "w": svc.wifi_sync(m, setup="wifi")}, 5.0)
            deadline = time.monotonic() + timeout
            restarting = False   # firmware 0.13: it restarts into its Wi-Fi memory profile and links again
            while r["ok"] or restarting:
                w = r.get("w")
                if w and w.get("restarting") and not restarting:
                    restarting, deadline = True, deadline + RESTART_S
                if w and w["state"] == "connected" and w["ip"] != "0.0.0.0" and w["ssid"] == ssid:
                    svc.remember(cyd_ip=w["ip"], cyd_name=w["name"])
                    return None
                if time.monotonic() >= deadline:
                    why = self.run(lambda m: {"ok": True, "why": svc.join_why(m)}, 5.0).get("why")
                    svc.wifi_net = None   # the setup's own wifi_tick turns the radio off again (grove, usb)
                    return "didn't join %s: %s" % (ssid, why or join_reason(None))
                time.sleep(0.5)
                r = self.run(lambda m: {"ok": True, "w": parse_wifi_info(m.link.request(WIFI_GET, b"", WIFI_INFO))},
                             5.0)
            return r["err"]
        finally:
            svc.joining, self.op = False, None

    # ---- commands ----
    def cmd_status(self, r):
        svc = self.svc
        st, info = svc.status, svc.info if svc.live is not None else None
        bat = battery()
        try:
            fps = float(st.get("fps") or 0) if info else 0.0
        except ValueError:
            fps = 0.0
        touch = {"x": st["touch_x"], "y": st["touch_y"], "down": bool(st.get("touch_down"))} if "touch_x" in st else None
        return {"ok": True, "version": VERSION, "state": st.get("state", ""), "link": svc.kind if info else "none",
                "port": (st.get("port") or None) if info else None, "fw": info["fw"] if info else None,
                "fw_bundled": bundled_version(FIRMWARE_DIR), "board": svc.cfg.get("board"),
                "screen": {"w": info["w"], "h": info["h"]} if info else None, "fps": fps, "mode": svc.cfg.get("mode"),
                "busy": self.busy(), "on_battery": bat[1] if bat else None, "touch": touch,
                "radio": bool(info) and supports(info, "radio"), "ble_scan": bool(info) and supports(info, "ble_scan"),
                "sd": svc.sd if info and supports(info, "sd") else None, "sd_blocked": svc.sd_blocked if info else None,
                "vnc": bool(info) and supports(info, "vnc"),
                "cast": self.cast_status() if info and supports(info, "vnc") else None,
                "firmware": dict(self.fw), **svc.summary()}

    def values(self):
        v = {k: self.svc.cfg.get(k) for k in SCHEMA}
        for k in SECRETS:
            v[k] = ""
        return v

    def cmd_settings(self, r):
        schema = {k: dict(s) for k, s in SCHEMA.items()}
        for k in SECRETS:
            schema[k]["set"] = bool(self.svc.cfg.get(k))
        return {"ok": True, "values": self.values(), "schema": schema}

    def cmd_set(self, r):
        k, v = r.get("key"), r.get("value")
        if not isinstance(k, str) or k not in SCHEMA:
            return _err("unknown setting")
        s = SCHEMA[k]
        if isinstance(v, int) and not isinstance(v, bool):
            v = str(v)   # "quality": 80 as well as "80"
        if not isinstance(v, str):
            return _err("%s: the value is a string" % k)
        if s["type"] == "choice" and v not in s["choices"]:
            return _err("%s: one of %s" % (k, ", ".join(s["choices"])))
        if s["type"] == "str" and (len(v.encode()) > s["max"] or v != v.strip() or
                                   any(ord(c) < 32 or ord(c) == 127 for c in v)):
            return _err("%s: up to %d bytes, no control characters, no spaces at the ends" % (k, s["max"]))
        top = self.svc.top
        if k == "mode" and v != "apps" and top and top.slot.alive():
            app = top.app()
            if app:
                return _err("Close %s on the CYD first" % app)
        if k in ("setup", "wifi_ssid", "wifi_pass") and self.busy() == "join":
            return _err("busy: join")
        if k in ("wifi_ssid", "wifi_pass") and self.svc.cfg.get("setup") == "wifi" and v != self.svc.cfg.get(k):
            return _err("plug the CYD in by Grove or USB to give it the new network")   # no cable to hand it over
        if k == "setup" and v in ("grove_wifi", "wifi") and self.svc.cfg.get("setup") in ("grove", "usb"):
            why = self.check_join()   # from a cable setup: only once the CYD is on the network
            if why:
                return _err(why)
        try:
            self.svc.cfg.save(**{k: v})
        except OSError as e:
            return _err("cannot save the settings: %s" % e)
        self.svc.cfg.mtime = None   # the screen loop rereads the file and applies it, as after the app's saves
        return {"ok": True, "values": self.values()}

    def cmd_scan(self, r):
        why = self.claim("scan")
        if why:
            return _err(why)
        svc = self.svc
        try:
            why = self.borrow("scan")
            if why:
                return _err(why)

            def ask(m):
                if self.off_grove():
                    return _err(self.off_grove())
                if not supports(svc.info, "scan"):
                    return _err("firmware older than 0.9")
                m.link.request(SCAN, struct.pack("<BH", SCAN_WIFI, SCAN_MS_PER_CHANNEL))
                return {"ok": True}
            with self.cond:
                seen = self.scans
            reply = self.run(ask, 5.0)
            if not reply["ok"]:
                return reply
            with self.cond:
                self.cond.wait_for(lambda: self.scans > seen, 8.0)
                if self.scans == seen:
                    return _err("no scan result within 8 s")
                at, nets = self.last_scan
            if nets is None:
                return _err("the CYD's scan failed")
            return {"ok": True, "at": at, "networks": sorted(nets, key=lambda n: -n["rssi"])}
        finally:
            self.op = svc.want_grove_for = None

    def cmd_ble_scan(self, r):
        """A Bluetooth LE scan by the board (CAPS ble_scan) for "seconds" (1-30, default 10): its devices, strongest
        first."""
        seconds = _arg(r, "seconds", int, 10, 1, 30)
        why = self.claim("ble-scan")
        if why:
            return _err(why)
        try:
            def ask(m):
                why = self.svc.ble_start(m, seconds)
                return _err(why) if why else {"ok": True}
            with self.cond:
                seen = self.ble_scans
            reply = self.run(ask, 5.0)
            if not reply["ok"]:
                return reply
            with self.cond:
                self.cond.wait_for(lambda: self.ble_scans > seen, seconds + 5.0)
                if self.ble_scans == seen:
                    return _err("no Bluetooth scan result within %d s" % (seconds + 5))
                at, devs = self.last_ble
            return {"ok": True, "at": at, "devices": devs}
        finally:
            self.op = None

    # ---- Cast (CAPS vnc); the password is passed to the board and nowhere else (never logged, saved or returned) ----
    def cast_status(self):
        svc = self.svc
        c = svc.cast or {"state": "idle", "why": "", "reason": "", "host": "", "port": 0, "name": "", "w": 0,
                         "h": 0, "saved_pw": False, "incoming": False}
        out = {k: c[k] for k in ("state", "why", "reason", "host", "port", "name", "w", "h", "saved_pw", "incoming")}
        out["saved"] = cydcast.load_saved(cydcast.CAST_PATH)
        listen = supports(svc.info, "vnc_listen")   # Accept casts: the switch (None: the board can't) and the list
        out["accept"] = svc.cfg.on("cast_accept") if listen else None
        out["listening"] = bool(c.get("listening")) if listen else False   # the board's own: Wi-Fi, asleep, memory
        out["allowed"] = list(svc.allowed or []) if listen else []
        out["needs_password"] = bool(c.get("needs_password"))   # asking for an incoming cast's VNC password (1.2.2)
        return out

    def _cast(self, op, **kw):
        svc = self.svc
        return self.run(lambda m: _cast_reply(svc.cast_op(m, op, **kw)), 5.0)

    def cmd_cast_scan(self, r):
        """The board looks for VNC servers (mDNS) for "seconds" (1-10, default 3): the sources it found, the saved
        ones and its network (no scan while it isn't joined: no sources)."""
        seconds = _arg(r, "seconds", int, 3, 1, 10)
        svc = self.svc
        with self.cond:
            seen = self.vnc_scans

        def ask(m):
            if not supports(svc.info, "vnc"):
                return _err(NO_CAST)
            w = parse_wifi_info(m.link.request(WIFI_GET, b"", WIFI_INFO))
            net = {"state": w["state"], "ssid": w["ssid"], "ip": w["ip"], "radio": svc.cfg.on("wifi_radio")}
            joined = w["state"] == "connected"
            why = svc.cast_op(m, "scan", seconds=seconds) if joined else None
            return _err(why) if why else {"ok": True, "network": net, "scan": joined}
        reply = self.run(ask, 5.0)
        if not reply["ok"]:
            return reply
        at, sources = int(time.time()), []
        if reply["scan"]:
            with self.cond:
                self.cond.wait_for(lambda: self.vnc_scans > seen, seconds + 5.0)
                if self.vnc_scans == seen:
                    return _err("no Cast scan result within %d s" % (seconds + 5))
                at, sources = self.last_vnc
        return {"ok": True, "at": at, "sources": sources, "saved": cydcast.load_saved(cydcast.CAST_PATH),
                "network": reply["network"]}

    def cmd_cast_start(self, r):
        """A cast of "host" ("port", default 5900; "password", optional; "save": the board keeps that password)."""
        host, password = r.get("host"), r.get("password", "")
        port, save = _arg(r, "port", int, 5900, 1, 65535), _arg(r, "save", bool, False)
        if not isinstance(host, str) or not cydcast.HOST.fullmatch(host):
            return _err("host: a host name or address (letters, digits, dots and dashes)")
        if not isinstance(password, str):
            return _err("password: text")
        try:
            cydcast.check_password(password)
        except ValueError as e:
            return _err(str(e))
        return self._cast("start", host=host, port=port, password=password, save=save)

    def cmd_cast_stop(self, r):
        return self._cast("stop")

    def cmd_cast_accept(self, r):
        """Accept casts on or off ("on"): the setting cast_accept; the screen loop sends it to the board."""
        on = _arg(r, "on", bool)
        if self.svc.info is None:
            return _err(NO_BOARD)
        if not supports(self.svc.info, "vnc_listen"):
            return _err("this board can't accept casts" if supports(self.svc.info, "vnc") else NO_CAST)
        try:
            self.svc.cfg.save(cast_accept="on" if on else "off")
        except OSError as e:
            return _err("cannot save the settings: %s" % e)
        self.svc.cfg.mtime = None
        return {"ok": True, "accept": on}

    def cmd_cast_approve(self, r):
        """The answer to an incoming cast asking ("answer": deny, once or always), as on the board's prompt; for one
        asking for its VNC password: "password" (optional: else what was typed on the board's prompt) and "save" (the
        board keeps it, with always). The password is passed on, never logged or kept here."""
        answer, password = r.get("answer"), r.get("password", "")
        save = _arg(r, "save", bool, False)
        if answer not in cydcast.APPROVE:
            return _err("answer: deny, once or always")
        if not isinstance(password, str):
            return _err("password: text")
        try:
            cydcast.check_password(password)
        except ValueError as e:
            return _err(str(e))
        return self._cast("approve", answer=answer, password=password, save=save)

    def cmd_cast_forget(self, r):
        """Forgets a device allowed always ("addr" and "name" as status.cast.allowed has them), or all ("all": true)."""
        if _arg(r, "all", bool, False):
            device = None
        else:
            device = {"addr": r.get("addr"), "name": r.get("name")}
            if not all(isinstance(v, str) and len(v) <= 63 for v in device.values()):
                return _err("addr and name: the device as status.cast.allowed lists it, or all: true")
        reply = self._cast("forget", device=device)
        return dict(reply, allowed=list(self.svc.allowed or [])) if reply["ok"] else reply

    def cmd_cast_resume(self, r):
        return self._cast("resume")

    def cmd_sd(self, r):
        """The board's microSD card (CAPS sd), probed again: {state, fs, size, free, error}."""
        svc = self.svc

        def ask(m):
            if not supports(svc.info, "sd"):
                return _err("this board has no microSD card slot")
            seen, deadline = svc.sd_seen, time.monotonic() + 2.0
            m.link.send(SD_GET)
            while svc.sd_seen == seen and time.monotonic() < deadline:
                m.link.pump(0.05)
            return {"ok": True, "sd": svc.sd} if svc.sd_seen != seen else _err("the board did not answer SD_GET")
        return self.run(ask, 5.0)

    def cmd_monitor(self, r):
        hop = _arg(r, "hop", bool, "channel" not in r)
        channel = 0 if hop else _arg(r, "channel", int, None, 1, 13)
        seconds = _arg(r, "seconds", float, 60, 10, 3600)
        full = _arg(r, "full", bool, False)
        svc = self.svc
        if self.busy() != "none":
            return _err("busy: " + self.busy())

        def start(m):
            if self.off_grove():
                return _err(self.off_grove())
            store = svc.kind == "wifi" and svc.cfg.get("setup") == "wifi"   # monitor_tick stores it on the CYD
            if svc.kind == "wifi" and not store:
                return _err("the CYD is linked over Wi-Fi: monitor mode needs a cable link")
            if not supports(svc.info, "monitor"):
                return _err("firmware older than 0.10")
            if store and not supports(svc.info, "store"):
                return _err("firmware older than 0.12: monitor over Wi-Fi needs it")
            if svc.mon_running or self.op:
                return _err("busy: " + self.busy())
            svc.mon_req = {"hop": hop, "channel": channel, "seconds": seconds, "full": full}
            svc.mon_running = True   # busy at once; monitor_tick starts it on this pass
            return {"ok": True}
        why = self.borrow("monitor")
        if why:
            return _err(why)
        reply = self.run(start, 5.0)
        if not reply["ok"]:
            svc.want_grove_for = None
        return reply

    def cmd_monitor_stop(self, r):
        st = self.svc.mon_store
        if st:
            return _err("the CYD is off the network until %s: it can't be reached (a touch on its screen stops it)" %
                        time.strftime("%H:%M:%S", time.localtime(st["back_at"])))
        if self.svc.mon_running:
            self.svc.mon_stop = True
        return {"ok": True}

    def cmd_monitor_state(self, r):
        try:
            with open(MONITOR_PATH) as f:
                state = json.load(f)
        except (OSError, ValueError):
            state = {}
        state = state if isinstance(state, dict) else {}
        state.setdefault("running", False)
        state["running"] = state["running"] and self.svc.mon_running   # a file left by a service that stopped
        if state.get("state") == "stored" and not self.svc.mon_store:
            state.update(state="lost", msg="the service restarted while the CYD had it")
        return dict(state, ok=True)

    def capture(self, r):
        name = r.get("name")
        if not isinstance(name, str) or not CAPTURE_NAME.fullmatch(name):
            raise BadArg("name: cyd-YYYYMMDD-HHMMSS.pcap")
        return os.path.join(CAPTURES_DIR, name)

    def cmd_captures(self, r):
        files = []
        try:
            names = os.listdir(CAPTURES_DIR)
        except OSError:
            names = []
        for n in names:
            if CAPTURE_NAME.fullmatch(n):
                try:
                    st = os.stat(os.path.join(CAPTURES_DIR, n))
                except OSError:
                    continue
                files.append({"name": n, "size": st.st_size, "mtime": int(st.st_mtime)})
        files.sort(key=lambda f: (f["mtime"], f["name"]), reverse=True)
        return {"ok": True, "files": files}

    def cmd_capture_read(self, r):
        path = self.capture(r)
        offset = _arg(r, "offset", int, 0, 0, 1 << 40)
        n = _arg(r, "len", int, 65536, 1, 65536)
        try:
            with open(path, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                f.seek(offset)
                data = f.read(n)
        except FileNotFoundError:
            return _err("no such capture")
        except OSError as e:
            return _err("cannot read it: %s" % e)
        return {"ok": True, "data": base64.b64encode(data).decode(), "eof": offset + len(data) >= size, "size": size}

    def cmd_capture_delete(self, r):
        path = self.capture(r)
        if self.svc.mon_running and self.svc.mon_file == path:
            return _err("busy: it is being captured")
        try:
            os.remove(path)
        except FileNotFoundError:
            return _err("no such capture")
        except OSError as e:
            return _err("cannot delete it: %s" % e)
        return {"ok": True}

    def fw_why(self, force):
        """(why the bundled firmware can't go on the CYD now or None, bundled version, board)."""
        svc = self.svc
        info = svc.info if svc.live is not None else None
        board = board_for(svc.cfg.get("board"), info["panel"] if info else None, info)
        version = bundled_version(FIRMWARE_DIR, board)
        bat = battery()
        if not version:
            why = "no firmware in this package"
        elif not info:
            why = "no CYD link"
        elif svc.kind == "wifi" and svc.cfg.get("setup") != "grove_wifi":   # grove_wifi borrows Grove for it
            why = "the CYD is linked over Wi-Fi: updates need a cable"
        elif svc.kind == "grove" and svc.cfg.get("setup") in P4_SETUPS:
            why = "P4 updates require USB"
        elif not supports(info, "ota"):
            why = "the CYD runs firmware %s, too old to update over its link: use the CYD+ app" % info["fw"]
        elif sd_ota_why(info):
            why = sd_ota_why(info)
        elif bat and bat[1]:
            why = "the CardputerZero is on battery: plug its charger in first"
        elif self.busy() != "none":
            why = "busy: " + self.busy()
        elif info["fw"] == version and not force:
            why = "firmware %s%s" % (version, FW_CURRENT)
        else:
            why = None
        return why, version, board

    def cmd_firmware(self, r):
        why, version, board = self.fw_why(False)
        info = self.svc.info if self.svc.live is not None else None
        out = {"ok": True, "fw": info["fw"] if info else None, "fw_bundled": version, "board": board,
               "can_update": why is None}
        if why:
            out["why"] = why
        return out

    def cmd_firmware_update(self, r):
        force = _arg(r, "force", bool, False)
        why, version, board = self.fw_why(force)
        if why:
            return _err(why)
        try:
            with open(os.path.join(FIRMWARE_DIR, board, "firmware.bin"), "rb") as f:
                image = f.read()
        except OSError as e:
            return _err("no firmware for %s: %s" % (board, e))
        why = self.claim("firmware")
        if why:
            return _err(why)
        self.fw = {"state": "running", "pct": 0, "msg": "starting"}

        def failed(text):
            self.fw = {"state": "error", "pct": self.fw["pct"], "msg": text}
            self.op = self.svc.want_grove_for = None

        why = self.borrow("firmware update")
        if why:
            failed(why)
            return _err(why)

        def flash(m):
            why = self.off_grove()
            if why:
                failed(why)
                return _err(why)
            try:
                ota(m.link, image, progress=lambda p: self.fw.update(pct=p, msg="sending firmware %s" % version))
                self.fw = {"state": "done", "pct": 100, "msg": "firmware %s sent: the CYD restarts into it" % version}
                m.reset = True
                return {"ok": True}
            except LinkError as e:
                failed(str(e))
                raise
            finally:
                self.op = self.svc.want_grove_for = None
        reply = self.run(flash, 0, failed)
        if not reply["ok"]:
            failed(reply["err"])
        return reply

    def cmd_bench(self, r):
        secs = _arg(r, "seconds", float, 3, 1, 10)
        why = self.claim("bench")
        if why:
            return _err(why)
        svc = self.svc

        def go(m):
            t = []
            for _ in range(3):
                t0 = time.monotonic()
                m.link.request(PING, b"", PONG, 0.5)
                t.append(time.monotonic() - t0)
            res = m.bench(secs)
            m.reset = True   # draw the screen again from scratch
            return {"ok": True, "link": svc.kind, "codec": m.codec, "secs": round(res["secs"], 2),
                    "fps": round(res["fps"], 1), "kbits": round(res["bytes"] * 8 / 1000 / res["secs"]),
                    "ping_ms": round(1000 * sum(t) / len(t), 1), "errors": res["errors"]}
        try:
            return self.run(go, secs + 10)
        finally:
            self.op = None

    # ---- video test (cydvideo.py) ----
    def video_close(self, why=None, m=None):
        """Ends the video: ffmpeg and yt-dlp killed, the result kept for video-state, the mirror back on its own
        source (m, on the screen loop). why: it ended in an error."""
        self.reconnect = None
        v = self.vsrc
        if v is None:
            return
        state, msg = v.state, v.msg
        stats = dict(v.stats(), **self._mirror_video())
        if why:
            state, msg = "error", why
        elif state in ("playing", "idle"):
            state = "idle"
        self.video.update(stats, state=state, msg=msg)
        if state == "error":   # 0.15.10: a failed link (yt-dlp, ffmpeg) is in the log too, not only video-state
            log.warning("video ended: %s", msg or "error")
        self.vsrc, self.vstop = None, False
        # Detach before close changes the state to idle, so tick cannot overwrite a link error.
        v.close()
        if m is not None:
            self.svc.apply_mode(m, self.svc.mode)   # the framebuffer (or the mode's own picture) again, sent whole
        if self.op == "video":
            self.op = None

    def _mirror_video(self):
        m = self.svc.live
        return m.video_stats() if m is not None and getattr(m, "vid", None) is not None else {}

    def cmd_video(self, r):
        source, sink = r.get("source"), r.get("sink") or None
        if not isinstance(source, str) or sink is not None and not isinstance(sink, str):
            return _err("source: pattern, file:<name> or url:<link>; sink: an audio output name")
        seconds = _arg(r, "seconds", int, 0, 0, 3600)
        quality = _arg(r, "quality", int, 50, 30, 95)   # the JPEG quality of every frame (4:2:0)
        picture = r.get("picture", "half")
        if picture not in ("half", "full"):
            return _err("picture: half or full")
        if sink is not None and sink not in audio_sinks()["sinks"]:
            return _err("no such sound output: %s" % sink)
        svc = self.svc
        why = svc.video_top_why() or video_why(source) or self.claim("video")
        if why:
            return _err(why)

        def start(m):
            if self.op != "video":   # the request timed out and gave the CYD up: a late job plays nothing
                return _err("cancelled")
            # half: half the width and height, each pixel drawn 2x2 by the CYD (VIEW zoom, firmware 0.7.2); older: full
            half = picture == "half" and supports(svc.info, "zoom")
            w, h = svc.info["w"], svc.info["bar_y"]
            try:
                stream = getattr(m, "stream", None)
                fps = p4stream.rate(svc.cfg.get("p4_fps")) if stream else 30
                if stream and getattr(stream, "transport", None) == "p4_uart" and svc.cfg.get("p4_stream") == "auto":
                    fps = min(20, fps)
                direct = adaptive = None
                if stream and not half and (w,h) == (800,480) and m.codec in ("auto", "jpeg"):
                    mode = svc.cfg.get("p4_stream")
                    if mode in p4stream.SIZES:
                        direct = mode
                        w,h = p4stream.SIZES[mode]
                    elif mode == "auto":
                        try:
                            adaptive = p4stream.AdaptiveVideo(fps)
                            direct = "auto"
                        except (OSError, AttributeError):
                            log.warning("FFmpeg scaler unavailable, using full-size player")
                v = start_video(source, w // 2 if half else w, h // 2 if half else h, sink,
                                seconds=seconds, fps=fps, adaptive=adaptive,
                                pattern_size=(800, 480) if direct else None)
                v.direct_mode = direct
                if source == "pattern" and stream:
                    v.pattern_hud = p4stream.PatternHUD()
                if stream:
                    stream.fps = fps
            except ValueError as e:
                return _err(str(e))
            if self.vsrc is not None:   # never leave a second ffmpeg behind
                self.vsrc.close()
            self.vsrc, self.vstop = v, False
            self.video = {"state": "playing", "source": source, "msg": "", "fps": 0.0, "dropped": 0, "frames": 0}
            m.set_source(v, quality, half)   # the CYD's picture area, whole
            return {"ok": True}
        reply = self.run(start, 5.0)
        if not reply["ok"] and self.vsrc is None:
            self.op = None
        return reply

    def cmd_video_stop(self, r):
        self.vstop = self.vsrc is not None
        return {"ok": True}

    def cmd_video_state(self, r):
        v = self.vsrc
        st = dict(self.video)
        if v is not None:
            st.update(v.stats(), state=v.state, msg=v.msg, paused=v.paused, muted=v.muted, volume=v.volume,
                      position_s=round(v.position_s(), 1), length_s=v.length_s, sound=bool(v.sound), **self._mirror_video())
        if self.reconnect:
            st.update(msg="Reconnecting to P4", reconnecting=True)
        st["errors"] = getattr(self.svc.live, "recoveries", 0)
        ff, yt = video_why("pattern"), video_why("url:")
        st["sources"] = {"pattern": {"ok": not ff}, "file": {"ok": not ff}, "url": {"ok": not (ff or yt)}}
        for k, why in (("pattern", ff), ("file", ff), ("url", ff or yt)):
            if why:
                st["sources"][k]["why"] = why
        return dict(st, ok=True)

    def _video_control(self, r, sound):
        """(the VideoSource, None) or (None, the error reply); sound: the control needs a sound output."""
        v = self.vsrc
        if v is None or v.state != "playing":
            return None, _err("no video playing")
        if sound and not v.sound:
            return None, _err("no sound output for this video")
        return v, None

    def cmd_video_pause(self, r):
        v, e = self._video_control(r, False)
        if e:
            return e
        v.pause(r["paused"] if isinstance(r.get("paused"), bool) else not v.paused)
        return {"ok": True, "paused": v.paused}

    def cmd_video_mute(self, r):
        v, e = self._video_control(r, True)
        if e:
            return e
        v.set_mute(r["muted"] if isinstance(r.get("muted"), bool) else not v.muted)
        return {"ok": True, "muted": v.muted}

    def cmd_video_volume(self, r):
        v, e = self._video_control(r, True)
        if e:
            return e
        if r.get("step") in (-1, 1):
            v.set_volume(v.volume + 10 * r["step"])
        elif isinstance(r.get("percent"), int) and not isinstance(r["percent"], bool):
            v.set_volume(r["percent"])
        else:
            return _err("step: -1 or 1; percent: 0-150")
        return {"ok": True, "volume": v.volume}

    def cmd_videos(self, r):
        try:
            names = os.listdir(cydvideo.VIDEOS)
        except OSError:
            names = []
        return {"ok": True, "files": sorted(n for n in names if cydvideo.NAME_RE.fullmatch(n) and not n.startswith(".")
                                            and os.path.isfile(os.path.join(cydvideo.VIDEOS, n)))}

    # ---- Screens (mode Apps): cp0's CYD app and jbweb's CYD page ----
    def _apps(self):
        top = self.svc.top
        return top if top and top.wanted and top.slot.alive() else None

    def cmd_screens(self, r):
        return dict(cydtop.screens(self.svc.top, self.svc.cfg.get("mode") == "apps"), ok=True)

    def cmd_screens_keyboard(self, r):
        to, top = r.get("to"), self.svc.top
        if to not in ("cp0", "cyd", "toggle"):
            return _err("to: cp0, cyd or toggle")
        if to == "toggle":
            to = "cp0" if top and top.keys.holder == "cyd" else "cyd"
        if to == "cyd" and not self._apps():   # back to cp0 always works (the slot may have ended)
            return _err("Apps mode isn't on")
        if to == "cyd" and top.lost:
            return _err("The CYD isn't connected")
        if not top:
            return {"ok": True, "keyboard": "cp0"}
        top.keys.give(to)
        return {"ok": True, "keyboard": top.keys.holder}

    def _top_do(self, fn):
        top = self._apps()
        why = fn(top) if top else "Apps mode isn't on"
        return _err(why) if why else {"ok": True}

    def cmd_screens_close(self, r):   # closes off this thread (up to 3 s): jbweb's client waits 2 s
        which = r.get("which")
        if which not in ("cp0", "cyd", "both"):
            return _err("which: cp0, cyd or both")
        def go(top):
            why = top.close(which)
            return None if why == cydtop.CAST_STOPPED else why   # the chord's label; here it is success
        return self._top_do(go)

    def cmd_screens_open(self, r):
        id_ = r.get("id")
        if not isinstance(id_, str) or not re.fullmatch(r"[\w.+-]{1,63}", id_):
            return _err("id: an app's id")
        return self._top_do(lambda top: top.open(id_))

    def cmd_screens_move_up(self, r):
        return self._top_do(lambda top: top.move_up())

    def cmd_frame(self, r):
        """jbweb's mirror: the picture last sent to the CYD, whatever the mode: w, h, seq and z (base64 of zlib'd
        RGB565 LE, rows of w pixels); {"same": true} when it is still the one numbered since."""
        m = self.svc.live
        cur = getattr(m, "shown", None) if m else None
        if cur is None:
            return _err("no CYD picture yet" if m else "no CYD link")
        if r.get("since") == m.frames:
            return {"ok": True, "same": True}
        return {"ok": True, "w": m.vw, "h": m.vh, "seq": m.frames,
                "z": base64.b64encode(zlib.compress(cur, 1)).decode()}

    def cmd_touch(self, r):
        """jbweb's mirror: a touch on the picture (its pixels), handled as the CYD's own touchscreen would be."""
        m = self.svc.live
        if m is None or m.info is None:
            return _err("no CYD link")
        try:
            x, y = _arg(r, "x", int, lo=0, hi=m.vw - 1), _arg(r, "y", int, lo=0, hi=m.vh - 1)
            down = _arg(r, "down", bool)
        except BadArg as e:
            return _err(str(e))
        self.svc.on_touch(*m.source_to_screen(x, y), down)
        return {"ok": True}

    def cmd_top_key(self, r):   # jbweb's screen mirror: a key to the CYD's top screen
        try:
            code, value = _arg(r, "code", int, lo=1, hi=0x2ff), _arg(r, "value", int, lo=0, hi=2)
        except BadArg as e:
            return _err(str(e))
        return self._top_do(lambda top: top.slot.key(code, value))

    def cmd_sinks(self, r):
        return dict(audio_sinks(), ok=True)

    def cmd_jp1(self, r):
        def ask(m):
            if not supports(m.info, "io"):
                return _err("JP1 inputs unavailable")
            return {"ok": True, "inputs": read_jp1(m.link)}
        return self.run(ask, 5.0)

    def cmd_diag(self, r):
        def ask(m):
            if not supports(self.svc.info, "diag"):
                return _err("firmware older than 0.12.1")
            try:
                return {"ok": True, "diag": parse_diag(m.link.request(DIAG, b"", DIAG_R))}
            except ValueError as e:
                return _err(str(e))
        return self.run(ask, 5.0)

    COMMANDS = {"jp1": cmd_jp1, "status": cmd_status, "settings": cmd_settings, "set": cmd_set, "scan": cmd_scan,
                "ble-scan": cmd_ble_scan, "sd": cmd_sd,
                "cast-scan": cmd_cast_scan, "cast-start": cmd_cast_start, "cast-stop": cmd_cast_stop,
                "cast-resume": cmd_cast_resume, "cast-accept": cmd_cast_accept, "cast-approve": cmd_cast_approve,
                "cast-forget": cmd_cast_forget,
                "monitor": cmd_monitor, "monitor-stop": cmd_monitor_stop, "monitor-state": cmd_monitor_state,
                "captures": cmd_captures, "capture-read": cmd_capture_read, "capture-delete": cmd_capture_delete,
                "firmware": cmd_firmware, "firmware-update": cmd_firmware_update, "bench": cmd_bench,
                "video": cmd_video, "video-stop": cmd_video_stop, "video-state": cmd_video_state, "sinks": cmd_sinks,
                "video-pause": cmd_video_pause, "video-mute": cmd_video_mute, "video-volume": cmd_video_volume,
                "videos": cmd_videos,
                "screens": cmd_screens, "screens-keyboard": cmd_screens_keyboard, "screens-close": cmd_screens_close,
                "screens-open": cmd_screens_open, "screens-move-up": cmd_screens_move_up, "top-key": cmd_top_key,
                "frame": cmd_frame, "touch": cmd_touch,
                "diag": cmd_diag}
    # reads: they keep the CYD awake only with "use": true (the CYD page, the mirror); every other command does
    READS = frozenset(("status", "settings", "screens", "frame", "diag", "sd", "video-state", "sinks", "videos", "captures",
                       "monitor-state", "firmware"))


OTA_BEGIN, OTA_DATA, OTA_END = 0x0A, 0x0B, 0x0C
VIEW = 0x0D   # firmware 0.7.1: u16 source height stretched to the whole picture area (0 = 1:1)


def ota(link, image, chunk=4096, progress=None):
    """Firmware update over the link (CYD firmware 0.6+): the image goes to the CYD's other app slot in chunks,
    each acknowledged once written; the CYD checks size and MD5 before switching slots, then restarts.
    progress(percent), if given, after each chunk."""
    import hashlib
    t0 = time.monotonic()
    link.request(OTA_BEGIN, struct.pack("<I", len(image)) + hashlib.md5(image).hexdigest().encode(), timeout=30)   # P4 before 1.1.5 erases the whole image first
    for off in range(0, len(image), chunk):
        for attempt in range(3):
            try:
                link.request(OTA_DATA, struct.pack("<I", off) + image[off:off + chunk], timeout=3)
                break
            except Nak:
                raise
            except LinkError:
                if attempt == 2:
                    raise
        if off // chunk % 16 == 0:
            log.info("firmware: %d%%", 100 * off // len(image))
        if progress:
            progress(min(99, 100 * (off + chunk) // len(image)))
    link.request(OTA_END, b"", timeout=10)
    log.info("firmware sent and checked: %d KB in %.1f s; the CYD restarts into it", len(image) // 1024,
             time.monotonic() - t0)


SLEEP = 0x09
CYD_WAKE_TOUCH, CYD_WAKE_LINK, CYD_WAKE_KEEP_WIFI = 1, 2, 4   # KEEP_WIFI: the P4 board 1.2.2 (Accept casts asleep)

# ---- the firmware that ships in the package ----
FIRMWARE_DIR = os.environ.get("CYDSCREEN_FIRMWARE", "/usr/share/cydscreen/firmware")   # <board>/{firmware,...}.bin
BOARDS = ("cyd2usb", "cyd2usb-ili", "cyd", "p4")   # PlatformIO envs: ST7789 2-USB, ILI9341 2-USB, original; the ESP32-P4 board
FLASH_PARTS = ((0x1000, "bootloader.bin"), (0x8000, "partitions.bin"), (0xE000, "boot_app0.bin"), (0x10000, "firmware.bin"))
# The ESP32-P4 board (ESP-IDF build, hardware/jc4880p443/firmware): its own chip, layout and version numbers
P4_FLASH_PARTS = ((0x2000, "bootloader.bin"), (0x8000, "partition-table.bin"), (0xF000, "ota_data_initial.bin"),
                  (0x20000, "firmware.bin"))
BOARD_FLASH = {"p4": ("esp32p4", P4_FLASH_PARTS)}   # else ("esp32", FLASH_PARTS)
P4_JTAG_IDS = ("303a:1001",)   # a blank P4 board: only its built-in USB-Serial/JTAG answers, for esptool


def bundled_version(fw_dir=FIRMWARE_DIR, board=None):
    """The firmware version shipped in the package (FW_VERSION of the build), or None. A board with its own firmware
    line (BOARD_FLASH: the P4 board) has its own <board>/VERSION; the CYDs share the top one."""
    if board in BOARD_FLASH:
        return _read(os.path.join(fw_dir, board, "VERSION"))
    return _read(os.path.join(fw_dir, "VERSION"))


def board_for(setting, panel, info=None):
    """The firmware to use: the board setting, else the board a CAPS device names (the P4 board), else by the panel
    the CYD reports (ILI9341: the original CYD)."""
    if setting in BOARDS:
        return setting
    caps = (info or {}).get("caps")
    if caps and caps.get("board") in BOARDS:
        return caps["board"]
    return "cyd2usb" if panel == "ST7789" else "cyd"


def cyd_ports(cfg, port=None):
    """Where to look for the CYD, as the service would: USB first, then Grove (set up for the UART, and powered when
    the setup says Grove powers the CYD: the service switched that off when it stopped)."""
    if port:
        return [port]
    ports = [p for p, _ in usb_ports()]
    if cfg.get("setup") != "usb":
        try:
            led("grove_fun", 0)
            if cfg.get("setup") in GROVE_SETUPS and not led_on(led("grove_5v_out", 1)):
                time.sleep(0.8)   # the CYD boots
        except OSError:
            pass
        ports.append(GROVE_PORT)
    return ports


BENCH_RUNS = (("Lossless", "zlib", 80), ("JPEG q60", "jpeg", 60), ("JPEG q80", "jpeg", 80))


def bench_all(cfg, port=None, secs=3.0, source=None, out=print, save=os.path.join(_xdg("XDG_CACHE_HOME", "~/.cache"),
                                                                                    "bench.txt")):
    """The benchmark the CYD+ app runs: whole screens for secs seconds per encoding, over the link the CYD
    answers on. One line per run ("BENCH name fps KB/s"), saved to save. The service must be stopped."""
    source = source or Framebuffer(None)
    for p in cyd_ports(cfg, port):
        try:
            s = Serial(p)
        except OSError:
            continue
        try:
            link = Link(s)
            usb = "ttyUSB" in os.path.realpath(p) or "ttyACM" in os.path.realpath(p)
            info, baud = handshake(link, USB_TOP_BAUD if usb else (
                PL011_TOP_BAUD if "ttyAMA" in os.path.realpath(p) else GROVE_TOP_BAUD), first_wait=3.0)
        except LinkError:
            s.close()
            continue
        lines = ["%s %s at %.1f Mbaud, firmware %s" % ("USB" if usb else "Grove", p, baud / 1e6, info["fw"])]
        if usb and use_bulk(info):
            try:
                link, info = bulk_link(link, info=info)
            except (OSError, LinkError) as e:
                out("USB bulk not used: %s" % e)
            else:
                cdc, s = s, link.port
                cdc.close()
                lines = ["USB bulk (%s), firmware %s" % (p, info["fw"])]
        out(lines[0])
        try:
            for name, codec, q in BENCH_RUNS:
                m = Mirror(link, source, info, follow_backlight=False, status=False, codec=codec, quality=q,
                           window=picture_window(info, "usb" if usb else "grove"))
                m.limit = min(m.limit, picture_limit(info, "usb" if usb else "grove"))
                if codec == "jpeg" and not m.jpeg:
                    continue   # no JPEG encoder here (python3-pil missing) or firmware before 0.3
                r = m.bench(secs)
                lines.append("BENCH %s %.1f fps %.0f KB/s %d errors" % (name, r["fps"], r["kbs"], r["errors"]))
                out(lines[-1])
        except LinkError as e:
            out("FAIL %s" % e)
            return 1
        finally:
            s.close()
        try:
            os.makedirs(os.path.dirname(save), exist_ok=True)
            with open(save, "w") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M ") + "\n".join(lines) + "\n")
        except OSError:
            pass
        out("OK benchmark done")
        return 0
    out("FAIL no CYD answered")
    return 1


def scan_wifi(cfg, port=None, out=print, timeout=10.0):
    """One Wi-Fi scan by the CYD (firmware 0.9+) over the link it answers on: "WIFI bssid rssi channel auth ssid" per
    network, strongest first, then "OK n networks". The service must be stopped."""
    for p in cyd_ports(cfg, port):
        try:
            s = Serial(p)
        except OSError:
            continue
        got = []
        try:
            link = Link(s, on_scan=lambda what, nets: got.append(nets))
            usb = "ttyUSB" in os.path.realpath(p) or "ttyACM" in os.path.realpath(p)
            info, _ = handshake(link, USB_TOP_BAUD if usb else GROVE_TOP_BAUD, first_wait=3.0)
        except LinkError:
            s.close()
            continue
        try:
            if not supports(info, "scan"):
                out("FAIL the CYD runs firmware %s: scans need 0.9" % info["fw"])
                return 1
            link.request(SCAN, struct.pack("<BH", SCAN_WIFI, SCAN_MS_PER_CHANNEL))
            deadline = time.monotonic() + timeout
            while not got and time.monotonic() < deadline:
                link.pump(0.1)
            if not got:
                out("FAIL no scan result within %d s" % timeout)
                return 1
        except LinkError as e:
            out("FAIL %s" % e)
            return 1
        finally:
            s.close()
        nets = sorted(got[0], key=lambda n: -n["rssi"])
        for n in nets:
            out("WIFI %(bssid)s %(rssi)d %(channel)d %(auth)s %(ssid)s" % n)
        out("OK %d networks" % len(nets))
        return 0
    out("FAIL no CYD answered")
    return 1


def scan_ble(cfg, port=None, seconds=10, out=print):
    """One Bluetooth LE scan by the board (CAPS ble_scan, the P4) over the link it answers on: "BLE mac rssi company
    name" per device (ble_line), strongest first, then "OK n devices". The service must be stopped."""
    seconds = max(1, min(30, seconds))
    for p in cyd_ports(cfg, port):
        try:
            s = Serial(p)
        except OSError:
            continue
        got = []
        try:
            link = Link(s, on_ble=got.append)
            usb = "ttyUSB" in os.path.realpath(p) or "ttyACM" in os.path.realpath(p)
            info, _ = handshake(link, USB_TOP_BAUD if usb else GROVE_TOP_BAUD, first_wait=3.0)
        except LinkError:
            s.close()
            continue
        try:
            if not supports(info, "ble_scan"):
                out("FAIL this board (firmware %s) has no Bluetooth scan" % info["fw"])
                return 1
            try:
                link.request(BLE_SCAN, struct.pack("<H", seconds))
            except Nak:
                out("FAIL Bluetooth is off or a scan is already running")
                return 1
            deadline = time.monotonic() + seconds + 5
            while not got and time.monotonic() < deadline:
                link.pump(0.1)
            if not got:
                out("FAIL no scan result within %d s" % (seconds + 5))
                return 1
        except LinkError as e:
            out("FAIL %s" % e)
            return 1
        finally:
            s.close()
        devs = sorted(got[0], key=lambda d: -d["rssi"])
        for d in devs:
            out(ble_line(d))
        out("OK %d devices" % len(devs))
        return 0
    out("FAIL no CYD answered")
    return 1


def diag_cli(cfg, port=None, out=print, sock=None):
    """--diag: the CYD's diagnostics (firmware 0.12.1+), one "key value" line each, then "OK". From the running service
    (its control socket, the live link), else over the link the CYD answers on."""
    sock = sock or APP_SOCK
    r = None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(8.0)
            c.connect(sock)
            c.sendall(b'{"cmd": "diag"}\n')
            r = json.loads(c.makefile("rb").readline())
    except (OSError, ValueError, AttributeError):   # no service (or no AF_UNIX): ask the CYD ourselves
        pass
    if r is not None:
        if not r.get("ok"):
            out("FAIL %s" % r.get("err"))
            return 1
        d = r["diag"]
    else:
        d = None
        for p in cyd_ports(cfg, port):
            try:
                s = Serial(p)
            except OSError:
                continue
            try:
                link = Link(s)
                usb = "ttyUSB" in os.path.realpath(p) or "ttyACM" in os.path.realpath(p)
                info, _ = handshake(link, USB_TOP_BAUD if usb else GROVE_TOP_BAUD, first_wait=3.0)
            except LinkError:
                s.close()
                continue
            try:
                if not supports(info, "diag"):
                    out("FAIL the CYD runs firmware %s: diagnostics need 0.12.1" % info["fw"])
                    return 1
                d = parse_diag(link.request(DIAG, b"", DIAG_R))
            except (LinkError, ValueError) as e:
                out("FAIL %s" % e)
                return 1
            finally:
                s.close()
            break
        if d is None:
            out("FAIL no CYD answered")
            return 1
    for k, v in d.items():
        out("%s %s" % (k, v))
    c = d.get("crash")
    if c and c.get("backtrace"):   # on the PC: .\apps\cydscreen\cyd.ps1 crash <env> <these>
        out("ADDRS %s %s" % (c["pc"], " ".join(c["backtrace"])))
    out("OK " + diag_line(d))
    return 0


def sd_cli(out=print, sock=None):
    """--sd-info: the board's microSD card from the running service (its control socket), "SD ..." then "OK"."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(8.0)
            c.connect(sock or APP_SOCK)
            c.sendall(b'{"cmd": "sd"}\n')
            r = json.loads(c.makefile("rb").readline())
    except (OSError, ValueError, AttributeError) as e:
        out("FAIL the cydscreen service did not answer: %s" % e)
        return 1
    if not r.get("ok"):
        out("FAIL %s" % r.get("err"))
        return 1
    sd = r["sd"]
    out("SD %s %s %d %d %s" % (sd["state"], sd["fs"] or "-", sd["size"], sd["free"], sd["error"]))
    out("OK " + sd_text(sd))
    return 0


def monitor_cli(cfg, port=None, channel=0, seconds=60.0, pcap=None, full=False, out=print):
    """--monitor: the CYD's monitor mode over the link it answers on (a wire; firmware 0.10+), a summary line every
    2 s, new alerts as "ALERT ..." lines, then "OK n frames, d dropped, FILE". The service must be stopped."""
    for p in cyd_ports(cfg, port):
        try:
            s = Serial(p)
        except OSError:
            continue
        try:
            link = Link(s)
            usb = "ttyUSB" in os.path.realpath(p) or "ttyACM" in os.path.realpath(p)
            info, _ = handshake(link, USB_TOP_BAUD if usb else GROVE_TOP_BAUD, first_wait=3.0)
        except LinkError:
            s.close()
            continue
        try:
            if not supports(info, "monitor"):
                out("FAIL the CYD runs firmware %s: monitor mode needs 0.10" % info["fw"])
                return 1
            pcap = pcap or capture_path()
            seen = set()

            def tick(sm):
                out(monitor_line(sm))
                for a in sm["alerts"]:
                    if a not in seen:
                        seen.add(a)
                        out("ALERT " + a)
            out("monitor on %s, %s, %d s, %s -> %s" % (p, "channel %d" % channel if channel else "channels 1-13",
                                                      seconds, "whole frames" if full else "headers", pcap))
            frames, stats = monitor(link, channel, seconds, full, pcap, tick)
        except (OSError, LinkError) as e:
            out("FAIL %s" % e)
            return 1
        finally:
            s.close()
        out("OK %d frames, %d dropped, %s" % (len(frames), stats.get("dropped", 0), pcap))
        return 0
    out("FAIL no CYD answered")
    return 1


def update_firmware(cfg, port=None, force=False, fw_dir=FIRMWARE_DIR, run=subprocess.run, out=print):
    """Puts the bundled firmware on the CYD: over the link it already has (firmware 0.6+, USB or Grove), else by
    flashing it over USB with esptool (a new CYD, or other firmware). Returns 0 when done. The service must be
    stopped (the CYD+ app does that); progress goes to out, the last line says how it ended."""
    version = bundled_version(fw_dir, cfg.get("board"))
    if not version:
        out("FAIL no firmware in %s" % fw_dir)
        return 2
    bat = battery()
    if bat and bat[1] and not force:   # flashing has tripped the CardputerZero's under-voltage shutdown on battery
        out("FAIL the CardputerZero is on battery: plug its charger in first")
        return 3
    ports = cyd_ports(cfg, port)
    for p in ports:   # a CYD that answers: update it over its link
        try:
            s = Serial(p)
        except OSError:
            continue
        try:
            link = Link(s)
            usb = "ttyUSB" in os.path.realpath(p) or "ttyACM" in os.path.realpath(p)
            info, _ = handshake(link, USB_TOP_BAUD if usb else GROVE_TOP_BAUD, first_wait=3.0)
        except LinkError:
            s.close()
            continue
        board = board_for(cfg.get("board"), info["panel"], info)
        version = bundled_version(fw_dir, board) or version
        out("CYD on %s: firmware %s, %s panel; bundled %s for %s" % (p, info["fw"], info["panel"], version, board))
        try:
            if supports(info, "ota"):
                with open(os.path.join(fw_dir, board, "firmware.bin"), "rb") as f:
                    ota(link, f.read())
                out("OK firmware %s sent over %s: the CYD restarts into it" % (version, "USB" if usb else "Grove"))
                return 0
        except (OSError, LinkError) as e:
            out("FAIL update over the link: %s" % e)
            return 1
        finally:
            s.close()
        if not usb:
            out("FAIL the CYD runs firmware %s, too old to update over Grove: plug it into USB once" % info["fw"])
            return 1
        port = p
        break
    board = cfg.get("board") if cfg.get("board") in BOARDS else None
    usb_now = [p for p, _ in usb_ports(P4_JTAG_IDS)] if board == "p4" else []   # a blank P4: its USB-Serial/JTAG
    usb_now += [p for p, _ in usb_ports()]
    port = port or (usb_now[0] if usb_now else None)
    if not port:
        out("FAIL no CYD found: plug it into a USB port" + (" (the P4 board's full-speed port, for a first flash)"
                                                               if board == "p4" else ""))
        return 1
    if not board:
        out("FAIL a CYD on %s that doesn't answer (new, or other firmware): choose its board first" % port)
        return 1
    tool = next((t for t in ("esptool", "esptool.py") if shutil.which(t)), None)
    if not tool:
        out("FAIL esptool is not installed (sudo apt install esptool)")
        return 1
    chip, parts = BOARD_FLASH.get(board, ("esp32", FLASH_PARTS))
    args = [tool, "--chip", chip, "--port", port, "--baud", "460800", "write_flash", "-z"]
    for addr, name in parts:
        args += ["0x%x" % addr, os.path.join(fw_dir, board, name)]
    out("flashing firmware %s for %s over USB (%s)..." % (version, board, port))
    r = run(args, capture_output=True, text=True)
    if r.returncode:
        out("FAIL esptool: %s" % (r.stderr or r.stdout).strip().splitlines()[-1:])
        return 1
    out("OK firmware %s flashed over USB" % version)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Show the CardputerZero's screen on a Cheap Yellow Display over USB.")
    ap.add_argument("--service", action="store_true",
                    help="run as the service: everything from %s (the CYD app edits it), state in %s" % (
                        SETTINGS_PATH, STATUS_PATH))
    ap.add_argument("--update-firmware", action="store_true",
                    help="put the firmware that ships in this package on the CYD (over its link, or flashed over USB), "
                         "then exit; the board comes from the settings (CYD+ app)")
    ap.add_argument("--force", action="store_true", help="with --update-firmware: even on battery")
    ap.add_argument("--bench-all", action="store_true",
                    help="the app's benchmark: a few seconds per encoding over the link the CYD answers on, then exit")
    ap.add_argument("--scan-wifi", action="store_true",
                    help="one Wi-Fi scan by the CYD (firmware 0.9), a line per network, then exit (service stopped)")
    ap.add_argument("--scan-ble", nargs="?", type=int, const=10, metavar="SECONDS",
                    help="one Bluetooth LE scan by the board (1-30 s, default 10), then exit (service stopped)")
    ap.add_argument("--sd-info", action="store_true",
                    help="the board's microSD card (P4 firmware 1.1.9): state, filesystem, size, free (service running)")
    ap.add_argument("--diag", action="store_true",
                    help="the CYD's diagnostics (firmware 0.12.1): reset reason, boots, longest loop stall, Wi-Fi drops")
    ap.add_argument("--monitor", action="store_true",
                    help="Wi-Fi monitor mode on the CYD (firmware 0.10, listen only, 2.4 GHz): a pcap of what it hears "
                         "and a summary every 2 s, then exit (service stopped; the CYD's Wi-Fi link drops meanwhile)")
    ch = ap.add_mutually_exclusive_group()
    ch.add_argument("--channel", type=int, choices=range(1, 14), metavar="N", help="with --monitor: stay on channel N")
    ch.add_argument("--hop", action="store_true", help="with --monitor: hop channels 1-13 (the default)")
    ap.add_argument("--seconds", type=float, default=60, help="with --monitor: how long (default 60)")
    ap.add_argument("--pcap", metavar="FILE", help="with --monitor: where (default ~/captures/cyd-DATE-TIME.pcap)")
    ap.add_argument("--full", action="store_true",
                    help="with --monitor: frames up to 256 bytes, payload too (default: headers only, for privacy)")
    ap.add_argument("--ota", metavar="FIRMWARE.BIN",
                    help="update the CYD's firmware over the link (Grove or USB; CYD firmware 0.6+), then exit")
    ap.add_argument("--port", help="serial port (default: the first WCH USB serial port that answers)")
    ap.add_argument("--grove", action="store_true",
                    help="use the Grove port (%s, UART mode) and power the CYD from its 5V" % GROVE_PORT)
    ap.add_argument("--grove-no-power", action="store_true",
                    help="with --grove: leave the Grove 5V alone (the CYD has its own power, e.g. USB)")
    ap.add_argument("--ext", action="store_true",
                    help="experimental: send over the EXT header's SPI MOSI (G10) as UART frames, receive on G15")
    ap.add_argument("--spi-cadence", type=int, choices=(8, 9), default=9,
                    help="with --ext: SPI clocks per byte on the wire (9 if the Pi idles a clock between bytes)")
    ap.add_argument("--baud", type=int,
                    help="fastest rate to try (default %d on Grove, %d on USB, %d with --ext)" % (
                        GROVE_TOP_BAUD, USB_TOP_BAUD, EXT_BAUDS[0]))
    ap.add_argument("--codec", choices=("auto", "zlib", "jpeg", "rle"), default="auto",
                    help="auto: lossless, JPEG for photo-like changes then made exact when the screen rests "
                         "(default); zlib: always lossless; jpeg: always JPEG; rle: firmware 0.2")
    ap.add_argument("--quality", type=int, default=80, help="JPEG quality (default 80)")
    ap.add_argument("--motion-quality", type=int, default=60,
                    help="JPEG quality while the screen keeps changing (default 60)")
    ap.add_argument("--report", type=float, default=60, help="seconds between the speed lines in the log (default 60)")
    ap.add_argument("--window", type=int, default=2, help="packets in flight (default 2; 1 = stop and wait)")
    ap.add_argument("--bench", type=float, metavar="SECS",
                    help="send the whole screen over and over for SECS seconds, print the speed, and exit")
    ap.add_argument("--fb", help="framebuffer (default: /dev/fb_lcd, else the LCD in /proc/fb)")
    ap.add_argument("--pattern", nargs="?", const="bars", choices=("bars", "noise"),
                    help="send a test pattern instead of the screen: colour bars, or noise (nothing compresses)")
    ap.add_argument("--period", type=float, default=0.1, help="seconds between screen reads when idle (default 0.1)")
    ap.add_argument("--fast-period", type=float, default=0.03,
                    help="seconds between screen reads while it changes (default 0.03)")
    ap.add_argument("--no-keys", action="store_true", help="ignore the CYD's touch keys")
    ap.add_argument("--uinput", action="store_true",
                    help="press the keys on a virtual keyboard instead of the built-in one (the launcher won't see them)")
    ap.add_argument("--no-backlight", action="store_true", help="keep the CYD lit when the LCD dims")
    ap.add_argument("--once", action="store_true", help="exit when the link drops instead of waiting for the CYD")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="cydscreen: %(message)s")
    if a.bench_all:
        cfg = Settings()
        cfg.load()
        return bench_all(cfg, a.port, out=lambda t: print(t, flush=True))
    if a.scan_wifi:
        cfg = Settings()
        cfg.load()
        return scan_wifi(cfg, a.port, out=lambda t: print(t, flush=True))
    if a.scan_ble is not None:
        cfg = Settings()
        cfg.load()
        return scan_ble(cfg, a.port, a.scan_ble, out=lambda t: print(t, flush=True))
    if a.sd_info:
        return sd_cli(out=lambda t: print(t, flush=True))
    if a.diag:
        cfg = Settings()
        cfg.load()
        return diag_cli(cfg, a.port, out=lambda t: print(t, flush=True))
    if a.monitor:
        cfg = Settings()
        cfg.load()
        return monitor_cli(cfg, a.port, a.channel or 0, a.seconds, a.pcap, a.full, out=lambda t: print(t, flush=True))
    if a.update_firmware:
        cfg = Settings()
        cfg.load()
        return update_firmware(cfg, a.port, a.force, out=lambda t: print(t, flush=True))
    if a.service:
        try:
            Service(a).run()
        except KeyboardInterrupt:
            pass
        return 0

    source = {"bars": Pattern, "noise": Noise}[a.pattern]() if a.pattern else Framebuffer(a.fb)
    log.info("screen %dx%d from %s", source.w, source.h, "the %s pattern" % a.pattern if a.pattern else source.dev)
    keys = None
    if not a.no_keys:
        for kind in ((UInput,) if a.uinput else (BuiltinKeys, UInput)):
            try:
                keys = kind()
                log.info("touch keys go to %s", getattr(keys, "path", "the virtual keyboard cydscreen-keys"))
                break
            except OSError as e:
                log.warning("touch keys: %s failed (%s)", kind.__name__, e)
        else:
            log.warning("touch keys off; see the README")

    def on_key(k, down):
        log.debug("CYD key %d %s", k, "down" if down else "up")
        if keys and k in KEYMAP:
            keys.key(k, down)
    not_cyd, waiting, grove_was = set(), False, None
    if a.ext:
        a.port = "ext"
        try:
            led("grove_fun", 0)   # G15 is the reply line: UART mode
            if not led_on(led("ext_5v_out", 1)):   # the EXT level shifters run from it
                log.info("EXT 5V on")
                time.sleep(0.2)
        except OSError as e:
            log.warning("cannot set the EXT header up (%s): is pi in group gpio?", e)
    if a.grove:
        a.port = a.port or GROVE_PORT
        try:
            led("grove_fun", 0)   # G4 low: the Grove port carries the UART, not I2C
            if not a.grove_no_power:
                grove_was = led("grove_5v_out", 1)
                if grove_was != "1":
                    log.info("Grove 5V on")
                    time.sleep(0.5)   # the CYD boots
        except OSError as e:
            log.warning("cannot set the Grove port up (%s): is pi in group gpio?", e)
    try:
        while True:
            if a.port:
                port, ident = a.port, None
            else:
                port, ident = next(((p, i) for p, i in usb_ports() if i not in not_cyd), (None, None))
                not_cyd &= {i for _, i in usb_ports()}   # a replugged port is tried again
            if not port:
                if not waiting:
                    log.info("waiting for a CYD on USB (WCH serial chip)")
                    waiting = True
                time.sleep(1)
                continue
            waiting, linked = False, False
            try:
                s = SpiUartPort(cadence=a.spi_cadence) if a.ext else Serial(port)
            except OSError as e:
                log.warning("%s: %s", port, e)
                time.sleep(2)
                continue
            try:
                link = Link(s, on_key)
                usb = "ttyUSB" in os.path.realpath(port) or "ttyACM" in os.path.realpath(port)
                if a.ext:
                    info, baud = handshake(link, a.baud or EXT_BAUDS[0], bauds=EXT_BAUDS)
                else:
                    top = USB_TOP_BAUD if usb else (
                        PL011_TOP_BAUD if "ttyAMA" in os.path.realpath(port) else GROVE_TOP_BAUD)
                    info, baud = handshake(link, a.baud or top)
                linked = True
                log.info("CYD on %s at %d baud: %s panel, firmware %s", port, baud, info["panel"], info["fw"])
                if a.ota:
                    if not supports(info, "ota"):
                        log.error("the CYD runs firmware %s: updates over the link need 0.6 or later (flash that "
                                  "once over USB)", info["fw"])
                        return 1
                    why = sd_ota_why(info)
                    if why:
                        log.error("no firmware update: %s", why)
                        return 1
                    with open(a.ota, "rb") as f:
                        ota(link, f.read())
                    return 0
                m = Mirror(link, source, info, a.period, not a.no_backlight, codec=a.codec, quality=a.quality,
                           window=a.window, fast_period=a.fast_period, motion_quality=a.motion_quality,
                           report=a.report)
                log.info("encoding %s%s, %d packet(s) in flight", m.codec,
                         " q%d" % a.quality if m.codec in ("auto", "jpeg") else "", m.window)
                if a.bench:
                    try:
                        r = m.bench(a.bench)
                    except LinkError as e:
                        print("bench %s at %d baud failed after %d acknowledged packets (and the HELLO, PING and "
                              "first FILL before them): %s; CYD receive errors %s" % (
                                  port, baud, m.acked, e, uart_errors(link)))
                        return 1
                    print("CYD receive errors: %s" % uart_errors(link))
                    print("bench %s at %d baud, %s: %d full screens in %.1fs = %.1f fps, %d bytes/screen, %.0f KB/s "
                          "(%.0f%% of the line), %.0f packets/s, CYD busy %s, CPU busy %s; bytes by encoding %s" % (
                              port, baud, m.codec, r["frames"], r["secs"], r["fps"], r["frame_bytes"], r["kbs"],
                              100 * r["kbs"] * 1024 * 10 / baud, r["packets"],
                              "%.0f%%" % (100 * r["cyd_busy"]) if r["cyd_busy"] is not None else "?",
                              "%.0f%%" % (100 * r["cpu"]) if r["cpu"] is not None else "?", r["codecs"]))
                    print("errors recovered: %d in %.1f MB" % (r["errors"], r["mb"]))
                    if r["cyd_ms"] is not None:
                        print("CYD per screen: %.1f ms decoding and drawing on core 1%s%s" % (
                            r["cyd_ms"], ", %.1f ms decoding on core 0" % r["worker_ms"]
                            if r["worker_ms"] is not None else "",
                            ", %.1f ms of both handing pixels to the display" % r["push_ms"]
                            if r["push_ms"] is not None else ""))
                    return 0
                m.run()
            except LinkError as e:
                log.warning("%s: %s", port, e)
                if not linked and ident:
                    not_cyd.add(ident)   # not a CYD, or no cydscreen firmware: leave it alone until replugged
            finally:
                if keys:
                    keys.release_all()
                s.close()
            if a.once:
                return 1
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        if keys:
            keys.close()
        if grove_was is not None and grove_was != "1":
            try:
                led("grove_5v_out", grove_was)   # as it was: a CYD powered from Grove goes off with us
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())

"""Screen mirror: the Cardputer's live display in the browser, and its keys pressed from there.

jbweb reads the framebuffer itself (the `video` group), whichever app draws on it, about 5 times a second while a
viewer is connected, and sends a frame only when the screen changed. Keys are written into the built-in keyboard's
own evdev device (group input): the launcher reads only that device. Without it, a virtual keyboard on /dev/uinput
named jbweb-remote-keys (udev gives group jbweb rw), which only apps that look for it see.
The page's WebSocket carries binary messages: 0x00 + JSON control, 0x01 + zlib(RGB565 LE, rows of w pixels).
Site -> page: {"size": [w, h], "control", "keys", "apps": bool, "screen": "cp0"|"cyd"} first, {"control": "you"|"other"|null}
when it changes, {"control", "err"} when taking it fails, {"size", "screen"[, "err"]} when the screen shown changes,
0x01 frames. Page -> site: {"control": bool} take or give back, {"screen": "cp0"|"cyd"} (the CYD: whatever it shows,
cydscreen's `frame`, while it is linked), {"key": name, "down": bool} and, on the CYD, {"touch": [x, y, down]} (the
picture's pixels) from the controller only (names: KEYS); with the CYD shown keys go to cydscreen's `top-key` (Apps
mode) and touches to its `touch`, else keys into the keyboard device. Every viewer and every control session is
logged, and the screen app shows REMOTE CONTROL while someone has control (auth's "remote status").
"""
import asyncio
import base64
import fcntl
import json
import logging
import os
import socket
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor

from . import Module
from .. import cydsock, ws
from ..auth import client_ip
from ..http import Response

log = logging.getLogger("jbweb.screen")
CTRL, FRAME = b"\x00", b"\x01"
LOWAT = 16384   # as the camera's live view: about one frame may wait unsent, so a stalled link resumes current
SHIFT = 42


def _keys():
    """Page key name (KeyboardEvent.key) -> (evdev code, with shift): what the built-in keyboard sends. Its arrow
    keys reach Linux as F/X/Z/C (Fn is not reported), so the page's arrows are those letters."""
    k = {}
    for chars, shifted, first in (("1234567890", "!@#$%^&*()", 2), ("qwertyuiop", "QWERTYUIOP", 16),
                                  ("asdfghjkl", "ASDFGHJKL", 30), ("zxcvbnm", "ZXCVBNM", 44)):
        for i, (c, s) in enumerate(zip(chars, shifted)):
            k[c], k[s] = (first + i, False), (first + i, True)
    for c, s, code in (("-", "_", 12), ("=", "+", 13), (";", ":", 39), (",", "<", 51), (".", ">", 52), ("/", "?", 53)):
        k[c], k[s] = (code, False), (code, True)
    k.update({" ": (57, False), "Enter": (28, False), "Escape": (1, False), "Tab": (15, False),
              "Backspace": (14, False), "ArrowUp": (33, False), "ArrowDown": (45, False),
              "ArrowLeft": (44, False), "ArrowRight": (46, False)})
    return k


KEYS = _keys()


class UInput:
    """A virtual keyboard sending KEYS' codes and shift (legacy uinput setup: works on every kernel)."""
    EV_SYN, EV_KEY = 0, 1
    UI_SET_EVBIT, UI_SET_KEYBIT, UI_DEV_CREATE, UI_DEV_DESTROY = 0x40045564, 0x40045565, 0x5501, 0x5502
    EVENT = struct.Struct("@llHHi")   # struct input_event: timeval (native longs), type, code, value

    def __init__(self, path="/dev/uinput", name=b"jbweb-remote-keys"):
        self.fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            fcntl.ioctl(self.fd, self.UI_SET_EVBIT, self.EV_KEY)
            for code in {c for c, _ in KEYS.values()} | {SHIFT}:
                fcntl.ioctl(self.fd, self.UI_SET_KEYBIT, code)
            # struct uinput_user_dev: name[80], input_id (bustype BUS_VIRTUAL, vendor, product, version),
            # ff_effects_max, then absmax/absmin/absfuzz/absflat[64] all zero
            os.write(self.fd, name.ljust(80, b"\0") + struct.pack("<4HI", 6, 0, 0, 1, 0) + bytes(4 * 64 * 4))
            fcntl.ioctl(self.fd, self.UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise

    def emit(self, code, value):
        os.write(self.fd, self.EVENT.pack(0, 0, self.EV_KEY, code, value) + self.EVENT.pack(0, 0, self.EV_SYN, 0, 0))

    def close(self):
        try:
            fcntl.ioctl(self.fd, self.UI_DEV_DESTROY)
        finally:
            os.close(self.fd)


class BuiltinKeys(UInput):
    """Keys written into the built-in keyboard's evdev device, so every reader (the launcher reads only that device,
    and every app) gets them as if typed. Needs write access to it: jbwebd runs with group input."""
    PATHS = ("/dev/input/cardputer-zero-internal", "/dev/input/by-path/platform-3f804000.i2c-event")
    EVIOCGBIT_KEY = (2 << 30) | (96 << 16) | (ord("E") << 8) | (0x20 + 1)

    def __init__(self, paths=PATHS):
        path = next((p for p in paths if os.path.exists(p)), None)
        if not path:
            raise OSError("no built-in keyboard device")
        self.fd = os.open(path, os.O_WRONLY | os.O_CLOEXEC)
        try:   # the kernel drops codes the keyboard doesn't have: check them now, pressing nothing
            bits = bytearray(96)
            fcntl.ioctl(self.fd, self.EVIOCGBIT_KEY, bits)
            missing = sorted(c for c in {c for c, _ in KEYS.values()} | {SHIFT} if not bits[c // 8] >> (c % 8) & 1)
        except OSError:
            missing = []
        if missing:
            os.close(self.fd)
            raise OSError("the built-in keyboard has no key codes %s" % missing)

    def close(self):
        os.close(self.fd)


def remote_keys():
    """The built-in keyboard's device when we may write to it, else our own virtual keyboard."""
    try:
        return BuiltinKeys()
    except OSError as e:
        log.info("remote keys through uinput (built-in keyboard: %s): the launcher won't see them", e)
        return UInput()


def _lcd():
    """The Cardputer's ST7789 framebuffer (HDMI may own fb0, as the apps know), else fb0."""
    try:
        with open("/proc/fb") as f:
            for line in f:
                idx, _, name = line.strip().partition(" ")
                if "st7789" in name:
                    return int(idx)
    except (OSError, ValueError):
        pass
    return 0


def _touch(t, geo):
    """[x, y, down] on a picture of geo's size."""
    return (isinstance(t, list) and len(t) == 3 and all(type(n) is int for n in t[:2]) and isinstance(t[2], bool)
            and 0 <= t[0] < geo[0] and 0 <= t[1] < geo[1])


class Viewer:
    def __init__(self, sock, addr):
        self.sock, self.addr, self.held, self.since = sock, addr, set(), 0.0
        self.win, self.n = 0.0, 0   # rate limit: events in the current second


class Screen(Module):
    id, title, heavy = "screen", "Screen", False
    quiet = ("status",)
    max_viewers, period, rate = 2, 0.2, 50   # tests shorten period
    ping_every, dead_after = 5.0, 15.0

    def __init__(self, fb=None, sysfs=None, uinput=remote_keys, ask=None):
        super().__init__()
        n = _lcd() if fb is None else 0
        self.fb = fb or "/dev/fb%d" % n
        self.sysfs = sysfs or "/sys/class/graphics/fb%d" % n
        self.uinput, self.keys, self.loop = uinput, None, None
        self.ask = ask or (lambda obj: cydsock.request(obj, 1.0))
        self.which, self.src, self.epoch = "cp0", None, 0   # the screen shown; (fb, geometry) of it; bumped on a switch
        self.pool = ThreadPoolExecutor(1)   # top-key and touch calls, one at a time so they stay in order
        self.viewers, self.controller = [], None
        self.frame, self.seq, self.new, self.grab = None, 0, None, None

    def start(self, hub):
        super().start(hub)
        self.loop, self.new = hub.app.loop, asyncio.Event()
        try:
            self.keys = self.uinput()
        except OSError as e:   # watching still works; taking control says why it can't
            log.warning("no remote keys (%s): is the uinput module loaded and the udev rule installed?", e)
        auth = getattr(hub.app, "auth", None)
        if auth:
            auth.remote["control"] = lambda: self.controller is not None

    def stop(self):   # loop thread
        auth = getattr(self.hub.app, "auth", None) if self.hub else None
        if auth:
            auth.remote.pop("control", None)
        if self.controller:
            self._release(self.controller)
        for v in list(self.viewers):
            v.sock.abort()
        if self.keys:
            self.keys.close()
            self.keys = None
        self.pool.shutdown(wait=False)

    def routes(self):
        return [("GET", "ws", self.ws_route)]

    def status(self):
        return {"viewers": len(self.viewers), "max": self.max_viewers, "keys": self.keys is not None,
                "control": self.controller is not None}

    # ---- the framebuffer ----
    def _geometry(self, sysfs=None):
        def rd(name):
            with open(os.path.join(sysfs or self.sysfs, name)) as f:
                return f.read().strip()
        w, h = (int(x) for x in rd("virtual_size").split(","))
        stride, bpp = int(rd("stride")), int(rd("bits_per_pixel"))
        if bpp != 16:
            raise OSError("the screen is %d-bit, not RGB565" % bpp)
        return w, h, stride

    def _read(self, fb, geo):
        w, h, stride = geo
        with open(fb, "rb") as f:
            raw = f.read(stride * h)
        return raw if stride == 2 * w else b"".join(raw[y * stride:y * stride + 2 * w] for y in range(h))

    def _cyd(self, since=None, use=True):
        """cydscreen's picture, the one the CYD shows: (reply, None), the reply {"same": true} while it is still
        number since; else (None, why). use: someone watches it, it keeps the CYD awake. Blocking."""
        req = dict({"cmd": "frame"}, **({} if since is None else {"since": since}), **({"use": True} if use else {}))
        try:
            return self.ask(req), None
        except (cydsock.CydDown, cydsock.CydError) as e:
            return None, str(e)

    async def _switch(self, which, notice=None):
        """Show cp0 or the CYD for everyone (nothing stays pressed on the screen being left; frames restart).
        Returns why it can't, else None."""
        if which == "cyd":
            r, why = await self.loop.run_in_executor(None, self._cyd)
            if r is None:
                return why
            fb, geo = "cyd", (r["w"], r["h"], 2 * r["w"])
        else:
            fb = self.fb
            try:
                geo = await self.loop.run_in_executor(None, self._geometry, self.sysfs)
            except (OSError, ValueError) as e:
                return "no screen: %s" % e
        for v in self.viewers:
            for name in list(v.held):
                try:
                    self._press(v, name, False)
                except OSError:
                    v.held.clear()
        if self.controller and which == "cp0" and not self.keys:   # cp0 has no keys device: control can't continue there
            self._release(self.controller)
        self.which, self.src, self.frame = which, (fb, geo), None
        self.epoch += 1
        await self._tell_all(err=notice, size=True)

    async def _grabber(self):
        """While anyone watches: read the screen every period; a change becomes the newest frame."""
        last, epoch, seq = None, self.epoch, None
        try:
            while self.viewers:
                if epoch != self.epoch:
                    last, epoch, seq = None, self.epoch, None
                fb, geo = self.src
                if self.which == "cyd":   # cydscreen's picture comes compressed already, numbered
                    r, why = await self.loop.run_in_executor(None, self._cyd, seq)
                    if r is None:
                        if await self._switch("cp0", "the CYD's screen is gone (%s)" % why):
                            await asyncio.sleep(self.period)   # cp0's screen can't be shown either: never a hot loop
                        continue
                    if not r.get("same"):
                        seq = r["seq"]
                        if [r["w"], r["h"]] != list(geo[:2]):   # a new mode, a new size: every page learns it
                            self.src = ("cyd", (r["w"], r["h"], 2 * r["w"]))
                            await self._tell_all(size=True)
                        self.frame = base64.b64decode(r["z"])
                        self.seq += 1
                        self.new.set()
                    await asyncio.sleep(self.period)
                    continue
                try:
                    raw = await self.loop.run_in_executor(None, self._read, fb, geo)
                except OSError as e:
                    log.warning("screen read failed: %s", e)
                    raw = last
                if raw != last:
                    last = raw
                    self.frame = await self.loop.run_in_executor(None, zlib.compress, raw)
                    self.seq += 1
                    self.new.set()
                await asyncio.sleep(self.period)
        finally:
            self.grab, self.frame, self.which = None, None, "cp0"

    # ---- control ----
    def _emit(self, code, value):
        if self.which == "cyd":   # queued: the call waits for cydscreen, the loop doesn't
            self.pool.submit(self._top_key, code, value)
        else:
            self.keys.emit(code, value)

    def _top_key(self, code, value):
        self._to_cyd({"cmd": "top-key", "code": code, "value": value}, "key")

    def _to_cyd(self, obj, what):
        try:
            self.ask(obj)
        except cydsock.CydError as e:   # refused (Apps mode ended): back to cp0 for everyone
            log.warning("remote %s for the CYD refused: %s", what, e)
            asyncio.run_coroutine_threadsafe(self._refused(str(e)), self.loop)
        except cydsock.CydDown as e:
            log.warning("remote %s for the CYD failed: %s", what, e)

    async def _refused(self, why):
        if self.which == "cyd" and self.viewers:
            await self._switch("cp0", "the CYD's screen is gone (%s)" % why)

    def _press(self, v, name, down):
        code, shift = KEYS[name]
        if down:
            v.held.add(name)
            if shift:
                self._emit(SHIFT, 1)
            self._emit(code, 1)
        else:
            v.held.discard(name)
            self._emit(code, 0)
            if shift:
                self._emit(SHIFT, 0)

    def _release(self, v):
        for name in list(v.held):   # nothing stays pressed: a held Esc would quit the app
            try:
                self._press(v, name, False)
            except OSError:
                v.held.clear()
        self.controller = None
        secs = int(self.loop.time() - v.since)
        self.hub.log("screen", "remote control released by %s after %ds" % (v.addr, secs))

    async def _tell_all(self, err=None, size=False):
        for v in list(self.viewers):
            m = {"control": self._who(v)}
            if size:
                m.update(size=list(self.src[1][:2]), screen=self.which, keys=self._keys_ok())
            if err:
                m["err"] = err
            await self._ctrl(v.sock, m)

    def _keys_ok(self):
        return self.which == "cyd" or self.keys is not None

    def _who(self, v):
        return None if self.controller is None else "you" if self.controller is v else "other"

    async def _ctrl(self, sock, obj):
        await sock.send(CTRL + json.dumps(obj).encode())

    async def _message(self, v, m):
        try:
            c = json.loads(m[1:]) if m[:1] == CTRL else None
        except (ValueError, RecursionError):
            c = None
        if not isinstance(c, dict):
            return
        if c.get("control") is True and self.controller is None:
            if not self._keys_ok():
                return await self._ctrl(v.sock, {"control": None, "err": "the remote keys device is missing"})
            self.controller, v.since = v, self.loop.time()
            self.hub.log("screen", "remote control taken by %s" % v.addr)
            await self._tell_all()
        elif c.get("control") is True:
            await self._ctrl(v.sock, {"control": self._who(v), "err": "another viewer has control"})
        elif c.get("screen") in ("cp0", "cyd"):
            why = "another viewer has control" if self.controller not in (None, v) else None
            if not why and c["screen"] != self.which:
                why = await self._switch(c["screen"])
            if why:   # refused: this viewer's page learns where it still is
                await self._ctrl(v.sock, {"control": self._who(v), "screen": self.which, "size": list(self.src[1][:2]), "err": why})
        elif c.get("control") is False and self.controller is v:
            self._release(v)
            await self._tell_all()
        elif self.controller is v and self.which == "cyd" and _touch(c.get("touch"), self.src[1]):
            if self._over_rate(v):
                return
            x, y, down = c["touch"]
            self.pool.submit(self._to_cyd, {"cmd": "touch", "x": x, "y": y, "down": down}, "touch")
        elif self.controller is v and isinstance(c.get("key"), str) and c["key"] in KEYS \
                and isinstance(c.get("down"), bool):
            if self._over_rate(v):
                return
            try:
                self._press(v, c["key"], c["down"])
            except OSError as e:
                log.warning("remote key failed: %s", e)

    def _over_rate(self, v):
        now = self.loop.time()
        if now - v.win >= 1:
            v.win, v.n = now, 0
        v.n += 1
        return v.n > self.rate

    # ---- the page ----
    @staticmethod
    def _small_buffers(w):
        try:  # as camera._small_buffers: at most about one frame waits for a slow link; the rest are skipped
            w.transport.set_write_buffer_limits(high=LOWAT)
            w.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, getattr(socket, "TCP_NOTSENT_LOWAT", 25), LOWAT)
        except (AttributeError, NotImplementedError, OSError):
            pass

    async def ws_route(self, req):
        proto = ws.csrf_protocol(req)
        if not proto:
            return Response.error(403)
        if len(self.viewers) >= self.max_viewers:
            return Response.error(409, "%d viewers are watching already" % self.max_viewers)
        try:
            geo = await self.loop.run_in_executor(None, self._geometry)
            cyd = (await self.loop.run_in_executor(None, self._cyd, None, False))[0] is not None   # a probe: no "use"
        except (OSError, ValueError) as e:
            return Response.error(503, "no screen: %s" % e)
        if len(self.viewers) >= self.max_viewers:   # another page got in during the await
            return Response.error(409, "%d viewers are watching already" % self.max_viewers)
        sock = await ws.accept(req, proto)
        if isinstance(sock, Response):
            return sock
        v = Viewer(sock, client_ip(req))
        if not self.viewers:   # a new session starts on cp0
            self.which, self.src, self.frame = "cp0", (self.fb, geo), None
            self.epoch += 1
        self.viewers.append(v)
        self.hub.log("screen", "screen viewer from %s" % v.addr)
        self._small_buffers(req.writer)
        if not self.grab:
            self.grab = self.loop.create_task(self._grabber())
        alive = self.loop.create_task(sock.keepalive(self.ping_every, self.dead_after))
        out = self.loop.create_task(self._out(v, cyd))
        try:
            while True:
                m = await sock.recv()
                if m is None:
                    break
                await self._message(v, m)
        finally:
            alive.cancel()
            out.cancel()
            self.viewers.remove(v)
            if self.controller is v:
                self._release(v)
                await self._tell_all()
            await sock.close()
        return None

    async def _out(self, v, cyd):
        await self._ctrl(v.sock, {"size": list(self.src[1][:2]), "control": self._who(v), "keys": self._keys_ok(), "apps": cyd,
                                  "screen": self.which})
        sent = 0
        while not v.sock.closed:
            if self.seq == sent or self.frame is None:
                self.new.clear()
                await self.new.wait()
                continue
            sent = self.seq
            await v.sock.send(FRAME + self.frame)   # waits while the link is slow; frames made meanwhile skip


MODULE = Screen

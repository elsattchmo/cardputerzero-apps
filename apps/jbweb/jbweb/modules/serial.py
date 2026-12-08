"""Serial console: a USB-serial adapter, the Grove UART or a Bluetooth serial device in the browser's terminal (xterm.js,
as the shell).

jbweb opens the tty itself (group dialout, see jbwebd.service) with termios, exclusive (TIOCEXCL), and only for a
port it found: /dev/ttyS0 (the Grove UART, refused while grove_fun has Grove in I2C mode), ttyUSB*/ttyACM*,
named by the socket they are on (jbweb/usbmap.py), and rfcomm* (a Bluetooth SPP device bound by System -> Bluetooth,
"Bluetooth: <name>"; opening it connects, and the speed and framing settings mean nothing over Bluetooth). One session per port; a second page gets 409 "Port in use".
The WebSocket speaks the shell's frames: 0x00 + JSON control, 0x01 + bytes. Page -> site: {"break": true},
{"log": true|false}, {"end": true}, 0x01 keystrokes (Enter's CR becomes the port's line ending). Site -> page:
{"token": t, "port": id, "log": name|null} once open, {"log": name|null}, {"ended": reason}, 0x01 output.
A dropped page has `hold` s to come back with ?resume=<token>; the newest `hold_bytes` of output wait for it.
Each session is logged with who, which port and how long. An optional capture keeps the bytes in
<state>/serial/*.log for download.
"""
import asyncio
import errno
import fcntl
import glob
import hmac
import json
import logging
import os
import re
import secrets
import struct
import termios
import time
from urllib.parse import parse_qsl

from . import Module, ActionError
from .. import ws
from ..auth import client_ip
from ..http import Response
from ..usbmap import socket_of

log = logging.getLogger("jbweb.serial")
CTRL, DATA = b"\x00", b"\x01"
BAUDS = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]
DEFAULTS = {"baud": 115200, "data": 8, "parity": "none", "stop": 1, "flow": "none", "ending": "cr", "echo": False}
ENDINGS = {"cr": b"\r", "lf": b"\n", "crlf": b"\r\n"}
PORT_RE = re.compile(r"tty(S0|USB[0-9]{1,3}|ACM[0-9]{1,3})|rfcomm[0-9]{1,2}")
LOG_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\.log")
# Linux termios2 (any baud): struct termios2 is 4 flags, c_line, 19 c_cc, then ispeed/ospeed: 44 bytes
T2 = struct.Struct("@IIIIB19sII")
TCGETS2, TCSETS2, BOTHER = 0x802C542A, 0x402C542B, 0o010000


def check_settings(body, cur):
    """cur updated with the valid keys of body; ValueError naming the first bad one."""
    out = dict(cur)
    for k, v in body.items():
        if k == "port":
            continue
        ok = {"baud": lambda: type(v) is int and 50 <= v <= 4000000, "data": lambda: type(v) is int and 5 <= v <= 8,
              "parity": lambda: v in ("none", "even", "odd"), "stop": lambda: type(v) is int and v in (1, 2),
              "flow": lambda: v in ("none", "rtscts", "xonxoff"), "ending": lambda: v in ENDINGS,
              "echo": lambda: isinstance(v, bool)}.get(k)
        if not ok:
            raise ValueError("unknown setting " + str(k)[:40])
        if not ok():
            raise ValueError("bad " + k)
        out[k] = v
    return out


def apply_termios(fd, st):
    """Raw mode with st's framing, flow control and speed; a baud with no B constant goes through termios2."""
    a = termios.tcgetattr(fd)
    cflag = {5: termios.CS5, 6: termios.CS6, 7: termios.CS7, 8: termios.CS8}[st["data"]] | termios.CREAD | termios.CLOCAL
    if st["parity"] != "none":
        cflag |= termios.PARENB | (termios.PARODD if st["parity"] == "odd" else 0)
    if st["stop"] == 2:
        cflag |= termios.CSTOPB
    if st["flow"] == "rtscts":
        cflag |= termios.CRTSCTS
    iflag = (termios.IXON | termios.IXOFF) if st["flow"] == "xonxoff" else 0
    if st["parity"] != "none":
        iflag |= termios.INPCK
    speed = getattr(termios, "B%d" % st["baud"], None)
    cc = list(a[6])
    cc[termios.VMIN], cc[termios.VTIME] = 1, 0
    termios.tcsetattr(fd, termios.TCSANOW, [iflag, 0, cflag, 0, speed or termios.B38400, speed or termios.B38400, cc])
    if speed is None:
        f = list(T2.unpack(fcntl.ioctl(fd, TCGETS2, bytes(T2.size))))
        f[2] = (f[2] & ~(termios.CBAUD | (termios.CBAUD << 16))) | BOTHER | (BOTHER << 16)
        f[6] = f[7] = st["baud"]
        fcntl.ioctl(fd, TCSETS2, T2.pack(*f))


def read_speed(fd):
    """The port's output speed in baud (termios2), for the tests and the status line."""
    return T2.unpack(fcntl.ioctl(fd, TCGETS2, bytes(T2.size)))[7]


class Session:
    def __init__(self, port, label, addr, now):
        self.port, self.label, self.addr, self.t0 = port, label, addr, now
        self.token = secrets.token_urlsafe(16)
        self.fd, self.sock, self.buf, self.wake = None, None, bytearray(), asyncio.Event()
        self.ended, self.timers, self.logf, self.logname, self.logged = None, {}, None, None, 0


class Serial(Module):
    id, title, heavy = "serial", "Serial", False
    quiet = ("status",)
    hold, hold_bytes, log_max, logs_kept = 60.0, 256 * 1024, 4 * 1024 * 1024, 20   # tests shorten them
    ping_every, dead_after = 5.0, 15.0

    def __init__(self, sys_root="/sys", dev_root="/dev"):
        super().__init__()
        self.sys, self.dev, self.loop, self.sessions, self.logdir = sys_root, dev_root, None, {}, None

    def start(self, hub):
        super().start(hub)
        self.loop = hub.app.loop
        self.logdir = os.path.join(hub.app.cfg.state, "serial")
        os.makedirs(self.logdir, 0o700, exist_ok=True)

    def stop(self):   # loop thread
        for s in list(self.sessions.values()):
            self._end(s, "serial turned off")

    def routes(self):
        return [("GET", "ws", self.ws_route), ("GET", "log", self.log_route)]

    def actions(self):
        return {"configure": self.configure, "delete_log": self.delete_log}

    # ---- ports ----
    def grove_mode(self):
        try:
            with open(os.path.join(self.sys, "class/leds/grove_fun/brightness")) as f:
                return "i2c" if f.read().strip() not in ("", "0") else "uart"
        except OSError:
            return "unknown"

    def ports(self):
        out = []
        if os.path.exists(os.path.join(self.dev, "ttyS0")):
            mode = self.grove_mode()
            out.append({"id": "ttyS0", "label": "Grove UART", "kind": "grove", "mode": mode,
                        "why": "Grove is in I2C mode" if mode == "i2c" else None})
        for path in sorted(glob.glob(os.path.join(self.sys, "class/tty/ttyUSB*")) +
                           glob.glob(os.path.join(self.sys, "class/tty/ttyACM*"))):
            name = os.path.basename(path)
            if not PORT_RE.fullmatch(name):
                continue
            try:
                where = socket_of(os.readlink(path))
            except OSError:
                where = "USB"
            out.append({"id": name, "label": "%s on %s" % (name, where), "kind": "usb", "socket": where, "why": None})
        bound = self.hub.store.get("bt.rfcomm", {})   # bluetooth.py: rfcommN -> {mac, name, channel}
        for path in sorted(glob.glob(os.path.join(self.sys, "class/tty/rfcomm*"))):
            name = os.path.basename(path)
            if not PORT_RE.fullmatch(name):
                continue
            b = bound.get(name) if isinstance(bound, dict) and isinstance(bound.get(name), dict) else {}
            out.append({"id": name, "label": "Bluetooth: %s" % (b.get("name") or b.get("mac") or name), "kind": "bt",
                        "mac": b.get("mac"), "why": None, "note": "Bluetooth: the speed and framing settings are ignored"})
        for p in out:
            p["settings"] = self.port_settings(p["id"])
            p["busy"] = p["id"] in self.sessions
        return out

    def port_settings(self, pid):
        st = self.hub.store.get("mod.serial.port.%s" % pid, None)
        return dict(DEFAULTS, **st) if isinstance(st, dict) else dict(DEFAULTS)

    def logs(self):
        out = []
        for n in sorted(os.listdir(self.logdir), reverse=True):
            if LOG_RE.fullmatch(n):
                st = os.stat(os.path.join(self.logdir, n))
                out.append({"name": n, "size": st.st_size, "ts": int(st.st_mtime)})
        return out

    def status(self):
        return {"ports": self.ports(), "sessions": len(self.sessions), "open": sorted(self.sessions),
                "logs": self.logs(), "bauds": BAUDS}

    # ---- actions (executor) ----
    def configure(self, body):
        pid = body.get("port")
        if not isinstance(pid, str) or not PORT_RE.fullmatch(pid):
            raise ValueError("unknown port")
        st = check_settings(body, self.port_settings(pid))
        self.hub.store.set("mod.serial.port.%s" % pid, st)
        s = self.sessions.get(pid)
        if s and s.fd is not None:
            apply_termios(s.fd, st)   # an open port takes it at once
        return {"ok": True, "settings": st}

    def delete_log(self, body):
        name = body.get("name")
        if not isinstance(name, str) or not LOG_RE.fullmatch(name) or any(s.logname == name for s in self.sessions.values()):
            raise ValueError("no such log, or it is still recording")
        try:
            os.unlink(os.path.join(self.logdir, name))
        except FileNotFoundError:
            raise ValueError("no such log, or it is still recording")
        return {"ok": True}

    async def log_route(self, req):
        name = dict(parse_qsl(req.query)).get("name", "")
        if not LOG_RE.fullmatch(name):
            return Response.error(404)
        try:
            with open(os.path.join(self.logdir, name), "rb") as f:
                body = f.read(self.log_max + 65536)
        except OSError:
            return Response.error(404)
        return Response(200, body, "text/plain; charset=utf-8", [("Content-Disposition", 'attachment; filename="%s"' % name)])

    # ---- sessions (loop thread) ----
    def _end(self, s, reason):
        if s.ended:
            return
        s.ended = reason
        self.sessions.pop(s.port, None)
        for t in s.timers.values():
            t.cancel()
        self._log_stop(s)
        if s.fd is not None:
            self.loop.remove_reader(s.fd)
            os.close(s.fd)
            s.fd = None
            secs = int(self.loop.time() - s.t0)
            self.hub.log("serial", "serial %s closed after %ds: %s" % (s.label, secs, reason))
            log.info("serial %s from %s closed after %ds: %s", s.port, s.addr, secs, reason)
        s.wake.set()

    def _out(self, s, data):
        s.buf += data
        if len(s.buf) > self.hold_bytes:   # a page away or too slow: keep the newest output
            del s.buf[:-self.hold_bytes]
        if s.logf:
            s.logf.write(data)
            s.logged += len(data)
            if s.logged >= self.log_max:
                self._log_stop(s)
                s.buf += b"\r\n[jbweb: log full, capture stopped]\r\n"
        s.wake.set()

    def _readable(self, s):
        try:
            data = os.read(s.fd, 4096)
        except BlockingIOError:
            return
        except OSError as e:
            return self._end(s, "the port went away" if e.errno in (errno.EIO, errno.ENODEV, errno.ENXIO) else str(e))
        if not data:
            return self._end(s, "the port went away")
        self._out(s, data)

    def _log_start(self, s):
        self._log_stop(s)
        self._prune_logs()
        s.logname = "%s-%s.log" % (s.port, time.strftime("%Y%m%d-%H%M%S"))
        s.logf = open(os.path.join(self.logdir, s.logname), "ab", buffering=0)
        s.logged = 0

    def _log_stop(self, s):
        if s.logf:
            s.logf.close()
        s.logf = s.logname = None

    def _prune_logs(self):
        for x in self.logs()[self.logs_kept - 1:]:
            try:
                os.unlink(os.path.join(self.logdir, x["name"]))
            except OSError:
                pass

    def _open(self, pid, addr):
        """A session with the port open, or an ActionError (404 unknown, 409 busy or unavailable)."""
        port = next((p for p in self.ports() if p["id"] == pid), None)
        if not port:
            raise ActionError(404, "no such port")
        if port["why"]:
            raise ActionError(409, port["why"])
        if pid in self.sessions:
            raise ActionError(409, "Port in use")
        s = self.sessions[pid] = Session(pid, port["label"], addr, self.loop.time())
        try:
            s.fd = os.open(os.path.join(self.dev, pid), os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            fcntl.ioctl(s.fd, termios.TIOCEXCL)   # nobody else (but root) may open it while it is ours
            apply_termios(s.fd, port["settings"])
            termios.tcflush(s.fd, termios.TCIOFLUSH)
        except OSError as e:
            if s.fd is not None:
                os.close(s.fd)
                s.fd = None
            self.sessions.pop(pid, None)
            raise ActionError(409, "Port in use" if e.errno == errno.EBUSY else "could not open %s: %s" % (pid, e.strerror))
        self.loop.add_reader(s.fd, self._readable, s)
        self.hub.log("serial", "serial %s opened from %s (%d baud)" % (s.label, addr, port["settings"]["baud"]))
        log.info("serial %s opened from %s", pid, addr)
        return s

    # ---- the page ----
    async def _ctrl(self, sock, obj):
        await sock.send(CTRL + json.dumps(obj).encode())

    async def ws_route(self, req):
        proto = ws.csrf_protocol(req)
        if not proto:
            return Response.error(403)
        q = dict(parse_qsl(req.query))
        tok = q.get("resume")
        s = None
        if tok:
            s = next((x for x in self.sessions.values() if hmac.compare_digest(x.token, tok)), None)
        else:
            try:
                s = self._open(q.get("port", ""), client_ip(req))
            except ActionError as e:
                return Response.error(e.status, e.err)
        try:
            sock = await ws.accept(req, proto)
        except BaseException:
            if not tok:
                self._end(s, "connection failed")
            raise
        if isinstance(sock, Response):
            if not tok:
                self._end(s, "connection failed")
            return sock
        alive = self.loop.create_task(sock.keepalive(self.ping_every, self.dead_after))
        try:
            await self._session(s, tok, sock)
        finally:
            alive.cancel()
        return None

    async def _session(self, s, tok, sock):
        if tok and (s is None or s.ended):
            await self._ctrl(sock, {"ended": "that session is over"})
            return await sock.close()
        t = s.timers.pop("hold", None)
        if t:
            t.cancel()
        old, s.sock = s.sock, sock
        if old:
            old.abort()
        await self._ctrl(sock, {"token": s.token, "port": s.port, "label": s.label, "log": s.logname})
        out = self.loop.create_task(self._send(s, sock))
        try:
            await self._recv(s, sock)
        finally:
            if s.ended and not out.done():
                try:
                    await asyncio.wait_for(out, 5)
                except asyncio.TimeoutError:
                    pass
            out.cancel()
        if s.sock is sock:
            s.sock = None
            if not s.ended:   # a drop: the port stays open `hold` s, holding its output
                s.timers["hold"] = self.loop.call_later(self.hold, self._end, s, "connection lost")
            await sock.close()

    async def _send(self, s, sock):
        while True:
            s.wake.clear()
            while s.buf and not sock.closed:
                chunk = bytes(s.buf[:16384])
                del s.buf[:len(chunk)]
                await sock.send(DATA + chunk)
            if sock.closed:
                return
            if s.ended:
                await self._ctrl(sock, {"ended": s.ended})
                return await sock.close()
            await s.wake.wait()

    async def _write(self, s, data):
        while data and not s.ended:
            try:
                data = data[os.write(s.fd, data):]
            except BlockingIOError:   # shortcut: polls a full output buffer (slow baud, XOFF); fine for typing
                await asyncio.sleep(0.02)

    async def _recv(self, s, sock):
        while not s.ended:
            m = await sock.recv()
            if m is None or s.ended:
                return
            try:
                if m[:1] == DATA and len(m) > 1:
                    st = self.port_settings(s.port)
                    data = m[1:].replace(b"\r", ENDINGS[st["ending"]])
                    if st["echo"]:   # shown as typed, Enter as a new line whatever the port's ending
                        self._out(s, m[1:].replace(b"\r", b"\r\n"))
                    await self._write(s, data)
                elif m[:1] == CTRL:
                    c = json.loads(m[1:])
                    if not isinstance(c, dict):
                        continue
                    if c.get("end") is True:
                        return self._end(s, "closed by the user")
                    if c.get("break") is True:
                        await self.loop.run_in_executor(None, termios.tcsendbreak, s.fd, 0)
                    if isinstance(c.get("log"), bool):
                        self._log_start(s) if c["log"] else self._log_stop(s)
                        await self._ctrl(sock, {"log": s.logname})
            except (ValueError, RecursionError):
                continue
            except OSError as e:
                return self._end(s, "the port went away" if e.errno in (errno.EIO, errno.ENODEV, errno.ENXIO) else str(e))


MODULE = Serial

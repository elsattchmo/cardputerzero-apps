"""Web shell: a login shell as pi on the Cardputer, in the browser (xterm.js).

jbweb never runs a shell itself: the jbweb-shell helper (user pi, systemd user unit) connects to /run/jbweb/shell
(only uid pi is accepted) and runs `bash -l` in a PTY per session. The page's WebSocket carries binary messages:
0x00 + JSON control, 0x01 + terminal bytes. Page -> site: {"size": [cols, rows]} (first, and on every resize),
{"end": true}, 0x01 keystrokes. Site -> page: {"token": t} once open, {"ended": reason}, 0x01 output.
A page that drops has `hold` s to come back with ?resume=<token>; the output meanwhile is held (the newest
`hold_bytes`). Every session is logged with its client address and length, and the screen app shows a banner
while one is open (auth's "remote status").
"""
import asyncio
import hmac
import json
import logging
import os
import pwd
import secrets
import struct
from urllib.parse import parse_qsl

from . import Module, Setting
from .. import ws
from ..auth import client_ip
from ..http import Response
from ..intercom.link import HelperLink, HelperGone

log = logging.getLogger("jbweb.shell")
CTRL, DATA = b"\x00", b"\x01"
HDR = struct.Struct(">cBH")   # helper frames: type, session id, length; see packaging/jbweb-shell


class ShellLink(HelperLink):
    """The helper's socket: HelperLink's listener and uid check, with the shell helper's frames."""
    def __init__(self, path, pi_uid, on_frame, on_gone, group="jumpbox"):
        super().__init__(path, pi_uid, group)
        self.on_frame, self.on_gone = on_frame, on_gone

    async def _client(self, reader, writer):
        uid = self._peer_uid(writer)
        if uid != self.pi_uid:
            log.warning("shell helper connection from uid %s refused (want %s)", uid, self.pi_uid)
            writer.close()
            return
        try:
            kind, _sid, payload = await asyncio.wait_for(self._read(reader), 5)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            writer.close()
            return
        if kind != b"H" or payload != b"shell 1":
            writer.close()
            return
        if self.connected:   # a restarted helper replaces the old one, whose shells died with it
            self.writer.close()
            self.on_gone()
        self.writer = writer
        log.info("shell helper connected")
        try:
            while True:
                self.on_frame(*await self._read(reader))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if self.writer is writer:
                self.writer = None
                self.on_gone()
                log.info("shell helper disconnected")
            writer.close()

    @staticmethod
    async def _read(reader):
        kind, sid, n = HDR.unpack(await reader.readexactly(HDR.size))
        return kind, sid, await reader.readexactly(n)

    def send(self, kind, sid, payload=b""):
        if not self.connected:
            raise HelperGone()
        self.writer.write(HDR.pack(kind, sid, len(payload)) + payload)


class Session:
    def __init__(self, sid, addr, now):
        self.sid, self.addr, self.t0, self.last_in = sid, addr, now, now
        self.token = secrets.token_urlsafe(16)
        self.sock, self.buf, self.wake = None, bytearray(), asyncio.Event()
        self.opened, self.ended, self.timers = False, None, {}


class Shell(Module):
    id, title, heavy = "shell", "Shell", False
    settings = {"idle_min": Setting("int", 30, 1, 240, label="End a shell after no typing for (min)")}
    quiet = ("status",)
    max_sessions, hold, hold_bytes, minute = 2, 60.0, 256 * 1024, 60.0   # tests shorten them
    ping_every, dead_after = 5.0, 15.0                                     # as the intercom socket

    def __init__(self, pi_uid=None, group="jumpbox"):
        super().__init__()
        self.pi_uid, self.group, self.link, self.loop = pi_uid, group, None, None
        self.sessions, self.next_sid = {}, 0

    def start(self, hub):
        super().start(hub)
        app = hub.app
        self.loop = app.loop
        uid = self.pi_uid
        if uid is None:
            try:
                uid = pwd.getpwnam("pi").pw_uid
            except KeyError:
                uid = -1   # no pi user: no helper can ever connect
        self.link = ShellLink(os.path.join(app.cfg.run, "shell"), uid, self._frame, self._gone, self.group)
        asyncio.run_coroutine_threadsafe(self.link.start(), self.loop)
        if getattr(app, "auth", None):
            app.auth.remote["shell"] = lambda: bool(self.sessions)

    def stop(self):   # loop thread
        auth = getattr(self.hub.app, "auth", None) if self.hub else None
        if auth:
            auth.remote.pop("shell", None)
        for s in list(self.sessions.values()):
            self._end(s, "shell turned off")
        if self.link:
            self.link.close()

    def routes(self):
        return [("GET", "ws", self.ws_route)]

    def status(self):
        return {"sessions": len(self.sessions), "max": self.max_sessions,
                "helper": bool(self.link and self.link.connected)}

    # ---- the helper (loop thread) ----
    def _frame(self, kind, sid, payload):
        s = self.sessions.get(sid)
        if not s:
            return
        if kind == b"D":
            s.buf += payload
            if len(s.buf) > self.hold_bytes:   # a page away or too slow: keep the newest output
                del s.buf[:-self.hold_bytes]
            s.wake.set()
        elif kind == b"X":
            self._end(s, payload.decode("utf-8", "replace") or "shell exited")

    def _gone(self):
        for s in list(self.sessions.values()):
            self._end(s, "shell helper stopped")

    # ---- sessions ----
    def _end(self, s, reason):
        if s.ended:
            return
        s.ended = reason
        self.sessions.pop(s.sid, None)
        for t in s.timers.values():
            t.cancel()
        try:
            self.link.send(b"K", s.sid)
        except HelperGone:
            pass
        if s.opened:
            secs = int(self.loop.time() - s.t0)
            self.hub.log("shell", "web shell closed after %ds: %s" % (secs, reason))
            log.info("web shell from %s closed after %ds: %s", s.addr, secs, reason)
        s.wake.set()   # the page's sender says why and closes

    def _idle(self, s):
        mins = self.get_settings()["idle_min"]
        left = s.last_in + mins * self.minute - self.loop.time()
        if left <= 0:
            self._end(s, "idle %d min" % mins)
        else:
            s.timers["idle"] = self.loop.call_later(left, self._idle, s)

    def _new(self, addr):
        """Reserve a session (no await before it: two pages racing can't both pass the limit)."""
        while True:
            self.next_sid = self.next_sid % 255 + 1   # rotate: a late frame for an ended id finds nothing
            if self.next_sid not in self.sessions:
                break
        s = self.sessions[self.next_sid] = Session(self.next_sid, addr, self.loop.time())
        return s

    @staticmethod
    def _size(c):
        v = c.get("size") if isinstance(c, dict) else None
        if (isinstance(v, list) and len(v) == 2 and all(type(x) is int and 1 <= x <= 1000 for x in v)):
            return ("%d %d" % tuple(v)).encode()
        return None

    @staticmethod
    def _json(m):
        try:
            c = json.loads(m[1:])
        except (ValueError, RecursionError):
            return {}
        return c if isinstance(c, dict) else {}

    # ---- the page ----
    async def _ctrl(self, sock, obj):
        await sock.send(CTRL + json.dumps(obj).encode())

    async def ws_route(self, req):
        proto = ws.csrf_protocol(req)
        if not proto:
            return Response.error(403)
        tok = dict(parse_qsl(req.query)).get("resume")
        s = None
        if tok:
            s = next((x for x in self.sessions.values() if hmac.compare_digest(x.token, tok)), None)
        elif len(self.sessions) >= self.max_sessions:
            return Response.error(409, "%d shells are open already" % self.max_sessions)
        elif not self.link.connected:
            return Response.error(503, "the shell helper is not running")
        else:
            s = self._new(client_ip(req))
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
        if tok and (s is None or s.ended):   # that session is over: the page must stop retrying
            await self._ctrl(sock, {"ended": "that session is over"})
            return await sock.close()
        if not tok:
            try:
                size = self._size(self._json(await asyncio.wait_for(sock.recv(), 10) or b""))
            except asyncio.TimeoutError:
                size = None
            if s.ended:
                return await sock.close()
            if not size:
                self._end(s, "no terminal size from the page")
                return await sock.close()
            try:
                self.link.send(b"O", s.sid, size)
            except HelperGone:
                self._end(s, "the shell helper is not running")
                await self._ctrl(sock, {"ended": s.ended})
                return await sock.close()
            s.opened = True
            self.hub.log("shell", "web shell opened from %s" % s.addr)
            log.info("web shell opened from %s", s.addr)
            self._idle(s)
        else:
            t = s.timers.pop("hold", None)
            if t:
                t.cancel()
            log.info("web shell from %s resumed", s.addr)
        old, s.sock = s.sock, sock
        if old:   # the page came back before its old connection was found dead
            old.abort()
        await self._ctrl(sock, {"token": s.token})
        out = self.loop.create_task(self._out(s, sock))
        try:
            await self._in(s, sock)
        finally:
            if s.ended and not out.done():   # let the sender tell the page why
                try:
                    await asyncio.wait_for(out, 5)
                except asyncio.TimeoutError:
                    pass
            out.cancel()
        if s.sock is sock:
            s.sock = None
            if not s.ended:   # a drop: the shell lives on for `hold` s, holding its output
                s.timers["hold"] = self.loop.call_later(self.hold, self._end, s, "connection lost")
            await sock.close()

    async def _out(self, s, sock):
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

    async def _in(self, s, sock):
        while not s.ended:
            m = await sock.recv()
            if m is None or s.ended:
                return
            try:
                if m[:1] == DATA and len(m) > 1:
                    s.last_in = self.loop.time()
                    self.link.send(b"I", s.sid, m[1:])
                elif m[:1] == CTRL:
                    c = self._json(m)
                    size = self._size(c)
                    if size:
                        self.link.send(b"R", s.sid, size)
                    if c.get("end") is True:
                        return self._end(s, "closed by the user")
            except HelperGone:
                return self._end(s, "shell helper stopped")


MODULE = Shell

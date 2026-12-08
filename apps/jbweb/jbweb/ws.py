"""Minimal RFC 6455 WebSocket server side: binary messages only, 4 KB max, no extensions."""
import asyncio
import base64
import hashlib
import struct
import time

from .http import Response, SECURITY

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX = 4096                     # largest message (and frame) accepted
CONT, TEXT, BIN, CLOSE, PING, PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class _Close(Exception):
    def __init__(self, code):
        self.code = code


def _key_ok(key):
    try:
        return len(base64.b64decode(key, validate=True)) == 16
    except (ValueError, TypeError):
        return False


def csrf_protocol(req):
    """The subprotocol "jbw.<csrf>" if the page offered it, else None (a 403): browsers can't add headers to a
    WebSocket, so the CSRF token rides here."""
    proto = "jbw." + req.session["csrf"]
    offered = [p.strip() for p in req.headers.get("sec-websocket-protocol", "").split(",")]
    return proto if proto in offered else None


async def accept(req, protocol):
    """Upgrade req to a WebSocket speaking `protocol` (which also carries the CSRF token), or a 400 Response."""
    h = req.headers
    offered = [p.strip() for p in h.get("sec-websocket-protocol", "").split(",")]
    key = h.get("sec-websocket-key", "")
    if (h.get("upgrade", "").lower() != "websocket"
            or "upgrade" not in [t.strip() for t in h.get("connection", "").lower().split(",")]
            or h.get("sec-websocket-version") != "13" or not _key_ok(key) or protocol not in offered):
        return Response.error(400)
    accept_val = base64.b64encode(hashlib.sha1(key.encode("latin-1") + GUID).digest()).decode()
    hdrs = [("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Accept", accept_val),
            ("Sec-WebSocket-Protocol", protocol)] + SECURITY
    req.writer.write(("HTTP/1.1 101 Switching Protocols\r\n" + "".join("%s: %s\r\n" % kv for kv in hdrs)
                      + "\r\n").encode("latin-1"))
    await req.writer.drain()
    return WebSocket(req.reader, req.writer)


class WebSocket:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.closed = False
        self.last_rx = time.monotonic()
        self.why = None       # how it closed, for the call log

    async def _frame(self):
        b0, b1 = await self.reader.readexactly(2)
        self.last_rx = time.monotonic()
        fin, rsv, op, masked, n = b0 & 0x80, b0 & 0x70, b0 & 0x0F, b1 & 0x80, b1 & 0x7F
        if rsv or not masked or op not in (CONT, TEXT, BIN, CLOSE, PING, PONG):
            raise _Close(1002)
        if op >= CLOSE and (not fin or n > 125):
            raise _Close(1002)
        if n == 126:
            n = struct.unpack(">H", await self.reader.readexactly(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", await self.reader.readexactly(8))[0]
        if n > MAX:
            raise _Close(1009)
        key = await self.reader.readexactly(4)
        data = await self.reader.readexactly(n)
        # unmask a whole frame at once: XOR as two big ints instead of a per-byte loop
        k = (key * (n // 4 + 1))[:n]
        data = (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(n, "big") if n else b""
        return bool(fin), op, data

    async def recv(self):
        """Next binary message, or None once closed (peer close, EOF or a protocol error we closed for)."""
        if self.closed:
            return None
        buf, started = bytearray(), False
        try:
            while True:
                fin, op, data = await self._frame()
                if op == PING:
                    await self._send(PONG, data)
                    continue
                if op == PONG:
                    continue
                if op == CLOSE:
                    self.why = self.why or "page closed it"
                    await self.close(1000)
                    return None
                if op == TEXT:
                    raise _Close(1003)
                if op == CONT and not started:
                    raise _Close(1002)
                if op == BIN and started:
                    raise _Close(1002)
                started = True
                buf += data
                if len(buf) > MAX:
                    raise _Close(1009)
                if fin:
                    return bytes(buf)
        except _Close as e:
            await self.close(e.code)
        except (asyncio.IncompleteReadError, ConnectionError) as e:
            self.why = self.why or "network dropped (%s)" % type(e).__name__
            self.closed = True
            self.writer.close()
        return None

    def _put(self, op, data):
        n = len(data)
        hdr = bytes([0x80 | op, n]) if n < 126 else bytes([0x80 | op, 126]) + struct.pack(">H", n) \
            if n < 65536 else bytes([0x80 | op, 127]) + struct.pack(">Q", n)
        self.writer.write(hdr + data)

    async def _send(self, op, data):
        self._put(op, data)
        await self.writer.drain()

    def write(self, data):
        """Queue a binary message without waiting for the link: the caller watches the transport's buffer."""
        if not self.closed:
            self._put(BIN, data)

    async def send(self, data):
        if not self.closed:
            try:
                await self._send(BIN, data)
            except ConnectionError:
                self.closed = True

    async def keepalive(self, every=5, dead=15):
        """Ping every `every` s; drop the connection once nothing has arrived for `dead` s (a half-open TCP
        never errors by itself). Needs someone in recv(), which also answers the browser's pongs."""
        while not self.closed:
            await asyncio.sleep(every)
            if self.closed:
                return
            if time.monotonic() - self.last_rx > dead:
                self.why = self.why or "page silent %ds (no pong)" % dead
                return self.abort()
            self.writer.write(bytes([0x80 | PING, 0]))   # no drain: a dead peer must not stall the watchdog

    def abort(self):
        """Drop the connection now, without a close handshake; a pending recv() returns None."""
        self.closed = True
        t = getattr(self.writer, "transport", None)
        if t:
            t.abort()
        else:
            self.writer.close()
        self.reader.feed_eof()

    async def close(self, code=1000):
        if self.closed:
            return
        self.closed = True
        try:
            await self._send(CLOSE, struct.pack(">H", code))
        except ConnectionError:
            pass
        self.writer.close()

"""A fake RFB (VNC) server for the P4 board's VNC viewer tests (p4sim): RFB 3.8, None or VNC authentication, a
ServerInit, then it records what the client sends. One client at a time, each served in its own thread; dial() connects
to a listening viewer instead (VNC's reverse connection). Rectangles
(raw, copyrect, ...) are built as bytes and sent with update(); pixels are RGB565 little-endian, the format the client
asks for. With cu set it offers ContinuousUpdates; update() syncs with a Fence (the client answers it in order, so
the update has been applied when it does)."""
import socket
import struct
import threading
import time
import zlib

# VNC authentication's response to the fixed challenge bytes(range(16)), by password (cut at 8, as VNC does)
VNC_VECTORS = {
    "cast": bytes.fromhex("c63c5039579edfc18acd05279cdc9074"),
    "castpass": bytes.fromhex("89b3d9b0afd843af9f6a5283284e996f"),
}
CHALLENGE = bytes(range(16))
SERVER_PIXFMT = bytes([32, 24, 0, 1, 0, 255, 0, 255, 0, 255, 16, 8, 0, 0, 0, 0])


class FakeRFB:
    def __init__(self, version=b"RFB 003.008\n", security=(1,), password=None, w=800, h=480, name=b"Fake PC"):
        self.version, self.security, self.password = version, tuple(security), password
        self.w, self.h, self.name = w, h, name
        self.silent = False   # accepts, never speaks
        self.name_len = None  # the ServerInit's name length, if not len(name) (a hostile server)
        self.reason_len = None   # the failed SecurityResult's reason length, if not its own (a hostile server)
        self.auto_update = None   # a callable: its rectangle answers each update request
        self.cu = False   # answers a SetEncodings with ContinuousUpdates (-313) with EndOfContinuousUpdates
        self.fences = 0
        self.txl = threading.Lock()
        self.msgs, self.connections, self.client, self.closed = [], 0, None, False
        self.zs = {}   # the connection's zlib streams: Tight 0-3, "zrle"
        self.ls = socket.socket()
        self.ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(4)
        self.port = self.ls.getsockname()[1]

    def start(self):
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def dial(self, port):
        """VNC's reverse connection: connects to a listening viewer (the board's Accept casts) and serves it as a
        client it had accepted."""
        c = socket.create_connection(("127.0.0.1", port), timeout=3)
        c.settimeout(None)
        self.connections += 1
        self.zs = {}
        self.client = c
        threading.Thread(target=self._serve, args=(c,), daemon=True).start()
        return self

    def close(self):
        self.closed = True
        try:
            self.ls.shutdown(socket.SHUT_RDWR)   # wakes accept(): a closed fd alone leaves it listening on Linux
        except OSError:
            pass
        try:
            self.ls.close()
        except OSError:
            pass
        self.drop()

    def drop(self):
        """Closes the client's connection."""
        c, self.client = self.client, None
        if c:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()

    def send(self, data, c=None):
        with self.txl:   # the test's thread and _serve's both send
            (c or self.client).sendall(data)

    @staticmethod
    def rect(x, y, w, h, enc, data=b""):
        return struct.pack(">HHHHi", x, y, w, h, enc) + data

    def raw(self, x, y, w, h, colour565):
        return self.rect(x, y, w, h, 0, struct.pack("<H", colour565) * (w * h))

    def copyrect(self, x, y, w, h, sx, sy):
        return self.rect(x, y, w, h, 1, struct.pack(">HH", sx, sy))

    def desktop_size(self, w, h):
        return self.rect(0, 0, w, h, -223)

    def last_rect(self):
        return self.rect(0, 0, 0, 0, -224)

    @staticmethod
    def compact(n):   # Tight's compact length: 7 bits per byte, the high bit says another follows; the third has 8
        b = bytes([n & 0x7F | (0x80 if n > 0x7F else 0)])
        if n > 0x7F:
            b += bytes([(n >> 7) & 0x7F | (0x80 if n > 0x3FFF else 0)])
        if n > 0x3FFF:
            b += bytes([n >> 14])
        return b

    def _deflate(self, stream, data):   # the stream's next bytes, sync-flushed (one compressobj per stream per connection)
        z = self.zs.setdefault(stream, zlib.compressobj())
        return z.compress(data) + z.flush(zlib.Z_SYNC_FLUSH)

    def tight_fill(self, x, y, w, h, c):
        return self.rect(x, y, w, h, 7, bytes([0x80]) + struct.pack("<H", c))

    def tight_basic(self, x, y, w, h, pixels, stream=0, palette=None, reset=0):
        """Tight basic: copy (no explicit filter) or palette (filter 1); reset: the streams (bits 0-3) reset first."""
        for i in range(4):
            if reset >> i & 1:
                self.zs.pop(i, None)
        ctl = stream << 4 | reset
        if palette is None:
            head, data = b"", b"".join(struct.pack("<H", p) for p in pixels)
        else:
            ctl |= 0x40
            head = bytes([1, len(palette) - 1]) + b"".join(struct.pack("<H", p) for p in palette)
            idx = [palette.index(p) for p in pixels]
            if len(palette) == 2:   # one bit per pixel, MSB first, rows padded to a byte
                data = b""
                for j in range(h):
                    row = idx[j * w:(j + 1) * w] + [0] * (-w % 8)
                    data += bytes(sum(b << (7 - k) for k, b in enumerate(row[i:i + 8])) for i in range(0, len(row), 8))
            else:
                data = bytes(idx)
        if len(data) >= 12:
            data = self._deflate(stream, data)
            data = self.compact(len(data)) + data
        return self.rect(x, y, w, h, 7, bytes([ctl]) + head + data)

    @staticmethod
    def jpeg(w, h, samp=0x22, nf=3):
        """The head of a baseline JPEG as p4sim's stand-in decoder reads it: SOI, an APP0, the SOF0 (w x h, nf components,
        the first sampled samp: 0x22 4:2:0, 0x21 4:2:2, 0x11 4:4:4), the start of a scan."""
        comps = b"".join(bytes([i + 1, samp if i == 0 else 0x11, min(i, 1)]) for i in range(nf))
        sof = b"\xff\xc0" + struct.pack(">HBHHB", 8 + 3 * nf, 8, h, w, nf) + comps
        return b"\xff\xd8" + b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof + b"\xff\xda\x00\x02" + bytes(8)

    def tight_jpeg(self, x, y, w, h, data=None, samp=0x22):   # p4sim's decoder paints its rows magenta and cyan
        data = self.jpeg(w, h, samp) if data is None else data
        return self.rect(x, y, w, h, 7, b"\x90" + self.compact(len(data)) + data)

    def zrle(self, x, y, w, h, tiles):
        """ZRLE: the tiles (each its subencoding byte and data), deflated on the connection's one stream."""
        data = self._deflate("zrle", b"".join(tiles))
        return self.rect(x, y, w, h, 16, struct.pack(">I", len(data)) + data)

    @staticmethod
    def _update(rects, n=None):
        return struct.pack(">xxH", len(rects) if n is None else n) + b"".join(rects)

    def update(self, *rects, n=None, wait=True):
        """A FramebufferUpdate (n rects, or the count given: LastRect); then a Fence request, whose answer says the
        update has been applied (the client asks for the next one at the header already)."""
        self.fences += 1
        tag = struct.pack(">I", self.fences)
        self.send(self._update(rects, n) + (struct.pack(">BxxxIB", 248, 0x80000000 | 4, 4) + tag if wait else b""))
        if wait:
            self.wait_for(lambda: ("fence", 4, tag) in self.msgs)

    def wait_for(self, pred, secs=3.0):
        deadline = time.monotonic() + secs
        while not pred() and time.monotonic() < deadline:
            time.sleep(0.02)
        return pred()

    def count(self, kind):
        return sum(1 for m in list(self.msgs) if m[0] == kind)

    def _accept(self):
        while not self.closed:
            try:
                c, _ = self.ls.accept()
            except OSError:
                return
            self.connections += 1
            self.zs = {}
            self.client = c
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    @staticmethod
    def _recv(c, n):
        b = b""
        while len(b) < n:
            d = c.recv(n - len(b))
            if not d:
                raise OSError("closed")
            b += d
        return b

    def _serve(self, c):
        r = lambda n: self._recv(c, n)
        try:
            if self.silent or not self.version.startswith(b"RFB "):
                if not self.silent:
                    c.sendall(self.version)
                while c.recv(4096):   # holds the line until the client or close() ends it
                    pass
                return
            c.sendall(self.version)
            self.msgs.append(("version", r(12)))
            c.sendall(bytes([len(self.security)]) + bytes(self.security))
            t = r(1)[0]
            self.msgs.append(("security", t))
            if t == 2:
                c.sendall(CHALLENGE)
                if r(16) != VNC_VECTORS.get((self.password or "")[:8]):
                    why = b"Authentication failed"
                    c.sendall(struct.pack(">II", 1, len(why) if self.reason_len is None else self.reason_len) + why)
                    return
            elif t != 1:
                return
            c.sendall(struct.pack(">I", 0))
            r(1)   # ClientInit
            c.sendall(struct.pack(">HH", self.w, self.h) + SERVER_PIXFMT + struct.pack(">I", len(self.name) if self.name_len is None else self.name_len) + self.name)
            while True:
                t = r(1)[0]
                if t == 0:
                    self.msgs.append(("pixfmt", r(19)[3:]))
                elif t == 2:
                    n = struct.unpack(">xH", r(3))[0]
                    self.msgs.append(("encodings", list(struct.unpack(">%di" % n, r(4 * n)))))
                    if self.cu and -313 in self.msgs[-1][1]:
                        self.send(b"\x96", c)
                elif t == 3:
                    self.msgs.append(("update",) + struct.unpack(">BHHHH", r(9)))
                    if self.auto_update:
                        self.send(self._update([self.auto_update()]), c)
                elif t == 150:   # EnableContinuousUpdates; an off is answered with EndOfContinuousUpdates
                    self.msgs.append(("cu",) + struct.unpack(">BHHHH", r(9)))
                    if not self.msgs[-1][1]:
                        self.send(b"\x96", c)
                elif t == 248:   # a Fence's answer
                    flags, n = struct.unpack(">xxxIB", r(8))
                    self.msgs.append(("fence", flags, r(n)))
                elif t == 4:
                    down, key = struct.unpack(">BxxI", r(7))
                    self.msgs.append(("key", down, key))
                elif t == 5:
                    self.msgs.append(("pointer",) + struct.unpack(">BHH", r(5)))
                elif t == 6:
                    r(struct.unpack(">xxxI", r(7))[0])   # ClientCutText: skipped
                else:
                    return
        except OSError:
            pass
        finally:
            if self.client is c:
                self.client = None
            c.close()

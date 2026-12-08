"""Minimal HTTP/1.1 over asyncio streams: request head/body parsing and responses."""
import asyncio
import json
import re
from urllib.parse import unquote

MAX_HEAD = 8 * 1024
MAX_BODY = 64 * 1024
PIECE = 64 * 1024
# the WebDAV verbs reach only /dav/ (server.py); everywhere else they are 405
METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PROPFIND", "PROPPATCH", "MKCOL", "MOVE", "COPY",
           "LOCK", "UNLOCK")
REASONS = {100: "Continue", 200: "OK", 201: "Created", 204: "No Content", 206: "Partial Content", 207: "Multi-Status",
           304: "Not Modified", 400: "Bad Request", 401: "Unauthorized",
           403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 408: "Request Timeout", 409: "Conflict",
           411: "Length Required", 412: "Precondition Failed", 413: "Content Too Large", 415: "Unsupported Media Type",
           416: "Range Not Satisfiable", 421: "Misdirected Request",
           429: "Too Many Requests", 431: "Request Header Fields Too Large",
           500: "Internal Server Error", 501: "Not Implemented", 502: "Bad Gateway", 503: "Service Unavailable",
           507: "Insufficient Storage"}
SECURITY = [
    ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; "
     "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
]
_TOKEN = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


class HTTPError(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


class Request:
    def __init__(self, method, path, query, version, headers, peer):
        self.method, self.path, self.query, self.version = method, path, query, version
        self.headers, self.peer = headers, peer
        self.body = b""
        self.body_read = False
        self.session = None
        self.reader = self.writer = None
        self.local = None   # (addr, port) of the socket it came in on (server.py)

    @property
    def keep_alive(self):
        return self.version == "HTTP/1.1" and self.headers.get("connection", "").lower() != "close"

    def json(self):
        try:
            return json.loads(self.body)
        except (ValueError, RecursionError):
            raise HTTPError(400)


def parse_head(data, peer=None):
    """Parse request line + headers (without the final CRLF CRLF). Raises HTTPError(400)."""
    lines = data.split(b"\r\n")
    if any(b"\r" in ln or b"\n" in ln or b"\x00" in ln for ln in lines):  # bare CR/LF or NUL
        raise HTTPError(400)
    parts = lines[0].split(b" ")
    if len(parts) != 3 or parts[0].decode("latin-1") not in METHODS:
        raise HTTPError(400)
    method, target, version = (p.decode("latin-1") for p in parts)
    if version not in ("HTTP/1.0", "HTTP/1.1") or not target.startswith("/"):
        raise HTTPError(400)
    raw_path, _, query = target.partition("?")
    try:
        path = unquote(raw_path, errors="strict")
    except UnicodeDecodeError:
        raise HTTPError(400)
    if "\x00" in path or "\\" in path or ".." in path.split("/") or any(ord(c) < 32 for c in path):
        raise HTTPError(400)
    headers = {}
    for ln in lines[1:]:
        name, colon, value = ln.partition(b":")
        if not colon or not _TOKEN.fullmatch(name):  # also rejects obs-fold continuation lines
            raise HTTPError(400)
        k = name.decode().lower()
        if k in headers and k in ("content-length", "host", "transfer-encoding"):
            raise HTTPError(400)
        headers[k] = value.strip().decode("latin-1")
    if "transfer-encoding" in headers and "content-length" in headers:  # smuggling shape
        raise HTTPError(400)
    return Request(method, path, query, version, headers, peer)


async def read_head(reader, timeout, idle=None):
    """Read one request head within `timeout`. With `idle`, first wait that long for the first
    byte (keep-alive). Returns None on clean EOF or idle timeout before any byte."""
    first = b""
    if idle is not None:
        try:
            first = await asyncio.wait_for(reader.read(1), idle)
        except asyncio.TimeoutError:
            return None
        if not first:
            return None
    try:
        data = first + await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
    except asyncio.IncompleteReadError as e:
        if not e.partial and not first:
            return None
        raise HTTPError(400)
    except asyncio.LimitOverrunError:
        raise HTTPError(431)
    except asyncio.TimeoutError:
        raise HTTPError(408)
    if len(data) > MAX_HEAD:
        raise HTTPError(431)
    return data[:-4]


async def read_body(reader, req, cap, timeout):
    if "transfer-encoding" in req.headers:
        raise HTTPError(411)
    cl = req.headers.get("content-length", "0")
    if not cl.isdigit() or not cl.isascii():
        raise HTTPError(400)
    n = int(cl)
    if n > cap:
        raise HTTPError(413)
    req.body_read = True
    if n:
        try:
            req.body = await asyncio.wait_for(reader.readexactly(n), timeout)
        except asyncio.TimeoutError:
            raise HTTPError(408)
        except asyncio.IncompleteReadError:
            raise HTTPError(400)


async def iter_body(reader, req, cap, timeout, writer=None):
    """The request body in pieces of at most PIECE bytes, never all of it in memory: Content-Length or chunked.
    req.body_read turns true only once the whole body is read (else the connection is not reused). Answers
    Expect: 100-continue on writer. HTTPError 413 past cap, 400 on a short or malformed body, 408 on a stall."""
    te = req.headers.get("transfer-encoding")
    cl = req.headers.get("content-length")
    if te is None:
        cl = cl or "0"
        if not cl.isdigit() or not cl.isascii():
            raise HTTPError(400)
        if int(cl) > cap:
            raise HTTPError(413)
    elif te.lower() != "chunked":
        raise HTTPError(501)
    if writer is not None and req.headers.get("expect", "").lower() == "100-continue":
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")

    async def take(n):
        try:
            got = await asyncio.wait_for(reader.read(min(n, PIECE)), timeout)
        except asyncio.TimeoutError:
            raise HTTPError(408)
        if not got:
            raise HTTPError(400)
        return got

    async def line():
        try:
            return await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout)
        except asyncio.TimeoutError:
            raise HTTPError(408)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            raise HTTPError(400)

    if te is None:
        left = int(cl)
        while left:
            piece = await take(left)
            left -= len(piece)
            yield piece
    else:
        total = 0
        while True:
            raw = (await line()).split(b";")[0].strip()
            if not re.fullmatch(rb"[0-9A-Fa-f]{1,15}", raw):
                raise HTTPError(400)
            size = int(raw, 16)
            if not size:
                while await line() != b"\r\n":   # trailers
                    pass
                break
            total += size
            if total > cap:
                raise HTTPError(413)
            while size:
                piece = await take(size)
                size -= len(piece)
                yield piece
            if await line() != b"\r\n":
                raise HTTPError(400)
    req.body_read = True


class Response:
    def __init__(self, status=200, body=b"", ctype=None, headers=(), file=None):
        self.status, self.body, self.ctype, self.headers = status, body, ctype, list(headers)
        self.file = file   # (fd, offset, length): sent after the head by server.py, which closes the fd

    @classmethod
    def json(cls, obj, status=200, headers=()):
        return cls(status, json.dumps(obj).encode(), "application/json", headers)

    @classmethod
    def error(cls, status, msg=None):
        return cls.json({"error": msg or REASONS.get(status, "error")}, status)

    @classmethod
    def redirect(cls, location, status=303):
        return cls(status, b"", None, [("Location", location)])

    def encode(self, keep_alive, head_only=False):
        h = ["HTTP/1.1 %d %s" % (self.status, REASONS.get(self.status, "Unknown"))]
        if self.ctype:
            h.append("Content-Type: " + self.ctype)
        h += ["%s: %s" % kv for kv in SECURITY + self.headers]
        if self.status != 304:
            h.append("Content-Length: %d" % (self.file[2] if self.file else len(self.body)))
        h.append("Connection: " + ("keep-alive" if keep_alive else "close"))
        out = ("\r\n".join(h) + "\r\n\r\n").encode("latin-1")
        return out if head_only or self.status == 304 else out + self.body

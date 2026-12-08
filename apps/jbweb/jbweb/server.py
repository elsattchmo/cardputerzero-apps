"""asyncio HTTP server: route table with auth/csrf flags, static SPA shell, SSE, AP-aware binding."""
import asyncio
import fcntl
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import stat
import struct

from . import __version__, tls
from .config import PORT
from .ctl import CtlDown, parse_status
from .http import (MAX_BODY, MAX_HEAD, SECURITY, HTTPError, Response, parse_head,
                   read_body, read_head)
from .modules import edition
from .modules.health import PATHS, _num, read_battery
from .devctl import power_source
from .netstate import Net

log = logging.getLogger("jbweb")

LOOPBACK = "127.0.0.1"
DEFAULT_SUBNET = "10.77.0.0/24"
PAN_IF, PAN_GW = "pan0", "10.78.0.1"   # jbweb-btd's Bluetooth network (btd.py)
SSE_MAX = 8
SSE_BUF = 64 * 1024
BIND_EVERY = 5.0
# connection caps: loopback (Tailscale serve, local) has its own budget so a hotspot flood can't starve it
MAX_LOOPBACK_CONNS = 16
MAX_OTHER_CONNS = 32
MAX_CONNS_PER_IP = 8
_EVENT = re.compile(r"[A-Za-z0-9_.-]+")
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
        ".png": "image/png", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8",
        ".woff2": "font/woff2"}
UNSAFE = ("POST", "PUT", "DELETE")


class Route:
    def __init__(self, handler, auth, csrf, max_body, host, stream=False):
        self.handler, self.auth, self.csrf, self.max_body, self.host, self.stream = handler, auth, csrf, max_body, host, stream


def host_ok(host, gateway=None):
    """DNS-rebinding defence: only the names this hub is really served under."""
    h = host.lower()
    name, _, port = h.rpartition(":")
    if not name or not port.isdigit():
        name = h
    return name in ("127.0.0.1", "localhost", gateway or "10.77.0.1", PAN_GW) or name.endswith(".ts.net")


def iface_v4(name):
    """The interface's IPv4 address (SIOCGIFADDR), None if it has none or is not there."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))[20:24])
    except OSError:
        return None


class App:
    def __init__(self, store, ctl, modules_dir, static_dir, cfg):
        self.store, self.ctl, self.modules_dir, self.static_dir, self.cfg = store, ctl, modules_dir, static_dir, cfg
        self.port = getattr(cfg, "port", PORT)
        self.routes = {}       # path -> {method: Route}
        self.servers = {}      # host -> asyncio.Server
        # https on the hotspot: phones allow the microphone only on a secure page
        self.tls_port = getattr(cfg, "tls_port", None)
        self.tls = None        # ssl.SSLContext once a certificate loaded
        self.tls_servers = {}  # host -> asyncio.Server
        self.tls_gw = False    # gateway the certificate was last checked for; False: never
        self.sse = set()       # StreamWriters of connected event clients
        self.conns = {}        # peer ip -> open connections
        self.other_conns = 0   # open non-loopback connections
        self.loop = None
        self.interval_mult = 1  # battery saver: module intervals are multiplied by this (see Hub.every)
        self.gateway = None    # last hotspot gateway seen from jumpboxd
        self.pan_addr = lambda: iface_v4(PAN_IF)   # the Bluetooth network's gateway while it is up (tests replace it)
        self.battery_path = PATHS["battery"]
        self.eth_path = "/sys/class/net/eth0"  # the Home page's Ethernet tile
        self.net = Net(lambda: iface_v4("wlan0"))   # cp0's own Wi-Fi, Tailscale and internet (netstate.py)
        self.header_timeout, self.idle_timeout, self.body_timeout = 10.0, 30.0, 60.0
        self.heartbeat = 25.0
        self.dav = None        # async handler(req) for /dav/ while the Files module has WebDAV on (jbweb/dav.py)
        # auth.Auth plugs in real sessions; until then auth=True routes get 401 and unsafe csrf routes 403
        self.authenticate = lambda req: None          # -> session or None
        self.check_csrf = lambda req: False           # -> bool
        self.is_elevated = lambda req: False          # -> bool, recent password re-entry (auth.Auth plugs in)
        self.route("GET", "/api/ping", self._ping, auth=False)
        self.route("GET", "/api/tls/cert", self._tls_cert, auth=False)
        self.route("GET", "/api/status", self._status)
        self.route("GET", "/api/events", self._events)

    def route(self, method, path, handler, auth=True, csrf=True, max_body=MAX_BODY, host=None, stream=False):
        """host: check the Host header (default: on for auth routes). stream: the handler reads req.reader
        itself (big uploads); the body is not buffered here."""
        self.routes.setdefault(path, {})[method] = Route(handler, auth, csrf, max_body,
                                                         auth if host is None else host, stream)

    # ---- serving / binding ----
    async def _listen(self, host, secure=False):
        if not secure:
            return await asyncio.start_server(self._conn, host, self.port, limit=MAX_HEAD)
        # shortcut: a connection counts toward the caps only after its handshake (asyncio does it first),
        # bounded by the header timeout; move the handshake into _conn (loop.start_tls) if floods show up
        return await asyncio.start_server(self._conn, host, self.tls_port, limit=MAX_HEAD, ssl=self.tls,
                                          ssl_handshake_timeout=self.header_timeout)

    async def _bind(self, servers, host, secure):
        port = self.tls_port if secure else self.port
        try:
            srv = servers[host] = await self._listen(host, secure)
        except OSError as e:
            log.warning("bind %s:%d failed: %s", host, port, e)
            return
        if secure:
            self.tls_port = srv.sockets[0].getsockname()[1]  # resolves port 0 in tests
        log.info("bound %s:%d", host, self.tls_port if secure else port)

    def _load_tls(self, gateway):
        """Make sure the certificate names this gateway and load it. Blocking. Never raises: no certificate, http only."""
        try:
            crt, key = tls.ensure(self.cfg.etc, gateway)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(crt, key)
            if self.tls:  # the live listeners hold this context: give them the new certificate too
                self.tls.load_cert_chain(crt, key)
                return self.tls
            return ctx
        except Exception as e:
            log.warning("https off, certificate not loaded: %s", e)
            return self.tls

    async def _check_tls(self, gateway):
        """At start (gateway None) and whenever the hotspot gateway changes; a failure retries only then."""
        # shortcut: the 30-day renewal runs at these checks and restarts only; add a daily check if uptimes reach years
        if self.tls_port is None or (self.tls_gw is not False and gateway in (None, self.tls_gw)):
            return
        self.tls_gw = gateway
        self.tls = await asyncio.get_running_loop().run_in_executor(None, self._load_tls, gateway)
        if self.tls and LOOPBACK not in self.tls_servers:
            await self._bind(self.tls_servers, LOOPBACK, True)

    async def start(self):
        self.loop = asyncio.get_running_loop()
        srv = await self._listen(LOOPBACK)
        self.port = srv.sockets[0].getsockname()[1]  # resolves port 0 in tests
        self.servers[LOOPBACK] = srv
        await self._check_tls(None)

    async def serve(self):
        await self.start()
        while True:
            try:
                await self.check_binds()
            except Exception:
                log.exception("bind check failed")
            await asyncio.sleep(BIND_EVERY)

    async def close(self):
        for srv in list(self.servers.values()) + list(self.tls_servers.values()):
            srv.close()
        self.servers.clear()
        self.tls_servers.clear()
        for w in list(self.sse):
            w.transport.abort()

    def bound_hosts(self):
        return set(self.servers)

    def _hotspot_addr(self):
        """Gateway (first host of jumpboxd's subnet) while the AP is up, else None. Blocking."""
        try:
            ok, st = self.ctl.cmd("status")
            if not ok or parse_status(st).get("ap") != 1:
                return None
            ok, sub = self.ctl.cmd("get subnet")
            return str(ipaddress.ip_network(sub.strip() if ok else DEFAULT_SUBNET).network_address + 1)
        except (CtlDown, ValueError):
            return None

    async def check_binds(self):
        want = await asyncio.get_running_loop().run_in_executor(None, self._hotspot_addr)
        if want:
            self.gateway = want
        await self._check_tls(want)
        # http also on the Bluetooth network's gateway; https stays hotspot-only (the certificate names that address)
        pan = PAN_GW if self.pan_addr() == PAN_GW else None
        for servers, secure in ((self.servers, False), (self.tls_servers, True)):
            hosts = {h for h in (want, None if secure else pan) if h}
            for host in [h for h in servers if h != LOOPBACK and h not in hosts]:
                servers.pop(host).close()  # existing connections stay open
                log.info("unbound %s:%d", host, self.tls_port if secure else self.port)
            for host in sorted(hosts):
                if host not in servers and (self.tls or not secure):
                    await self._bind(servers, host, secure)

    # ---- connection ----
    async def _conn(self, reader, writer):
        peer = writer.get_extra_info("peername")
        ip = peer[0] if peer else "?"
        local = ip == LOOPBACK
        n = self.conns.get(ip, 0)
        if (n >= MAX_LOOPBACK_CONNS if local else
                n >= MAX_CONNS_PER_IP or self.other_conns >= MAX_OTHER_CONNS):
            writer.transport.abort()
            return
        self.conns[ip] = n + 1
        self.other_conns += not local
        try:
            await self._serve_conn(reader, writer, peer)
        finally:
            self.other_conns -= not local
            self.conns[ip] -= 1
            if not self.conns[ip]:
                del self.conns[ip]

    async def _serve_conn(self, reader, writer, peer):
        first = True
        try:
            while True:
                req = None
                try:
                    head = await read_head(reader, self.header_timeout,
                                           None if first else self.idle_timeout)
                    if head is None:
                        return
                    req = parse_head(head, peer)
                    req.reader, req.writer = reader, writer
                    req.local = writer.get_extra_info("sockname")
                    resp = await self._dispatch(req)
                except HTTPError as e:
                    writer.write(Response.error(e.status).encode(False))
                    await writer.drain()
                    return
                except (ConnectionError, asyncio.IncompleteReadError):
                    return
                except Exception:
                    log.exception("handler failed: %s", req and req.path)
                    writer.write(Response.error(500).encode(False))
                    await writer.drain()
                    return
                if resp is None:  # handler owned the connection (SSE)
                    return
                body_left = not req.body_read and ("transfer-encoding" in req.headers
                                                   or req.headers.get("content-length", "0") != "0")
                keep = req.keep_alive and not body_left
                writer.write(resp.encode(keep, head_only=req.method == "HEAD"))
                if resp.file:
                    try:
                        if req.method != "HEAD":
                            await self._send_file(writer, *resp.file)
                    finally:
                        os.close(resp.file[0])
                await writer.drain()
                if not keep:
                    return
                first = False
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def _send_file(self, writer, fd, offset, length):
        """Stream length bytes of fd from offset, a piece at a time (reads off the loop: a USB stick can be slow)."""
        loop = asyncio.get_running_loop()
        while length:
            piece = await loop.run_in_executor(None, os.pread, fd, min(length, 256 * 1024), offset)
            if not piece:   # the file shrank under us: the promised length can't be kept, end the connection
                raise ConnectionError("file shrank")
            writer.write(piece)
            await writer.drain()
            offset += len(piece)
            length -= len(piece)

    async def _dispatch(self, req):
        if req.path == "/dav" or req.path.startswith("/dav/"):
            if not self.dav:
                return Response.error(404)
            if not host_ok(req.headers.get("host", ""), self.gateway):
                return Response.error(421)
            return await self.dav(req)
        if req.path == "/" and req.method == "OPTIONS" and self.dav:   # Windows' WebDAV redirector asks the server root first
            return Response(200, b"", None, [("DAV", "1, 2"), ("MS-Author-Via", "DAV"), ("Allow", "OPTIONS, GET, HEAD")])
        if not req.path.startswith("/api/"):
            if req.method not in ("GET", "HEAD"):
                return Response.error(405)
            return self._static(req)
        methods = self.routes.get(req.path) or self.routes.get(re.sub(r"/[0-9]+/", "/*/", req.path))  # /api/jobs/<id>/report
        if not methods:
            return Response.error(404)
        r = methods.get(req.method)
        if not r:
            return Response.error(405)
        if r.host and not host_ok(req.headers.get("host", ""), self.gateway):
            return Response.error(421)
        if r.auth:
            req.session = self.authenticate(req)
            if req.session is None:
                return Response.error(401)
        if r.csrf and req.method in UNSAFE and not self.check_csrf(req):
            return Response.error(403, "csrf")
        if not r.stream:
            await read_body(req.reader, req, r.max_body, self.body_timeout)
        res = r.handler(req)
        return await res if asyncio.iscoroutine(res) else res

    # ---- static ----
    def _static(self, req):
        if req.path == "/":
            rel, cache = "index.html", "no-cache"
        elif req.path.startswith("/static/"):
            # no-cache = revalidate by ETag every load (cheap 304), so an update is never masked by a stale script
            rel, cache = req.path[len("/static/"):], "no-cache"
        else:
            return Response.error(404)
        ctype = MIME.get(os.path.splitext(rel)[1])
        if not ctype or any(not s or s.startswith(".") for s in rel.split("/")):
            return Response.error(404)
        root = os.path.realpath(self.static_dir)
        full = os.path.realpath(os.path.join(root, rel))
        if not full.startswith(root + os.sep):
            return Response.error(404)
        try:
            with open(full, "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode):
                    return Response.error(404)
                body = f.read()
        except OSError:
            return Response.error(404)
        etag = '"%s"' % hashlib.sha1(body).hexdigest()[:16]
        hdrs = [("ETag", etag), ("Cache-Control", cache)]
        if req.headers.get("if-none-match") == etag:
            return Response(304, b"", None, hdrs)
        return Response(200, body, ctype, hdrs)

    # ---- API ----
    def _ping(self, req):
        out = {"ok": True, "version": __version__}
        # tailscale serve proxies from loopback, adds X-Forwarded-For and keeps the MagicDNS Host
        host = req.headers.get("host", "").lower().partition(":")[0]
        if req.peer and req.peer[0] == LOOPBACK and req.headers.get("x-forwarded-for") and host.endswith(".ts.net"):
            out["via"] = "tailscale"
        return Response.json(out)

    def _tls_cert(self, req):
        """The public certificate, for "Trust this JumpBox" on a phone."""
        try:
            with open(os.path.join(self.cfg.etc, "tls.crt"), "rb") as f:
                body = f.read()
        except OSError:
            return Response.error(404)
        name = re.sub(r"[^A-Za-z0-9-]", "-", socket.gethostname())
        return Response(200, body, "application/x-x509-ca-cert",
                        [("Content-Disposition", 'attachment; filename="jumpbox-%s.crt"' % name)])

    def _eth(self):
        """{up, speed Mbit/s or None} for eth0, None without one."""
        def rd(name):
            with open(os.path.join(self.eth_path, name)) as f:
                return f.read().strip()
        try:
            up = rd("operstate") == "up"
        except OSError:
            return None
        try:
            speed = int(rd("speed"))   # EINVAL while the link is down
        except (OSError, ValueError):
            speed = None
        return {"up": up, "speed": speed if speed and speed > 0 else None}

    def net_state(self):
        """netstate.Net's dict (blocking): /api/status and the JumpBox module's published status carry it."""
        return self.net.get(self.ctl, bool((self._eth() or {}).get("up")))

    async def _status(self, req):
        more = {"battery": _num(read_battery(self.battery_path)["capacity"]), "version": __version__, "edition": edition(),
                "host": socket.gethostname(), "eth": self._eth(), "fw": getattr(self, "fw_badge", None),
                "power": power_source(read_battery(self.battery_path))}
        if getattr(self, "fw_conn", None):
            more["you"] = self.fw_conn(req)   # the header's "via" pill
        loop = asyncio.get_running_loop()
        more["net"] = await loop.run_in_executor(None, self.net_state)
        try:
            ok, rest = await loop.run_in_executor(None, self.ctl.cmd, "status")
        except CtlDown:
            return Response.json(dict(more, service="down"))
        if not ok:
            return Response.json(dict(more, service="error", err=rest))
        return Response.json(dict(parse_status(rest), service="up", **more))

    # ---- SSE ----
    async def _events(self, req):
        if len(self.sse) >= SSE_MAX:
            return Response.error(503, "too many event clients")
        w = req.writer
        hdrs = [("Content-Type", "text/event-stream"), ("Cache-Control", "no-store")] + SECURITY
        w.write(("HTTP/1.1 200 OK\r\n" + "".join("%s: %s\r\n" % kv for kv in hdrs)
                 + "Connection: close\r\n\r\n").encode("latin-1"))
        self.sse.add(w)
        try:
            while not w.is_closing():
                try:
                    if not await asyncio.wait_for(req.reader.read(512), self.heartbeat):
                        break  # client went away
                except asyncio.TimeoutError:
                    self._send(w, b": hb\n\n")
        finally:
            self.sse.discard(w)
        return None

    def _send(self, w, msg):
        if w.transport.get_write_buffer_size() > SSE_BUF:  # slow client: drop it
            self.sse.discard(w)
            w.transport.abort()
        else:
            w.write(msg)

    def publish_threadsafe(self, event, data):
        """publish() from any thread."""
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self.publish, event, data)

    def publish(self, event, data):
        """Fan out one event. Call on the loop thread; other threads use publish_threadsafe()."""
        if not _EVENT.fullmatch(event):
            raise ValueError("bad event name")
        if not self.sse:
            return
        msg = ("event: %s\ndata: %s\n\n" % (event, json.dumps(data))).encode()
        for w in list(self.sse):
            self._send(w, msg)

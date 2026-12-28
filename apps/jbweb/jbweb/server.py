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
from .auth import via_serve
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


def host_ok(host, gateway=None, phone=(), web_name=None):
    """DNS-rebinding defence: only the names this hub is really served under (phone: cp0's addresses on the phone's links)."""
    h = host.lower()
    name, _, port = h.rpartition(":")
    if not name or not port.isdigit():
        name = h
    own = socket.gethostname().split(".")[0].lower()   # no public DNS name can be these: one label, or mDNS's .local
    return name in (own, own + ".local", web_name or own, (web_name or own) + ".local", "127.0.0.1", "localhost", gateway or "10.77.0.1", PAN_GW) or name in phone or name.endswith(".ts.net")


def iface_v4(name):
    """The interface's IPv4 address (SIOCGIFADDR), None if it has none or is not there."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))[20:24])
    except OSError:
        return None


def phone_v4(ctl):
    """cp0's IPv4 addresses on the phone's links: the guard's phone zone (an unbridged bnep*, wlan0 on the phone's
    hotspot). None when jumpboxd can't say (down, busy): the caller keeps what it has. Blocking."""
    try:
        ok, text = ctl.cmd("fw status")
    except CtlDown:
        return None
    if not ok:
        return None
    zones = dict(w.split("/", 1) for w in (re.search(r"(?:^|\s)zones=(\S+)", text or "") or [None, ""])[1].split(",")
                 if "/" in w)
    names = set()
    for pat in zones.get("phone", "-").split("+"):
        if pat.endswith("*"):   # a bnep port of pan0 is cp0's own Bluetooth network, not the phone
            names |= {n for n in os.listdir("/sys/class/net") if n.startswith(pat[:-1])
                      and not os.path.exists("/sys/class/net/%s/master" % n)}
        elif pat != "-":
            names.add(pat)
    return {a for a in map(iface_v4, names) if a}


class App:
    def __init__(self, store, ctl, modules_dir, static_dir, cfg):
        self.store, self.ctl, self.modules_dir, self.static_dir, self.cfg = store, ctl, modules_dir, static_dir, cfg
        self.port = getattr(cfg, "port", PORT)
        self.routes = {}       # path -> {method: Route}
        self.servers = {}      # host -> asyncio.Server
        self.short_port = getattr(cfg, "short_port", None)
        self.short_servers = {}   # host -> asyncio.Server on short_port, never on loopback
        self.short_failed = set()   # hosts whose short_port was refused (another web server has it): logged once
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
        self.web_name = None   # <web_name>.local is the web address (JumpBox's setting, else the hostname); None: not read yet
        self.tls_name = None   # the one the certificate was last checked for
        self.gateway = None    # last hotspot gateway seen from jumpboxd
        self.pan_addr = lambda: iface_v4(PAN_IF)   # the Bluetooth network's gateway while it is up (tests replace it)
        self.phone_addrs = lambda: phone_v4(self.ctl)   # cp0 on the phone's tether or hotspot (tests replace it)
        self.phone_hosts = set()   # the ones bound now: allowed as Host
        self.battery_path = PATHS["battery"]
        self.eth_path = "/sys/class/net/eth0"  # the Home page's Ethernet tile
        self.net = Net(lambda: iface_v4("wlan0"))   # cp0's own Wi-Fi, Tailscale and internet (netstate.py)
        self.header_timeout, self.idle_timeout, self.body_timeout = 10.0, 30.0, 60.0
        self.heartbeat = 25.0
        self.dav = None        # async handler(req) for /dav/ while the Files module has WebDAV on (jbweb/dav.py)
        self.transfers = 0     # file downloads and uploads in progress (the setup module's busy signal)
        # auth.Auth plugs in real sessions; until then auth=True routes get 401 and unsafe csrf routes 403
        self.authenticate = lambda req: None          # -> session or None
        self.check_csrf = lambda req: False           # -> bool
        self.is_elevated = lambda req: False          # -> bool, recent password re-entry (auth.Auth plugs in)
        self.route("GET", "/api/ping", self._ping, auth=False)
        self.route("GET", "/api/tls/cert", self._tls_cert, auth=False)
        self.route("GET", "/api/status", self._status)
        self.route("GET", "/api/events", self._events)
        self.route("GET", "/api/ui/tabs", self._tabs_get)
        self.route("POST", "/api/ui/tabs", self._tabs_set)

    def route(self, method, path, handler, auth=True, csrf=True, max_body=MAX_BODY, host=None, stream=False):
        """host: check the Host header (default: on for auth routes). stream: the handler reads req.reader
        itself (big uploads); the body is not buffered here."""
        self.routes.setdefault(path, {})[method] = Route(handler, auth, csrf, max_body,
                                                         auth if host is None else host, stream)

    # ---- serving / binding ----
    async def _listen(self, host, secure=False, port=None):
        if not secure:
            return await asyncio.start_server(self._conn, host, self.port if port is None else port, limit=MAX_HEAD)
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

    async def _bind_short(self, hosts):
        """http://<hostname>.local without a port: short_port on the same addresses as http (not on loopback)."""
        if self.short_port is None:
            return
        for host in set(self.short_servers) - hosts:
            self.short_servers.pop(host).close()
        self.short_failed &= hosts
        for host in sorted(hosts - set(self.short_servers)):
            try:
                self.short_servers[host] = await self._listen(host, port=self.short_port)
                self.short_failed.discard(host)
            except OSError as e:
                if host not in self.short_failed:
                    log.warning("bind %s:%d failed: %s", host, self.short_port, e)
                self.short_failed.add(host)

    def _load_tls(self, gateway):
        """Make sure the certificate names this gateway and load it. Blocking. Never raises: no certificate, http only."""
        try:
            crt, key = tls.ensure(self.cfg.etc, gateway, self.web_name)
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
        """At start (gateway None) and whenever the hotspot gateway or the web name changes; a failure retries only then."""
        # shortcut: the 30-day renewal runs at these checks and restarts only; add a daily check if uptimes reach years
        if self.tls_port is None or (self.tls_gw is not False and gateway in (None, self.tls_gw) and self.web_name == self.tls_name):
            return
        self.tls_gw, self.tls_name = gateway or self.tls_gw or None, self.web_name
        self.tls = await asyncio.get_running_loop().run_in_executor(None, self._load_tls, gateway)
        if self.tls and LOOPBACK not in self.tls_servers:
            await self._bind(self.tls_servers, LOOPBACK, True)

    async def start(self):
        self.loop = asyncio.get_running_loop()
        srv = await self._listen(LOOPBACK)
        self.port = srv.sockets[0].getsockname()[1]  # resolves port 0 in tests
        self.servers[LOOPBACK] = srv
        if self.tls_port is not None:   # the certificate names it
            await self._read_web_name()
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
        for srv in [*self.servers.values(), *self.tls_servers.values(), *self.short_servers.values()]:
            srv.close()
        self.servers.clear()
        self.short_servers.clear()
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

    async def _read_web_name(self):
        def read():
            try:
                ok, name = self.ctl.cmd("get web_name")
            except CtlDown:
                return self.web_name
            name = name.strip() if ok else "-"   # an older jumpboxd: no such setting
            return name if name not in ("", "-") else socket.gethostname().split(".")[0].lower()
        self.web_name = await asyncio.get_running_loop().run_in_executor(None, read)

    async def check_binds(self):
        await self._read_web_name()
        want = await asyncio.get_running_loop().run_in_executor(None, self._hotspot_addr)
        phone = await asyncio.get_running_loop().run_in_executor(None, self.phone_addrs)
        if phone is None:   # jumpboxd didn't answer this time: no flapping
            phone = set(self.phone_hosts)
        if want:
            self.gateway = want
        await self._check_tls(want)
        # http also on the Bluetooth network's gateway; https stays hotspot-only (the certificate names that address)
        pan = PAN_GW if self.pan_addr() == PAN_GW else None
        for servers, secure in ((self.servers, False), (self.tls_servers, True)):
            hosts = {h for h in (want, None if secure else pan) if h} | (set() if secure else phone - {want})
            for host in [h for h in servers if h != LOOPBACK and h not in hosts]:
                servers.pop(host).close()  # existing connections stay open
                log.info("unbound %s:%d", host, self.tls_port if secure else self.port)
            for host in sorted(hosts):
                if host not in servers and (self.tls or not secure):
                    await self._bind(servers, host, secure)
        self.phone_hosts = set(phone) & set(self.servers)
        await self._bind_short(set(self.servers) - {LOOPBACK})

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
                    self.transfers += 1
                    try:
                        if req.method != "HEAD":
                            await self._send_file(writer, *resp.file)
                    finally:
                        self.transfers -= 1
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
            if not host_ok(req.headers.get("host", ""), self.gateway, self.phone_hosts, self.web_name):
                return Response.error(421)
            return await self.dav(req)
        if req.path == "/" and req.method == "OPTIONS" and self.dav:   # Windows' WebDAV redirector asks the server root first
            return Response(200, b"", None, [("DAV", "1, 2"), ("MS-Author-Via", "DAV"), ("Allow", "OPTIONS, GET, HEAD")])
        if not req.path.startswith("/api/") and req.path not in self.routes:   # a page route: the setup module's /setup
            if req.method not in ("GET", "HEAD"):
                return Response.error(405)
            return self._static(req)
        methods = self.routes.get(req.path) or self.routes.get(re.sub(r"/[0-9]+/", "/*/", req.path))  # /api/jobs/<id>/report
        if not methods:
            return Response.error(404)
        r = methods.get(req.method)
        if not r:
            return Response.error(405)
        if r.host and not host_ok(req.headers.get("host", ""), self.gateway, self.phone_hosts, self.web_name):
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
        # tailscale serve keeps the MagicDNS Host: the login page names it only then
        host = req.headers.get("host", "").lower().partition(":")[0]
        if via_serve(req) and host.endswith(".ts.net"):
            out["via"] = "tailscale"
        return Response.json(out)

    def _tabs_get(self, req):
        return Response.json({"tabs": self.store.get("ui.tabs")})

    def _tabs_set(self, req):
        """The bottom bar's middle tabs (Home first and More last are fixed): null clears, else up to 3 unique ids."""
        body = req.json()
        tabs = body.get("tabs", False) if isinstance(body, dict) else False
        if tabs is not None and not (isinstance(tabs, list) and len(tabs) <= 3 and len(set(map(str, tabs))) == len(tabs)
                                     and all(isinstance(t, str) and re.fullmatch(r"[a-z0-9_-]{1,24}", t)
                                             and t not in ("home", "more") for t in tabs)):
            return Response.json({"err": "tabs: null or up to 3 unique tab ids (not home or more)"}, 400)
        self.store.set("ui.tabs", tabs)
        self.store.log("action", "web", req.peer[0] if req.peer else "web", "UI: tabs " + (",".join(tabs) if tabs else "reset"))
        return Response.json({"ok": True, "tabs": tabs})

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

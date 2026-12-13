"""Login, sessions, CSRF, re-auth and the password socket. Identity comes only from the session cookie."""
import asyncio
import base64
import hashlib
import hmac
import logging
import os
import secrets
import threading
import time

from .config import MAX_PASSWORD, check_password, hash_password, write_password
from .http import Response

log = logging.getLogger("jbweb")

ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/l/I
COOKIE = "jbw_s"
# over jbweb's own TLS: cookies ignore the port, and a Secure jbw_s would stop the http page from logging in
TLS_COOKIE = "jbw_st"
IDLE = 12 * 3600       # sliding session expiry
ELEVATED = 300         # reauth window
TRIES, WINDOW = 5, 60.0
LINE_MAX = 200        # "pw set " + MAX_PASSWORD fits
KDF_QUEUE = 4          # logins/reauths that may wait for the one running scrypt; more get 429
DAV_USER = "jbweb"     # WebDAV's HTTP Basic: this user name and the web password
DAV_CACHE = 600        # a checked Basic password is trusted this long (s): DAV clients send it on every request


def _via_tls(req):
    return req.writer is not None and req.writer.get_extra_info("ssl_object") is not None


def _cookie_name(req):
    return TLS_COOKIE if _via_tls(req) else COOKIE


LOOPBACK = ("127.0.0.1", "::1")   # tailscale serve proxies from here: the one proxy trusted


def client_ip(req):
    ip = req.peer[0] if req.peer else "?"
    if ip in LOOPBACK:  # trusted proxy (tailscale serve): the client is its last hop
        xff = req.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if xff:
            ip = xff
    return ip


def via_serve(req):
    """Reached through tailscale serve: tailscaled proxies it from loopback and adds X-Forwarded-For."""
    return bool(req.peer and req.peer[0] in LOOPBACK and req.headers.get("x-forwarded-for", "").strip())


def hash_pw(pw):
    return hash_password(pw)


def check_pw(pw, stored):
    return check_password(pw, stored)


def pw_problem(pw):
    """Why pw can't be the web password, or None: 8..MAX_PASSWORD characters, no control characters."""
    if not isinstance(pw, str):
        return "new password must be text"
    if len(pw) < 8:
        return "too short"
    if len(pw) > MAX_PASSWORD:
        return "too long"
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in pw):
        return "no control characters"
    try:
        pw.encode()
    except UnicodeEncodeError:  # a lone surrogate
        return "not valid text"
    return None


def gen_pw():
    return "".join(secrets.choice(ALPHABET) for _ in range(12))


class Auth:
    def __init__(self, app, store, cfg, clock=time.time):
        self.app, self.store, self.cfg, self.clock = app, store, cfg, clock
        self.tries = {}      # (bucket, ip) -> attempt timestamps
        self.elevated = {}   # session token -> until
        self.lock = threading.RLock()  # handle() and set_password() run in executor threads; handle calls set_password
        self.call_handler = None  # set by the intercom module: str -> reply line
        self.bt_handler = None    # set by bluetooth.py: "status" | "discoverable" | "confirm 0|1" -> reply line
        self.align_handler = None  # set by the links module: "status" | "watch" | "start" | "stop" | "beep 0|1"
        self.remote = {}  # "remote status" for the screen app: name -> fn() True while that remote use is open
        self.handlers = {}  # first word -> fn(rest) -> reply line, for the screen app (devctl.py's "lowpower")
        self.pending = None  # generated password not yet shown; memory only
        self.dav_key, self.dav_ok = secrets.token_bytes(32), {}  # keyed hash of (stored hash, user, password) -> until
        # one scrypt at a time: each holds 16 MB, and parallel ones leave glibc heap behind (OOM past MemoryMax)
        self.kdf, self.kdf_inflight = asyncio.Semaphore(1), 0
        app.authenticate, app.check_csrf, app.is_elevated = self.authenticate, self.check_csrf, self.is_elevated
        app.auth = self  # the intercom module installs its call handler here
        app.route("POST", "/api/login", self.login, auth=False, csrf=False, host=True)
        app.route("POST", "/api/logout", self.logout)
        app.route("POST", "/api/reauth", self.reauth)
        app.route("POST", "/api/password", self.change_password)
        app.route("GET", "/api/session", lambda req: Response.json({"csrf": req.session["csrf"]}))

    # ---- hooks ----
    def _token(self, req):
        name = _cookie_name(req)
        for part in req.headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name and v:
                return v
        return None

    def authenticate(self, req):
        tok = self._token(req)
        now = self.clock()
        s = tok and self.store.sessions().get(tok, now)
        if not s:
            return None
        if s["expires"] - now < IDLE - 60:  # slide, but not on every request
            s["expires"] = now + IDLE
            self.store.sessions().put(tok, s["csrf"], s["expires"])
        s["token"] = tok
        return s

    def check_csrf(self, req):
        got = req.headers.get("x-jbw-csrf", "")
        return bool(req.session) and hmac.compare_digest(got.encode(), req.session["csrf"].encode())

    # ---- helpers ----
    _ip = staticmethod(client_ip)

    def _limited(self, bucket, req, count=True):
        """True when this client used up its tries; count False only looks (WebDAV counts failures only)."""
        now = self.clock()
        if len(self.tries) > 1024:
            self.tries = {k: v for k, v in self.tries.items() if v[-1] > now - WINDOW}
        key = (bucket, self._ip(req))
        recent = [t for t in self.tries.get(key, ()) if t > now - WINDOW]
        if len(recent) >= TRIES:
            self.tries[key] = recent
            return True
        if count:
            self.tries[key] = recent + [now]
        return False

    async def _kdf(self, fn, *args):
        """fn(*args) in a thread, one scrypt user at a time; None when too many are waiting (429)."""
        if self.kdf_inflight > KDF_QUEUE:  # one running + KDF_QUEUE waiting
            return None
        self.kdf_inflight += 1
        try:
            async with self.kdf:
                return await asyncio.get_running_loop().run_in_executor(None, fn, *args)
        finally:
            self.kdf_inflight -= 1

    async def _verify(self, req, key="password"):
        """None if the body's password (body[key]) matches, else the Response to send."""
        body = req.json()
        pw = body.get(key) if isinstance(body, dict) else None
        try:
            too_long = len(pw.encode()) > MAX_PASSWORD
        except (AttributeError, UnicodeEncodeError):  # not a string, or a lone surrogate
            too_long = True
        if too_long:
            return Response.error(400)  # before scrypt
        try:
            with open(self.cfg.password_path) as f:
                stored = f.read()
        except OSError:
            stored = ""
        ok = await self._kdf(check_pw, pw, stored)
        return Response.error(429) if ok is None else None if ok else Response.error(401)

    async def basic(self, req):
        """HTTP Basic for WebDAV clients (they can't keep the session cookie): user "jbweb" and the web password, over
        https only: jbweb's own TLS, or loopback (Tailscale serve terminates TLS and proxies from 127.0.0.1; nothing on
        loopback crosses a network). None when the request may go on, else the Response to send. Failures are rate
        limited like logins; a checked password is cached DAV_CACHE s (keyed hash, not the password) so a client's
        many requests don't each cost a scrypt."""
        if not (_via_tls(req) or (req.peer and req.peer[0] == "127.0.0.1")):
            return Response.error(403, "WebDAV needs https")   # before looking at any password sent in the clear
        ask = Response(401, b"", "text/plain", [("WWW-Authenticate", 'Basic realm="jbweb files", charset="UTF-8"')])
        if self._limited("dav", req, count=False):
            return Response.error(429)
        h = req.headers.get("authorization", "")
        if h[:6].lower() != "basic ":
            return ask
        try:
            user, colon, pw = base64.b64decode(h[6:].strip(), validate=True).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            user, colon, pw = "", "", ""
        try:
            with open(self.cfg.password_path) as f:
                stored = f.read()
        except OSError:
            stored = ""
        key = hmac.new(self.dav_key, "\0".join((stored, user, pw)).encode("utf-8", "surrogatepass"), hashlib.sha256).digest()
        now = self.clock()
        if self.dav_ok.get(key, 0) > now:
            return None
        ok = False
        if colon and user == DAV_USER and stored and len(pw.encode("utf-8", "surrogatepass")) <= MAX_PASSWORD:
            ok = await self._kdf(check_pw, pw, stored)
            if ok is None:
                return Response.error(429)
        if not ok:
            self._limited("dav", req)
            log.info("WebDAV login failed from %s", self._ip(req))
            return ask
        self.dav_ok = {k: u for k, u in self.dav_ok.items() if u > now}
        self.dav_ok[key] = now + DAV_CACHE
        return None

    # ---- routes ----
    async def login(self, req):
        if self._limited("login", req):
            return Response.error(429)
        bad = await self._verify(req)
        if bad:
            return bad
        _, csrf, cookie = self.new_session(req)
        return Response.json({"csrf": csrf}, headers=[("Set-Cookie", cookie)])

    def new_session(self, req):
        """A new session for this browser: (token, csrf, Set-Cookie value). /api/login and the setup module's sign-in."""
        self.store.sessions().expire(self.clock())
        tok, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.store.sessions().put(tok, csrf, self.clock() + IDLE)
        via_proxy = req.peer and req.peer[0] == "127.0.0.1" and \
            req.headers.get("x-forwarded-proto", "").lower() == "https"
        cookie = "%s=%s; HttpOnly; SameSite=Strict; Path=/%s" % (_cookie_name(req), tok,
                                                                 "; Secure" if via_proxy or _via_tls(req) else "")
        return tok, csrf, cookie

    def logout(self, req):
        self.store.sessions().delete(req.session["token"])
        self.elevated.pop(req.session["token"], None)
        return Response.json({"ok": True}, headers=[
            ("Set-Cookie", "%s=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/%s"
             % (_cookie_name(req), "; Secure" if _via_tls(req) else ""))])

    async def reauth(self, req):
        if self._limited("reauth", req):
            return Response.error(429)
        bad = await self._verify(req)
        if bad:
            return bad
        self.elevated[req.session["token"]] = self.clock() + ELEVATED
        return Response.json({"ok": True, "seconds": ELEVATED})

    async def change_password(self, req):
        if self._limited("reauth", req):
            return Response.error(429)
        body = req.json()
        why = pw_problem(body.get("new") if isinstance(body, dict) else None)
        if why:
            return Response.error(400, why)
        bad = await self._verify(req, "current")
        if bad:
            return Response.error(403, "current password is wrong") if bad.status == 401 else bad
        if await self._kdf(self.set_password, body["new"], req.session) is None:
            return Response.error(429)
        return Response.json({"ok": True})

    def is_elevated(self, req):
        """For the update route: this session passed /api/reauth in the last 5 minutes."""
        now = self.clock()
        for t in [t for t, u in self.elevated.items() if u <= now]:
            del self.elevated[t]
        return self.elevated.get(req.session["token"], 0) > now

    # ---- password socket ----
    def generate(self):
        """New password, not yet shown: the plaintext stays in memory until `pw show-once` hands it out."""
        pw = gen_pw()
        write_password(self.cfg.password_path, hash_pw(pw))
        self.store.sessions().clear()
        self.elevated.clear()
        self.pending = pw
        self.store.set("pw_shown", False)
        return pw

    def set_password(self, pw, keep=None):
        """Replace the password: every session but `keep` (the caller's) is logged out. Callers check pw_problem."""
        with self.lock:
            write_password(self.cfg.password_path, hash_pw(pw))
            self.store.sessions().clear()
            self.elevated.clear()
            if keep:
                self.store.sessions().put(keep["token"], keep["csrf"], keep["expires"])
            self.pending = None
            self.store.set("pw_shown", True)
        return True

    def show_once(self):
        pw, self.pending = self.pending, None  # after a restart pending is gone: "OK set"
        if pw is None or self.store.get("pw_shown", True):
            return "OK set"
        try:
            with open(self.cfg.password_path) as f:
                if not check_pw(pw, f.read()):  # `jbweb passwd` replaced it meanwhile
                    return "OK set"
        except OSError:
            return "OK set"
        self.store.set("pw_shown", True)
        return "OK " + pw

    def handle(self, line):
        word, _, rest = line.partition(" ")
        h = getattr(self, "handlers", {}).get(word)   # getattr: tests build a bare Auth for the routing alone
        if h:
            return h(rest)
        if line.startswith("call "):  # intercom, from the screen app: never waits behind the password lock
            h = self.call_handler
            return h(line[5:]) if h else "ERR intercom off"
        if line.startswith("bt "):  # Bluetooth from the screen app (its status strip, "Make discoverable", the code)
            h = self.bt_handler
            return h(line[3:]) if h else "ERR bluetooth off"
        if line.startswith("align "):  # the Cardputer's Alignment view (links module)
            h = self.align_handler
            return h(line[6:]) if h else "ERR links off"
        if line == "remote status":  # the screen app's banner: which remote uses are open (shell, ...)
            return "OK " + (" ".join(k for k, on in sorted(self.remote.items()) if on()) or "-")
        with self.lock:
            if line == "pw show-once":
                return self.show_once()
            if line == "pw regenerate":
                pw = self.generate()
                self.pending = None  # the reply is the one showing
                self.store.set("pw_shown", True)
                return "OK " + pw
            if line.startswith("pw set "):
                pw = line[7:]
                why = pw_problem(pw)
                if why:
                    return "ERR " + why
                self.set_password(pw)
                return "OK set"
        return "ERR"

    async def _client(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\n"), 5)
            if len(line) > LINE_MAX + 1:
                raise ValueError
            reply = await asyncio.get_running_loop().run_in_executor(
                None, self.handle, line[:-1].decode("ascii"))
        except Exception:
            reply = "ERR"
        try:
            writer.write((reply + "\n").encode())
            await writer.drain()
        except OSError:
            pass
        writer.close()

    async def start_pwsock(self):
        path = os.path.join(self.cfg.run, "ctl")
        os.makedirs(self.cfg.run, exist_ok=True)
        try:
            with open(self.cfg.password_path) as f:
                empty = not f.read().strip()
        except OSError:
            empty = True
        if empty:
            self.generate()  # first run: the screen's first show-once displays it
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        old = os.umask(0o117)
        try:
            srv = await asyncio.start_unix_server(self._client, path, limit=LINE_MAX + 2)
        finally:
            os.umask(old)
        try:  # the service user is a member of jumpbox: it may chgrp to it without root
            import grp
            os.chown(path, -1, grp.getgrnam("jumpbox").gr_gid)
        except KeyError:
            log.warning("group jumpbox missing; %s keeps its own group", path)
        except PermissionError as e:
            log.warning("cannot give %s to group jumpbox: %s", path, e)
        os.chmod(path, 0o660)
        return srv

"""Set up (the Connect wizard): the Cardputer's one-time QR sign-in, saved wizard progress, the wizard's own actions,
and the busy signals jumpboxd's idle check reads.

ctl (jbweb's socket, from the Cardputer): `setup token` -> OK <token> (secrets.token_urlsafe(24), one use, TTL s; a new
one replaces the old; only its sha256 is kept, in memory); `setup progress` -> OK <done steps, comma list|->.
GET /setup?t=<token> (no login): a good token makes a session the way /api/login does and redirects to /#m/setup;
anything else is 401 with the login page. The token never reaches a log line.
GET|POST /api/m/setup/progress {step, done: {<STEPS>: bool}, skipped: [...]} (store key setup.progress).
POST finish (set setup_done 1), password {new} (only from a session this sign-in made: it skips the current password),
uplink (jumpboxd's `uplink` and the autofind/phone settings), order {order}, try {kind}, phone-hotspot {ssid, psk},
phone-bt {mac}, autofind {on, every, preempt}.
Busy: every BUSY_EVERY s, `busy <what> BUSY_FOR` for each of shell, screen, files and page in use."""
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qsl

from ..auth import client_ip, pw_problem
from ..ctl import CtlDown
from ..http import Response
from . import ActionError, BadReply, Module
from .jumpbox import _psk, _ssid, _word, ctl_words

STEPS = ("link", "password", "bluetooth", "wifi", "tailscale", "order", "autofind")
PAGES = STEPS[1:] + ("summary",)   # the page's cards
KINDS = ("ethernet", "wifi", "phone-hotspot", "phone-bt")
KEY = "setup.progress"
TTL = 600
MAC = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")


def blank():
    return {"step": "password", "done": {s: False for s in STEPS}, "skipped": []}


def _kinds(v):
    if not isinstance(v, list) or not v or any(k not in KINDS for k in v):
        raise ValueError("order must be a list of " + ", ".join(KINDS))
    return v


def _bool(b, k):
    if not isinstance(b.get(k), bool):
        raise ValueError(k + " must be true or false")
    return b[k]


class Setup(Module):
    id, title = "setup", "Set up"
    quiet = ("progress", "uplink")
    BUSY_EVERY, BUSY_FOR = 30, 60

    def __init__(self, clock=time.time):
        super().__init__()
        self.clock, self.lock = clock, threading.Lock()
        self.token = None        # (sha256 hex, expiry)
        # session token /setup made -> until: the password card's one right to skip the current password, TTL s
        self.sessions = {}

    def start(self, hub):
        super().start(hub)
        auth = getattr(hub.app, "auth", None)
        if auth:
            auth.handlers["setup"] = self.ctl_line
        hub.app.route("GET", "/setup", self.signin, auth=False, csrf=False, host=True)
        # never stretched by the battery saver: busy lasts BUSY_FOR, so a slower resend would leave gaps
        hub.every(lambda: self.BUSY_EVERY, self.busy, always=True, saver=False)

    def stop(self):
        app = self.hub.app if self.hub else None
        if app:
            app.routes.pop("/setup", None)
            if getattr(app, "auth", None):
                app.auth.handlers.pop("setup", None)

    def routes(self):
        return [("GET", "progress", lambda req: Response.json(self.progress()))]

    # ---- the Cardputer ----
    def ctl_line(self, rest):
        if rest == "token":
            t = secrets.token_urlsafe(24)
            with self.lock:
                self.token = (hashlib.sha256(t.encode()).hexdigest(), self.clock() + TTL)
            return "OK " + t
        if rest == "progress":
            return "OK " + (",".join(s for s in STEPS if self.progress()["done"][s]) or "-")
        return "ERR expected setup token|progress"

    def _take(self, t):
        """True once for the live token (popped either way when it matches or has expired)."""
        h = hashlib.sha256(t.encode("utf-8", "surrogatepass")).hexdigest()
        with self.lock:
            if not self.token or self.clock() > self.token[1]:
                self.token = None
                return False
            if not hmac.compare_digest(h, self.token[0]):
                return False
            self.token = None
            return True

    def signin(self, req):
        ip, app = client_ip(req), self.hub.app
        if app.auth._limited("login", req):   # as /api/login: a loop of bad tokens can't flood the log
            return Response.error(429)
        t = dict(parse_qsl(req.query)).get("t", "")
        if not (0 < len(t) <= 64 and self._take(t)):
            app.store.log("action", "web", ip, "setup: bad token from %s" % ip)
            try:
                with open(os.path.join(app.static_dir, "index.html"), "rb") as f:
                    page = f.read()
            except OSError:
                page = b""
            return Response(401, page, "text/html; charset=utf-8", [("Cache-Control", "no-store")])
        tok, _, cookie = app.auth.new_session(req)
        now = self.clock()
        self.sessions = {k: u for k, u in self.sessions.items() if u > now}   # expired rights go
        self.sessions[tok] = now + TTL
        app.store.log("action", "web", ip, "setup: signed in from %s" % ip)
        self._save(done={"link": True})
        return Response(303, b"", None, [("Location", "/#m/setup"), ("Set-Cookie", cookie), ("Cache-Control", "no-store")])

    # ---- progress ----
    def progress(self):
        p = self.hub.store.get(KEY) or {}
        out = blank()
        out.update({k: p[k] for k in ("step", "skipped") if k in p})
        out["done"].update({k: v for k, v in (p.get("done") or {}).items() if k in STEPS})
        return out

    def _save(self, step=None, done=None, skipped=None):
        p = self.progress()
        if step is not None:
            p["step"] = step
        p["done"].update(done or {})
        if skipped is not None:
            p["skipped"] = skipped
        self.hub.store.set(KEY, p)
        return p

    # ---- busy signals ----
    def in_use(self):
        app = self.hub.app
        live = getattr(getattr(app, "mods", None), "live", {})
        sh, sc = live.get("shell", (None,))[0], live.get("screen", (None,))[0]
        return [w for w, on in (("shell", sh and sh.sessions), ("screen", sc and sc.viewers),
                                ("files", getattr(app, "transfers", 0)), ("page", app.sse)) if on]

    def busy(self):
        for what in self.in_use():
            try:
                self.hub.ctl.cmd("busy %s %d" % (what, self.BUSY_FOR), timeout=2.0)
            except CtlDown:
                return

    # ---- the cards ----
    def actions(self):
        def progress(b):
            step, done, skipped = b.get("step"), b.get("done", {}), b.get("skipped")
            if step is not None and step not in PAGES:
                raise ValueError("unknown step")
            if not isinstance(done, dict) or any(k not in STEPS or not isinstance(v, bool) for k, v in done.items()):
                raise ValueError("done: {step: true|false}")
            if skipped is not None and (not isinstance(skipped, list) or any(s not in STEPS for s in skipped)):
                raise ValueError("skipped: a list of steps")
            return self._save(step, done, skipped)

        def finish(b):
            self.ctl("set setup_done 1")
            self.hub.log("action", "setup: finished")
            return {"ok": True}

        async def password(b, req):
            auth = self.hub.app.auth
            if auth._limited("reauth", req):   # as /api/password
                raise ActionError(429, "too many tries, wait a minute")
            new = b.get("new")
            why = pw_problem(new)
            if why:
                raise ValueError(why)
            tok = req.session.get("token")
            if self.sessions.get(tok, 0) <= self.clock():
                raise ActionError(403, "change it under System with the current password")
            if await auth._kdf(auth.set_password, new, req.session) is None:
                raise ActionError(429, "busy, try again")
            self.sessions = {}   # used once; every other session was logged out
            self.hub.log("action", "setup: password set")
            return {"ok": True}
        password.takes_req = True

        def uplink(b):
            w = ctl_words(self.ctl("uplink"))
            if len(w) < 4:
                raise BadReply("uplink")
            get = lambda k: self.ctl("get " + k).strip()

            def phone(k):   # jumpboxd answers "OK -" for a phone not set
                v = get(k)
                return None if v in ("", "-") else v

            every = get("autofind_every")
            return {"current": None if w[0] == "none" else w[0], "order": w[1].split(","),
                    "in_range": [] if w[2] == "-" else w[2].split(","), "next": w[3], "reason": " ".join(w[4:]),
                    "autofind": get("autofind") == "1", "autofind_every": int(every) if every.isdigit() else None,
                    "autofind_preempt": get("autofind_preempt") == "1",
                    "phone_bt": phone("phone_bt"), "phone_hotspot": phone("phone_hotspot")}

        def order(b):
            saved = self.ctl("uplink order " + ",".join(_kinds(b.get("order"))))
            return {"order": saved.strip().split(",")}

        def try_(b):
            if b.get("kind") not in KINDS:
                raise ValueError("kind must be one of " + ", ".join(KINDS))
            self.ctl("uplink try " + b["kind"])
            return {"ok": True}

        def phone_hotspot(b):
            ssid, psk = _ssid(b.get("ssid"), "the hotspot's name"), _psk(b.get("psk"))
            ok, text = self.hub.ctl.cmd("phone hotspot %s%s" % (_word(ssid), " " + _word(psk) if psk else ""))
            if not ok:
                raise ActionError(409, text.replace(psk, "…") if psk else text)   # the password is never echoed
            self.hub.log("wifi", "setup: phone's hotspot %s saved" % ssid)
            return {"ok": True}

        def phone_bt(b):
            mac = b.get("mac")
            if not isinstance(mac, str) or not MAC.fullmatch(mac):
                raise ValueError("mac must look like aa:bb:cc:dd:ee:ff")
            self.ctl("phone bt " + mac.lower())
            return {"ok": True}

        def autofind(b):
            on, preempt, every = _bool(b, "on"), _bool(b, "preempt"), b.get("every")
            if isinstance(every, bool) or not isinstance(every, int) or not 30 <= every <= 600:
                raise ValueError("every must be 30-600 seconds")
            for k, v in (("autofind", int(on)), ("autofind_every", every), ("autofind_preempt", int(preempt))):
                self.ctl("set %s %d" % (k, v))
            return {"ok": True}

        return {"progress": progress, "finish": finish, "password": password, "uplink": uplink, "order": order,
                "try": try_, "phone-hotspot": phone_hotspot, "phone-bt": phone_bt, "autofind": autofind}


MODULE = Setup

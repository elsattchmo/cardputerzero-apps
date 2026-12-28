"""Module framework: Setting, Module, Hub (what a module may use) and the Modules registry/loader."""
import asyncio
import importlib
import inspect
import logging
import re
import time
from urllib.parse import parse_qsl

from .. import __version__
from ..ctl import CtlDown
from ..http import Response

log = logging.getLogger("jbweb")

# heavy (stopped by the battery saver) is for release-5 modules (camera, audio, USB/IP); none in release 1
KNOWN = {"jumpbox": ("JumpBox", False), "reach": ("Reach", False),
         "health": ("Device health", False), "location": ("Location", False), "maint": ("Maintenance", False),
         "camera": ("Camera", True), "intercom": ("Intercom", False), "shell": ("Shell", False), "screen": ("Screen", False),
         "serial": ("Serial", False), "usbip": ("USB passthrough", False),
         "files": ("Files", False), "backups": ("Backup server", False),
         "subghz": ("Sub-GHz", True), "links": ("Links", False), "cyd": ("CYD+", False),
         "nettools": ("Net tools", True),
         "tailscale": ("Tailscale", False, {"blurb": "Log in, exit node, peers, serve jbweb", "quick": True}),
         "setup": ("Set up", False, {"blurb": "Connect wizard: password, Bluetooth, Wi-Fi, Tailscale, uplink order",
                                     "always": True})}
# id -> (title, heavy[, ui]); code is imported only when enabled. ui (optional, the page builds from it):
# {"nav": {label, icon, order}, "blurb": str, "quick": bool (a Quick Launch tile), "settings": str (a System row
# that opens its settings), "script": static path of its page, "private": bool (shows the Private tag), "always": bool
# (can't be turned off: the setup module's sign-in and busy signals)}
FILE_ROOTS = []   # extra Files roots: {"id", "name", "dir" (under jbweb's state dir)}, listed once the folder exists
EDITION = {"name": "public"}   # "private" once add_private() has added the add-on: the version then shows "<v> private"
DOWN = "jumpboxd not running"
_STR = re.compile(r"[^\s\x00-\x1f\x7f]{1,64}")  # one ctl token: no whitespace, so no injected arguments


class BadReply(Exception):
    """jumpboxd answered something this module cannot parse."""


class ActionError(Exception):
    def __init__(self, status, err, **extra):
        super().__init__(err)
        self.status, self.err, self.extra = status, err, extra


class Setting:
    def __init__(self, type, default, min=None, max=None, choices=None, label="", zero_ok=False):
        self.type, self.default, self.min, self.max, self.choices, self.label = type, default, min, max, choices, label
        self.zero_ok = zero_ok  # 0 is valid beside min..max (jumpboxd: 0 = never); a str may be empty

    def check(self, v):
        """Validated value, typed by self.type (int, bool or str); ValueError if bad."""
        if self.type == "bool":
            if not isinstance(v, bool):
                raise ValueError("expected true or false")
            return v
        if self.type == "int":
            if isinstance(v, bool) or not isinstance(v, int) \
                    or not (self.min <= v <= self.max or (self.zero_ok and v == 0)):
                raise ValueError("expected a whole number from %s to %s" % (self.min, self.max))
            return v
        if v == "" and self.zero_ok and self.type == "str":
            return v
        if not isinstance(v, str) or not _STR.fullmatch(v):
            raise ValueError("expected 1-64 characters, no spaces")
        if self.type == "choice" and v not in self.choices:
            raise ValueError("expected one of " + ", ".join(self.choices))
        return v

    def wire(self, v):
        """A check()ed value as the text jumpboxd ctl takes."""
        return ("1" if v else "0") if self.type == "bool" else str(v)

    def coerce(self, v):
        """A stored value (maybe a legacy string) as this type; the default if unusable."""
        if self.type == "bool":
            return v if isinstance(v, bool) else v in (1, "1", "true")
        if self.type == "int":
            try:
                return int(v)
            except (TypeError, ValueError):
                return self.default
        return v if isinstance(v, str) else self.default

    def to_json(self):
        return {"type": self.type, "default": self.default, "min": self.min, "max": self.max,
                "choices": self.choices, "label": self.label}


class Module:
    id = title = ""
    heavy = False
    settings = {}
    quiet = ()  # action names left out of the action log (read-only or polled)

    def __init__(self):
        self.hub = None

    def start(self, hub):
        self.hub = hub

    def stop(self):
        pass

    def status(self):
        return {}

    def actions(self):
        return {}

    def history(self):
        return {}

    def routes(self):
        """[(method, name, async handler(req))] at /api/m/<id>/<name>, default auth and CSRF. The handler
        returns a Response, or None after writing the response itself (streaming)."""
        return []

    def alert_rules(self):
        return []

    def get_settings(self):
        return {k: s.coerce(self.hub.store.get("mod.%s.s.%s" % (self.id, k), s.default)) for k, s in self.settings.items()}

    def put_setting(self, key, value):  # value is already validated (typed, see Setting.check)
        self.hub.store.set("mod.%s.s.%s" % (self.id, key), value)

    def settings_saved(self, keys):
        """After the settings route stored keys (executor thread)."""

    def ctl(self, line):
        """One ctl command; jumpboxd's ERR text becomes a 409 for the page to show inline."""
        ok, text = self.hub.ctl.cmd(line)
        if not ok:
            raise ActionError(409, text)
        return text


class Handle:
    def __init__(self):
        self.dead, self.timer, self.task, self.reset = False, None, None, None

    def cancel(self):
        self.dead = True
        if self.timer:
            self.timer.cancel()
        if self.task:
            self.task.cancel()


class Hub:
    """What one module gets: store, ctl, publish, scheduling that dies with the module, log, alert."""

    def __init__(self, app, mid):
        self.app, self.store, self.ctl, self.id, self.handles = app, app.store, app.ctl, mid, []

    def publish(self, event, data):  # any thread
        self.app.publish_threadsafe(event, data)

    def call(self, fn, *args):  # shortcut: loop thread only (get_running_loop); nothing uses it yet
        return asyncio.get_running_loop().run_in_executor(None, fn, *args)

    def every(self, seconds_fn, fn, always=False, saver=True):
        """Run fn every seconds_fn() s on the loop (sync fn goes to the executor). Skipped while no browser
        is connected unless always. saver=False: the battery saver leaves the interval alone (a signal that must
        arrive before what it sent runs out). Call on the loop thread. The returned handle's cancel() is immediate."""
        loop, h = self.app.loop, Handle()
        # the battery saver scales every module's interval here; the registry's own jobs (core) keep theirs
        mult = lambda: 1 if self.id == "core" or not saver else getattr(self.app, "interval_mult", 1)
        wait = lambda: max(0.01, float(seconds_fn()) * mult())

        async def run():
            try:
                if inspect.iscoroutinefunction(fn):
                    await fn()
                else:
                    await loop.run_in_executor(None, fn)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("module %s job failed", self.id)
            finally:
                if not h.dead:
                    h.timer = loop.call_later(wait(), fire)

        def fire():
            if h.dead:
                return
            if always or self.app.sse:
                h.task = loop.create_task(run())
            else:
                h.timer = loop.call_later(wait(), fire)

        def reset():  # new interval now: replace a pending timer; a running job picks it up when it ends
            if not h.dead and h.timer and (h.task is None or h.task.done()):
                h.timer.cancel()
                h.timer = loop.call_later(wait(), fire)

        h.reset = reset
        h.timer = loop.call_later(0, fire)
        self.handles.append(h)
        return h

    def reschedule(self):
        for h in self.handles:
            h.reset()

    def log(self, kind, text):
        self.store.log(kind, "jbweb", self.id, text)

    def alert(self, rule_id, text, every=None, attach=None, click=None):
        """Rate limited and sent to every target by alerts.py (log and dashboard always, ntfy if on).
        True if it went out, False if the rule's rate limit held it back."""
        a = getattr(self.app, "alerts", None)
        if a:
            kw = {} if every is None else {"every": every}
            return a.fire("%s.%s" % (self.id, rule_id), text, attach=attach, click=click, **kw)
        self.log("alert", "%s: %s" % (rule_id, text))
        self.publish("alert", {"module": self.id, "rule": rule_id, "text": text})
        return True

    def close(self):
        for h in self.handles:
            h.cancel()
        self.handles.clear()


def _load(mid):
    try:
        mod = importlib.import_module("jbweb.modules." + mid)
    except ModuleNotFoundError as e:
        if e.name != "jbweb.modules." + mid:
            raise
        mod = importlib.import_module("jbweb.private." + mid)   # the jbweb-private add-on's modules
    return mod.MODULE()


def addon():
    """The jbweb-private add-on package (jbweb/private, its own deb), or None: absent, hidden by JBWEB_NO_PRIVATE=1,
    broken, or built for another jbweb. Its deb stamps the jbweb version it was built with (private/_for.py, FOR);
    an add-on from another version is skipped with a warning (jbweb then runs public). No stamp (a source tree): used."""
    try:
        from .. import private
    except ImportError as e:
        if getattr(e, "name", None) != "jbweb.private":   # installed but broken (absent or hidden: quiet)
            log.warning("jbweb-private not loaded: %s", e)
        return None
    try:
        _for = importlib.import_module(private.__name__ + "._for")
    except ModuleNotFoundError as e:
        if e.name == private.__name__ + "._for":
            return private
        log.warning("jbweb-private not loaded: %s", e)
        return None
    except Exception as e:
        log.warning("jbweb-private not loaded: %s", e)
        return None
    if getattr(_for, "FOR", None) != __version__:
        log.warning("jbweb-private not loaded: built for jbweb %s, this is jbweb %s (install both of one version)",
                    getattr(_for, "FOR", "?"), __version__)
        return None
    return private


def add_private():
    """The add-on (see addon()), when installed and of this version: its modules and rows join the shared tables.
    Call once before Modules() is built. False when it is absent, hidden, broken or of another version."""
    private = addon()
    if private is None:
        return False
    from .. import fwstatus, system
    try:   # a broken add-on must not stop jbweb (whatever it added before failing stays)
        private.extend({"modules": KNOWN, "switch_labels": fwstatus.SWITCH_LABELS, "switch_info": fwstatus.SWITCH_INFO,
                        "ports": fwstatus.PORTS, "fw_services": fwstatus.SERVICES, "apps": system.APPS,
                        "services": system.SERVICES, "file_roots": FILE_ROOTS})
    except Exception:
        log.exception("jbweb-private failed to add its tables")
        return False
    EDITION["name"] = "private"
    return True


def edition():
    """"public", or "private" once add_private() added the add-on: /api/system and /api/status carry it."""
    return EDITION["name"]


class Modules:
    def __init__(self, app, known=KNOWN, loader=None):
        self.app, self.known, self.loader = app, known, loader or _load
        self.max_bytes, self.core = 20_000_000, None
        self.turned_off = False  # a user switched a module off this run: memory is only freed by a restart
        self.live = {}  # id -> (module, hub, [route paths])
        self.errors = {}  # id -> why it failed to load
        self.paused = []  # ids the battery saver stopped (power.py sets it)
        app.route("GET", "/api/modules", self._list)
        for mid in known:
            app.route("POST", "/api/modules/%s/enabled" % mid, lambda req, m=mid: self._enabled(req, m))

    def always(self, mid):
        ui = self.known.get(mid, ())[2:]
        return bool(ui and ui[0].get("always"))

    def enabled(self, mid):
        return self.always(mid) or bool(self.app.store.get("mod.%s.enabled" % mid, True))

    def prune(self):
        """History retention of every live module, then the size cap on hist, log and jobs."""
        keep = {}
        for mod, _, _ in list(self.live.values()):
            keep.update(mod.history())
        self.app.store.hist_prune(keep, self.max_bytes)

    def load(self):
        if self.core is None:  # the hourly job belongs to the registry, so it runs whichever modules are on
            self.core = Hub(self.app, "core")
            self.core.every(lambda: 3600, self.prune, always=True)
        for mid in self.known:
            if self.enabled(mid):
                try:
                    self.enable(mid)
                except Exception as e:  # one bad module must not stop jbweb or the page that can turn it off
                    log.exception("module %s failed to load", mid)
                    self.errors[mid] = "%s: %s" % (type(e).__name__, e)

    def reschedule(self):
        """Apply a changed app.interval_mult to every module's pending timer at once (loop thread)."""
        for _, hub, _ in self.live.values():
            hub.reschedule()

    def close(self):
        if self.core:
            self.core.close()
            self.core = None
        for mid in list(self.live):
            self.disable(mid)

    def enable(self, mid):
        if mid in self.live:
            return
        self.errors.pop(mid, None)
        mod = self.loader(mid)
        hub = Hub(self.app, mid)
        paths = []

        def add(method, name, fn, body):
            path = "/api/m/%s/%s" % (mid, name)
            self.app.route(method, path, self._wrap(mid, name, fn, body))
            paths.append(path)

        try:
            mod.start(hub)
            add("GET", "status", lambda b: mod.status(), False)
            if mod.settings:
                add("GET", "settings", lambda b: self._settings_get(mod), False)
                add("POST", "settings", lambda b: self._settings_set(mod, b), True)
            for name, fn in mod.actions().items():
                add("POST", name, fn, True)
            for method, name, fn in mod.routes():
                path = "/api/m/%s/%s" % (mid, name)
                self.app.route(method, path, fn)
                paths.append(path)
            if mod.history():
                add("GET", "hist", lambda b: self._hist(mod, b), False)
        except Exception:
            hub.close()
            for p in paths:
                self.app.routes.pop(p, None)
            try:  # start() may have begun its own threads/routes before the failure
                mod.stop()
            except Exception:
                log.exception("module %s stop after failed start failed", mid)
            raise
        self.live[mid] = (mod, hub, paths)

    def disable(self, mid, user=False):
        entry = self.live.pop(mid, None)
        if not entry:
            return
        self.turned_off |= user
        mod, hub, paths = entry
        for p in paths:
            self.app.routes.pop(p, None)
        hub.close()
        try:
            mod.stop()
        except Exception:
            log.exception("module %s stop failed", mid)

    # ---- settings (generic, from the Setting definitions) ----
    @staticmethod
    def _settings_get(mod):
        return {"defs": {k: s.to_json() for k, s in mod.settings.items()}, "values": mod.get_settings()}

    @staticmethod
    def _settings_set(mod, body):
        clean = {}
        for k, v in body.items():
            if k not in mod.settings:
                raise ValueError("unknown setting " + str(k)[:40])
            try:
                clean[k] = mod.settings[k].check(v)
            except ValueError as e:
                raise ValueError("%s: %s" % (k, e))
        for k, v in clean.items():
            mod.put_setting(k, v)
        mod.settings_saved(set(clean))
        return {"ok": True}

    def _hist(self, mod, q):
        """?series=<name>&since=<unix s, default 24 h ago>: at most 300 points."""
        series = q.get("series")
        if series not in mod.history():
            raise ValueError("unknown series")
        try:
            since = float(q["since"]) if "since" in q else time.time() - 86400
        except ValueError:
            raise ValueError("bad since")
        return {"series": series, "points": self.app.store.hist_get(series, since, 300)}

    # ---- HTTP ----
    def _wrap(self, mid, name, fn, with_body):
        async def handler(req):
            quiet = self.live[mid][0].quiet if mid in self.live else ()
            if hasattr(self.live.get(mid, (None,))[0], "note_host"):   # intercom: learn the tap-to-open link
                self.live[mid][0].note_host(req)
            body = {} if with_body else dict(parse_qsl(req.query))  # GET: the query string
            if with_body and req.body:
                body = req.json()
                if not isinstance(body, dict):
                    return Response.error(400)
            args = (body, req) if getattr(fn, "takes_req", False) else (body,)   # an action that must know how it was reached
            try:
                res = await fn(*args) if inspect.iscoroutinefunction(fn) else                     await asyncio.get_running_loop().run_in_executor(None, fn, *args)
            except ActionError as e:
                res, status = dict(e.extra, err=e.err), e.status
            except CtlDown:
                res, status = {"err": DOWN}, 503
            except BadReply:
                res, status = {"err": "bad reply from jumpboxd"}, 502
            except ValueError as e:
                res, status = {"err": str(e)}, 400
            else:
                status = 200
            if with_body and name not in quiet:
                self.app.store.log("action", "web", req.peer[0] if req.peer else "?",
                                   "%s/%s: %s" % (mid, name, "ok" if status == 200 else res["err"]))
            return Response.json(res, status)
        return handler

    async def _list(self, req):
        loop = asyncio.get_running_loop()
        out = []
        for mid, (title, heavy, *ui) in self.known.items():
            live = self.live.get(mid)
            ui = ui[0] if ui else None
            m = {"id": mid, "title": title, "enabled": live is not None, "heavy": heavy, "status": None, "ui": ui,
                 "private": bool(ui and ui.get("private"))}
            if mid in self.errors:
                m["status"] = {"error": self.errors[mid]}
            elif not live and mid in self.paused:
                m["status"] = {"state": "paused"}
            if live:
                try:
                    m["status"] = await loop.run_in_executor(None, live[0].status)
                except Exception:
                    log.exception("module %s status failed", mid)
                    m["status"] = {"error": "status failed"}
            out.append(m)
        return Response.json(out)

    async def _enabled(self, req, mid):
        on = req.json().get("on") if isinstance(req.json(), dict) else None
        if not isinstance(on, bool):
            return Response.error(400)
        if not on and self.always(mid):
            return Response.json({"err": "this module can't be turned off"}, 409)
        if on:
            try:
                self.enable(mid)
            except Exception as e:  # the flag stays as it was
                log.exception("module %s failed to start", mid)
                self.errors[mid] = "%s: %s" % (type(e).__name__, e)
                return Response.json({"err": self.errors[mid]}, 500)
        else:
            self.disable(mid, user=True)
        self.app.store.set("mod.%s.enabled" % mid, on)
        self.app.store.log("action", "web", req.peer[0] if req.peer else "?", "module %s %s" % (mid, "on" if on else "off"))
        return Response.json({"ok": True, "enabled": on})

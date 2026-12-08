"""Alerts (core): hub rules and module rules, rate limited, to the dashboard, the log and an optional ntfy topic."""
import logging
import re
import threading
import time
from collections import deque

from .ctl import CtlDown, parse_status
from .http import Response
from .modules.health import PATHS, read_battery, _num

log = logging.getLogger("jbweb")

EVERY = 600     # at most one alert per rule per 10 min, for every target
TIMEOUT = 5
NOT_DISCHARGING = ("Charging", "Full", "Not charging")
_URL = re.compile(r"[^\s\x00-\x1f\x7f]{1,200}")
_TOKEN = re.compile(r"[^\s\x00-\x1f\x7f]{0,200}")  # no CR/LF: it goes into a header


_OPENER = None  # built on the first push: urllib.request pulls in http.client and email (~2.6 MB)


def _opener():
    global _OPENER
    if _OPENER is None:
        import urllib.request

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):  # the token must never follow a redirect (maybe to plain http)
                return None
        _OPENER = urllib.request.build_opener(NoRedirect)
    return _OPENER


def click_ok(url):
    """An https URL with nothing that could break a header."""
    return (isinstance(url, str) and url.startswith("https://") and len(url) <= 300
            and all(32 < ord(c) < 127 for c in url))


class Alerts:
    def __init__(self, app, mods, battery_path=PATHS["battery"], now=time.time, schemes=("https://",)):
        self.app, self.mods, self.path, self.now, self.schemes = app, mods, battery_path, now, schemes
        self.store = app.store
        self.last = dict(self.store.get("alerts.last", {}))  # rule -> last fired, kept across restarts
        self.recent = deque(maxlen=20)  # newest alerts for the dashboard
        self.lock = threading.Lock()
        self.none_since = None  # in memory: a restart restarts the uplink clock
        self.idle_err = self.store.get("alerts.idle_err")  # last idle-off text seen, so a restart doesn't re-fire
        self.idle_pending = False
        app.alerts = self  # Hub.alert routes here
        app.route("GET", "/api/alerts", self._get)
        app.route("POST", "/api/alerts", self._post)

    def start(self):
        """Call after Modules.load(): the 60 s check runs on the registry's own hub, even with no browser."""
        self.mods.core.every(lambda: 60, self.evaluate, always=True)

    # ---- firing ----
    def fire(self, rule, text, now=None, every=EVERY, attach=None, click=None):
        """True if it went out; False if the rule fired less than `every` s ago. attach: (filename, bytes) for ntfy;
        click: an https URL the phone opens when the notification is tapped."""
        now = self.now() if now is None else now
        with self.lock:
            if now - self.last.get(rule, -every) < every:
                return False
            self.last[rule] = now
            self.store.set("alerts.last", self.last)
            self.recent.append({"ts": now, "rule": rule, "text": text})
        self.store.log("alert", "jbweb", rule, text)
        self.app.publish_threadsafe("alert", {"rule": rule, "text": text})
        if self.store.get("alerts.ntfy_enabled", False) and self.store.get("alerts.ntfy_url"):
            self._push("JumpBox: " + rule, text, attach, click)
        return True

    def _push(self, title, text, attach=None, click=None):
        loop = self.app.loop
        if loop and loop.is_running():  # any thread: the request runs in the default executor
            loop.call_soon_threadsafe(loop.run_in_executor, None, self._send, title, text, attach, click)
        else:
            self._send(title, text, attach, click)

    def _send(self, title, text, attach=None, click=None):
        """POST to the topic. Never raises: a failure is a log line."""
        url = self.store.get("alerts.ntfy_url")
        try:
            if not url or not url.startswith(self.schemes):
                raise ValueError("topic is not https")
            h = {"Title": title}
            if click and click_ok(click):
                h["Click"] = click
            if self.store.get("alerts.ntfy_token"):
                h["Authorization"] = "Bearer " + self.store.get("alerts.ntfy_token")
            import urllib.request  # lazy, see _OPENER
            if attach:  # the image is the body, so the text travels in a header
                h["Filename"], h["Message"] = attach[0], " ".join(text.split())
            req = urllib.request.Request(url, data=attach[1] if attach else text.encode(), headers=h,
                                         method="PUT" if attach else "POST")
            with _opener().open(req, timeout=TIMEOUT) as r:
                r.read(1)
        except Exception as e:
            self.store.log("alert", "jbweb", "ntfy", "ntfy failed: %s" % (str(e) or type(e).__name__)[:120])

    # ---- rules ----
    def evaluate(self, now=None):
        now = self.now() if now is None else now
        raw = read_battery(self.path)
        pct = _num(raw["capacity"])
        limit = self.store.get("alerts.battery_pct", 15)
        if pct is not None and pct < limit and raw["status"] not in NOT_DISCHARGING:
            self.fire("battery", "Battery at %g%% (below %d%%)" % (pct, limit), now)
        try:
            ok, rest = self.app.ctl.cmd("status")
            st = parse_status(rest) if ok else None
        except CtlDown:
            st = None  # jumpboxd down: nothing to judge
        if st:
            mins = self.store.get("alerts.uplink_min", 10)
            if st.get("uplink") == "none" and (st.get("ap") or st.get("routing")):
                self.none_since = self.none_since or now
                if now - self.none_since > mins * 60:
                    self.fire("uplink", "Hotspot clients: no internet for %d min" % mins, now)
            else:
                self.none_since = None
            err = st["err"] if st["err"] and st["err"].startswith("no clients for") else None
            if err and err != self.idle_err:
                self.idle_pending = True  # one alert per idle-off event, held if rate limited
            if not err or st.get("ap"):  # cleared, or JumpBox is on again
                self.idle_pending = False
            if self.idle_pending and self.fire("idle_off", err, now):
                self.idle_pending = False
            if err != self.idle_err:
                self.idle_err = err
                self.store.set("alerts.idle_err", err)
        for mid, (mod, _, _) in list(self.mods.live.items()):
            for rid, fn in mod.alert_rules():
                try:
                    text = fn()
                except Exception:
                    log.exception("alert rule %s.%s failed", mid, rid)
                    continue
                if text:
                    self.fire("%s.%s" % (mid, rid), text, now)

    # ---- HTTP ----
    def _view(self):
        s = self.store
        return {"battery_pct": s.get("alerts.battery_pct", 15), "uplink_min": s.get("alerts.uplink_min", 10),
                "ntfy_enabled": bool(s.get("alerts.ntfy_enabled", False)), "ntfy_url": s.get("alerts.ntfy_url", ""),
                "token_set": bool(s.get("alerts.ntfy_token")), "recent": list(self.recent)}

    async def _get(self, req):
        return Response.json(self._view())

    def _check(self, k, v):
        if k in ("battery_pct", "uplink_min"):
            hi = 99 if k == "battery_pct" else 1440
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= hi:
                raise ValueError("%s: expected a whole number from 1 to %d" % (k, hi))
        elif k == "ntfy_enabled":
            if not isinstance(v, bool):
                raise ValueError("ntfy_enabled: expected true or false")
        elif k == "ntfy_url":
            if v != "" and not (isinstance(v, str) and _URL.fullmatch(v) and v.startswith(self.schemes)):
                raise ValueError("ntfy_url must be an https:// address")
        elif k == "ntfy_token":
            if not isinstance(v, str) or not _TOKEN.fullmatch(v):
                raise ValueError("ntfy_token: no spaces or control characters")
        else:
            raise ValueError("unknown setting " + str(k)[:40])
        return v

    async def _post(self, req):
        body = req.json()
        if not isinstance(body, dict):
            return Response.error(400)
        try:
            clean = {k: self._check(k, v) for k, v in body.items()}
        except ValueError as e:
            return Response.json({"err": str(e)}, 400)
        for k, v in clean.items():
            self.store.set("alerts." + k, v)
        self.store.log("action", "web", req.peer[0] if req.peer else "?", "alerts settings")
        return Response.json({"ok": True})

"""CYD screen: the cydscreen service's controls (status, screen settings, firmware, the CYD radio's scan and listen-only
monitor, a board's Bluetooth scan, Cast (a board's VNC viewer), captures, benchmark) over its app socket /run/cydscreen/app.sock (cydsock.py).

With no socket every action answers 503 with cydsock.DOWN and the page shows only that; nothing is logged for it.
"""
import asyncio
import os
import base64
import re
import time

from . import ActionError, Module
from .. import cydsock
from ..auth import client_ip
from ..http import SECURITY, Response

CAPTURE = re.compile(r"cyd-\d{8}-\d{6}\.pcap")
VIDEO_FILE = re.compile(r"file:(?![.])[\w .-]{1,80}")   # a name in Videos: no path, no leading dot
VIDEO_URL = re.compile(r"url:https?://[^\x00-\x20\x7f]{1,490}")   # no spaces or control characters
VIDEO_QUALITIES = (30, 40, 50, 60, 70, 80, 90, 95)   # the video's JPEG quality: the page's choices (the service: 30-95)
APP_ID = re.compile(r"[A-Za-z0-9._-]{1,63}")   # an app's id (Screens: open on the CYD)
KEY = re.compile(r"[A-Za-z0-9_.-]{1,40}")
CAST_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}")   # what the board takes (cydcast.HOST)
CHUNK = 65536
# cydscreen's own waits: on grove_wifi an op borrows Grove (up to 15 s for that link, then 5 s for its start); the scan
# then waits up to 8 s for its result; a switch to a Wi-Fi setup checks the join for up to 20 s (plus its link jobs)
BORROW_S, SCAN_S, JOIN_S = 20.0, 30.0, 35.0
CAST_S = 7.0   # cast-start/stop/resume: cydscreen waits up to 5 s for the board's answer
DIAG_EVERY_S = 60.0   # Home's CYD card: uptime, resets, Wi-Fi drops from diag, asked at most this often
DIAG_KEYS = ("uptime_s", "boots", "reset", "wifi_drops", "wifi_reason")


def _int(b, key, lo, hi):
    v = b.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError("%s: expected a whole number from %d to %d" % (key, lo, hi))
    return v


def _bool(b, key, default=False):
    v = b.get(key, default)
    if not isinstance(v, bool):
        raise ValueError("%s: expected true or false" % key)
    return v


def capture_name(b):
    n = b.get("name")
    if not isinstance(n, str) or not CAPTURE.fullmatch(n):
        raise ValueError("bad capture name")
    return n


def check_setting(schema, key, value):
    """value checked against cydscreen's own schema for key; ValueError if not."""
    if not isinstance(key, str) or not KEY.fullmatch(key) or key not in schema:
        raise ValueError("unknown setting")
    d = schema[key] or {}
    t = d.get("type")
    if t == "bool":
        if not isinstance(value, bool):
            raise ValueError("expected on or off")
    elif t == "int":
        lo, hi = d.get("min"), d.get("max")
        if isinstance(value, bool) or not isinstance(value, int) or (lo is not None and value < lo) or (hi is not None and value > hi):
            raise ValueError("expected a whole number from %s to %s" % (lo, hi))
    elif t == "choice":
        if value not in (d.get("choices") or []):
            raise ValueError("expected one of " + ", ".join(map(str, d.get("choices") or [])))
    elif t == "str":
        if not isinstance(value, str) or len(value) > 64 or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("expected up to 64 characters")
    else:
        raise ValueError("this setting can't be changed here")
    return value


def video_source(b):
    v = b.get("source")
    if v != "pattern" and not (isinstance(v, str) and (VIDEO_FILE.fullmatch(v) or VIDEO_URL.fullmatch(v) and len(v) <= 500)):
        raise ValueError("source: pattern, file:<name in Videos> or url:<http(s) link, up to 500 characters>")
    return v


class Cyd(Module):
    id, title = "cyd", "CYD screen"
    quiet = ("state", "settings", "monitor-state", "captures", "firmware", "video-state", "sinks", "videos", "screens", "diag")

    def __init__(self, path=cydsock.PATH):
        super().__init__()
        self.path = path
        self.diag_t, self.diag = None, {}   # when diag was last asked (monotonic), its DIAG_KEYS ({}: refused or failed)

    def ask(self, obj, timeout=2.0):
        try:
            return cydsock.request(obj, timeout, self.path)
        except cydsock.CydDown as e:
            raise ActionError(503, str(e), down=True)
        except cydsock.CydError as e:
            raise ActionError(409, str(e))

    def status(self):   # /api/modules: a tile's badge; never raises, never logs
        try:
            s = cydsock.request({"cmd": "status"}, 1.0, self.path)
        except (cydsock.CydDown, cydsock.CydError):
            return {"running": False, "installed": os.path.isdir(os.path.dirname(self.path))}   # the screen app's CYD tab test
        # Home's CYD card: how it is connected and what it is doing (cydscreen's own words)
        text = lambda k: (s.get(k) or {}).get("text") if isinstance(s.get(k), dict) else None
        return {"running": True, "link": s.get("link"), "busy": s.get("busy"), "state": s.get("state"), "mode": s.get("mode"),
                "connected": text("connected"), "powered": text("powered"), "on_battery": s.get("on_battery"),
                "fps": (s.get("connected") or {}).get("fps") if isinstance(s.get("connected"), dict) else None,
                "touch": s.get("touch"), "screen": s.get("screen"), "port": s.get("port"), **self.light_diag(s.get("state") == "linked")}

    def light_diag(self, linked):
        """diag's few stats for Home, asked at most once a minute and only while a CYD is linked (a read: never "use");
        {} when refused (firmware older than 0.12.1) or failed."""
        if not linked:
            self.diag_t = None   # the next link asks at once: the CYD may have restarted
            return {}
        now = time.monotonic()
        if self.diag_t is None or now - self.diag_t >= DIAG_EVERY_S:
            self.diag_t = now
            try:
                d = cydsock.request({"cmd": "diag"}, 3.0, self.path).get("diag")
            except (cydsock.CydDown, cydsock.CydError):
                d = None
            self.diag = {k: d[k] for k in DIAG_KEYS if k in d} if isinstance(d, dict) else {}
        return self.diag

    def actions(self):
        def state(b):
            try:
                # "use": the open page keeps the CYD awake (Home's status() doesn't)
                return dict(cydsock.request({"cmd": "status", "use": True}, 2.0, self.path), running=True)
            except cydsock.CydDown:
                return {"running": False, "msg": cydsock.DOWN}
            except cydsock.CydError as e:
                raise ActionError(409, str(e))

        def set_(b):
            schema = self.ask({"cmd": "settings"}).get("schema") or {}
            key = b.get("key")
            value = check_setting(schema, key, b.get("value"))
            # a Wi-Fi setup runs the service's join check first
            return self.ask({"cmd": "set", "key": key, "value": value}, JOIN_S if key == "setup" else 2.0)

        def monitor(b):
            return self.ask({"cmd": "monitor", "hop": _bool(b, "hop", True), "channel": _int(b, "channel", 1, 13),
                             "seconds": _int(b, "seconds", 10, 3600), "full": _bool(b, "full")}, BORROW_S)

        def bench(b):
            s = _int(b, "seconds", 1, 10)
            return self.ask({"cmd": "bench", "seconds": s}, max(10.0, s + 5.0))

        def ble_scan(b):   # the service: up to 5 s to start it, then the scan's seconds + 5 for its result
            s = _int({"seconds": b.get("seconds", 10)}, "seconds", 1, 30)
            return self.ask({"cmd": "ble-scan", "seconds": s}, s + 15.0)

        def cast_scan(b):   # the service: up to 5 s for the board, then the scan's seconds + 5 for its result; 2 s margin
            s = _int({"seconds": b.get("seconds", 3)}, "seconds", 1, 10)
            return self.ask({"cmd": "cast-scan", "seconds": s}, s + 12.0)

        def cast_start(b):   # the password goes to cydscreen and nowhere else: never in an error, the log or a reply
            host, pw = b.get("host"), b.get("password", "")
            if not isinstance(host, str) or not CAST_HOST.fullmatch(host):
                raise ValueError("host: a host name or address (letters, digits, dots and dashes)")
            if not isinstance(pw, str) or len(pw) > 8 or any(not " " <= c <= "~" for c in pw):
                raise ValueError("password: at most 8 plain characters (letters, digits, symbols)")
            return self.ask({"cmd": "cast-start", "host": host, "port": _int({"port": b.get("port", 5900)}, "port", 1, 65535),
                             "password": pw, "save": _bool(b, "save")}, CAST_S)

        def cast_approve(b):   # Accept casts: the answer; a cast asking for its VNC password: the password (sent on, never
            answer = b.get("answer")   # in an error, the log or a reply) and save (the board keeps it, with always)
            if not isinstance(answer, str) or answer not in ("deny", "once", "always"):
                raise ValueError("answer: deny, once or always")
            req = {"cmd": "cast-approve", "answer": answer}
            if "password" in b or "save" in b:
                pw = b.get("password", "")
                if not isinstance(pw, str) or len(pw) > 8 or any(not " " <= c <= "~" for c in pw):
                    raise ValueError("password: at most 8 plain characters (letters, digits, symbols)")
                req.update(password=pw, save=_bool(b, "save"))
            return self.ask(req, CAST_S)

        def cast_forget(b):   # Accept casts: a device allowed always (who: addr and name as listed), or all of them
            if _bool(b, "all"):
                return self.ask({"cmd": "cast-forget", "all": True}, CAST_S)
            addr, name = b.get("addr"), b.get("name")
            if not isinstance(addr, str) or not re.fullmatch(r"[0-9.]{7,15}", addr):
                raise ValueError("addr: the device's address, as listed")
            if not isinstance(name, str) or len(name) > 63:
                raise ValueError("name: the device's desktop name, as listed")
            return self.ask({"cmd": "cast-forget", "addr": addr, "name": name}, CAST_S)

        def video(b):
            req = {"cmd": "video", "source": video_source(b), "seconds": _int({"seconds": b.get("seconds", 0)}, "seconds", 0, 3600)}
            picture, quality = b.get("picture", "half"), b.get("quality", 50)
            if picture not in ("half", "full"):
                raise ValueError("picture: half or full")
            if type(quality) is not int or quality not in VIDEO_QUALITIES:
                raise ValueError("quality: " + ", ".join(map(str, VIDEO_QUALITIES[:-1])) + " or " + str(VIDEO_QUALITIES[-1]))
            req.update(picture=picture, quality=quality)
            if b.get("sink") not in (None, ""):
                sink = b["sink"]
                if not isinstance(sink, str) or sink not in (self.ask({"cmd": "sinks"}).get("sinks") or []):
                    raise ValueError("sink: not one of the sound outputs")
                req["sink"] = sink
            return self.ask(req, 8.0)

        def toggle(cmd, key):   # pause/mute: no body toggles, true/false sets
            return lambda b: self.ask(dict({"cmd": cmd}, **({key: _bool(b, key)} if key in b else {})))

        def volume(b):
            if "step" in b:
                v = b["step"]
                if isinstance(v, bool) or not isinstance(v, int) or v not in (-1, 1):
                    raise ValueError("step: -1 or 1")
                return self.ask({"cmd": "video-volume", "step": v})
            return self.ask({"cmd": "video-volume", "percent": _int(b, "percent", 0, 150)})

        def one_of(cmd, key, choices, wait=2.0):
            def go(b):
                v = b.get(key)
                if not isinstance(v, str) or v not in choices:
                    raise ValueError("%s: %s" % (key, ", ".join(choices[:-1]) + " or " + choices[-1]))
                return self.ask({"cmd": cmd, key: v}, wait)
            return go

        def open_(b):
            v = b.get("id")
            if not isinstance(v, str) or not APP_ID.fullmatch(v):
                raise ValueError("id: an app's id (letters, digits, . _ -; up to 63)")
            return self.ask({"cmd": "screens-open", "id": v})


        return {
            "state": state,
            "screens": lambda b: self.ask({"cmd": "screens"}),
            "screens-keyboard": one_of("screens-keyboard", "to", ("cp0", "cyd", "toggle")),
            "screens-close": one_of("screens-close", "which", ("cp0", "cyd", "both"), 5.0),   # closing waits up to 3 s for the app to end
            "screens-open": open_,
            "screens-move-up": lambda b: self.ask({"cmd": "screens-move-up"}),
            "video": video,
            "video-pause": toggle("video-pause", "paused"),
            "video-mute": toggle("video-mute", "muted"),
            "video-volume": volume,
            "videos": lambda b: self.ask({"cmd": "videos"}),
            "video-stop": lambda b: self.ask({"cmd": "video-stop"}),
            "video-state": lambda b: self.ask({"cmd": "video-state"}),
            "sinks": lambda b: self.ask({"cmd": "sinks"}),
            "settings": lambda b: self.ask({"cmd": "settings"}),
            "set": set_,
            "scan": lambda b: self.ask({"cmd": "scan"}, SCAN_S),
            "ble-scan": ble_scan,
            "cast-scan": cast_scan,
            "cast-start": cast_start,
            "cast-stop": lambda b: self.ask({"cmd": "cast-stop"}, CAST_S),
            "cast-resume": lambda b: self.ask({"cmd": "cast-resume"}, CAST_S),
            "cast-accept": lambda b: self.ask({"cmd": "cast-accept", "on": _bool(b, "on", None)}),   # a setting: no board wait
            "cast-approve": cast_approve,
            "cast-forget": cast_forget,
            "monitor": monitor,
            "monitor-stop": lambda b: self.ask({"cmd": "monitor-stop"}),
            "monitor-state": lambda b: self.ask({"cmd": "monitor-state"}),
            "captures": lambda b: self.ask({"cmd": "captures"}),
            "capture-delete": lambda b: self.ask({"cmd": "capture-delete", "name": capture_name(b)}),
            "firmware": lambda b: self.ask({"cmd": "firmware"}),
            "firmware-update": lambda b: self.ask({"cmd": "firmware-update", "force": _bool(b, "force")}, BORROW_S),
            "bench": bench,
            "diag": lambda b: self.ask({"cmd": "diag"}, 8.0),   # a read: never "use": true
        }

    def routes(self):
        return [("GET", "capture", self._download)]

    async def _download(self, req):
        """GET ?name=cyd-...pcap: the capture streamed from cydscreen in 64 KiB capture-read pieces."""
        from urllib.parse import parse_qs
        name = (parse_qs(req.query).get("name") or [""])[0]
        if not CAPTURE.fullmatch(name):
            return Response.json({"err": "bad capture name"}, 400)
        loop = asyncio.get_running_loop()

        def read(off):
            r = cydsock.request({"cmd": "capture-read", "name": name, "offset": off, "len": CHUNK}, 2.0, self.path)
            return base64.b64decode(r.get("data") or "", validate=True), bool(r.get("eof")), int(r.get("size") or 0)

        try:
            data, eof, size = await loop.run_in_executor(None, read, 0)
        except cydsock.CydDown as e:
            return Response.json({"err": str(e)}, 503)
        except (cydsock.CydError, ValueError) as e:
            return Response.json({"err": str(e)}, 404)
        who = client_ip(req)
        self.hub.log("cyd", "capture %s downloaded by %s" % (name, who))
        w = req.writer
        hdrs = [("Content-Type", "application/vnd.tcpdump.pcap"), ("Content-Length", str(size)),
                ("Content-Disposition", 'attachment; filename="%s"' % name), ("Cache-Control", "no-store")]
        w.write(("HTTP/1.1 200 OK\r\n" + "".join("%s: %s\r\n" % kv for kv in hdrs + SECURITY)
                 + "Connection: close\r\n\r\n").encode("latin-1"))
        sent = 0
        try:
            while True:
                piece = data[:max(0, size - sent)]   # never more than the Content-Length promised
                w.write(piece)
                await w.drain()
                sent += len(piece)
                if eof or not data or sent >= size:
                    break
                data, eof, _ = await loop.run_in_executor(None, read, sent)
        except (cydsock.CydDown, cydsock.CydError, ValueError, ConnectionError):
            pass   # short body + close: the browser sees a failed download, not a wrong file
        w.close()
        return None


MODULE = Cyd

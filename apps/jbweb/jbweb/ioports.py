"""Home's cp0 ports (core; the I/O page before 0.5.9): the Cardputer's Ports tab on the web, read-only from
jumpboxd's "ports" and "port <name>" ctl replies, plus "grove scan", and the Cap card (capcard.py).
GET /api/io -> {ports: [{name, st, sum, det: [lines]}]} in jumpboxd's order (st: 0 off,
1 busy, 2 up, 3 fault/live; absent ports left out by jumpboxd)."""
import asyncio
import re

from .capcard import CapCard
from .ctl import CtlDown
from .http import Response

NAMES = ("eth", "usba", "usbc1", "usbc2", "console", "power", "grove", "cap", "hdmi", "audio", "cam", "sd")
_WORD = re.compile(r'"((?:[^"\\]|\\.)*)"|(\S+)')


def words(text):
    """A ctl reply's words: bare, or "quoted" with \\" and \\\\ escaped (ctl_quote in jumpbox's ctl.c)."""
    return [re.sub(r"\\(.)", r"\1", q) if q or b == "" else b for q, b in _WORD.findall(text)]


def parse_ports(text):
    w, out = words(text), []
    for i in range(0, len(w) - 2, 3):
        if w[i] in NAMES and w[i + 1].lstrip("-").isdigit():
            out.append({"name": w[i], "st": int(w[i + 1]), "sum": w[i + 2]})
    return out


class IO:
    def __init__(self, app):
        self.app = app
        app.route("GET", "/api/io", self._ports)
        app.route("POST", "/api/io/grove_scan", self._scan)
        self.cap = CapCard(app)

    def read(self):
        ok, text = self.app.ctl.cmd("ports")
        if not ok:
            raise CtlDown(text)
        ports = parse_ports(text)
        for p in ports:
            ok, det = self.app.ctl.cmd("port " + p["name"])
            p["det"] = words(det) if ok else []
        return {"ports": ports}

    async def _ports(self, req):
        try:
            return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.read))
        except CtlDown:
            return Response.json({"err": "jumpboxd not running"}, 503)

    async def _scan(self, req):
        try:
            ok, text = await asyncio.get_running_loop().run_in_executor(None, self.app.ctl.cmd, "grove scan")
        except CtlDown:
            return Response.json({"err": "jumpboxd not running"}, 503)
        self.app.store.log("action", "web", req.peer[0] if req.peer else "?", "grove scan: %s" % ("ok" if ok else text))
        return Response.json({"ok": True} if ok else {"err": text}, 200 if ok else 409)

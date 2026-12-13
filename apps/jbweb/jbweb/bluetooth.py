"""Bluetooth (core, the System page's Bluetooth pane and the BLE explorer page).

Devices cp0 knows (scan, pair, connect, disconnect, trust, remove, serial port): root helper verbs (jbweb-script@<verb>,
allowed by 50-jbweb.rules): bt-list, bt-scan and bt-<op>-<MAC as 12 hex digits>; the helper re-checks the MAC and runs
bluetoothctl (rfcomm and sdptool for the serial port). Nothing from the page but a MAC reaches it, checked here first.
Helper exit 4: bluetooth.service is off (cp0-tune switches it off): the page says so and points at Services.

cp0's own side (reach cp0 over Bluetooth: PAN, the serial console, the pairing window and its code) and the BLE
explorer: jbweb-btd (root, jbweb/btd.py) on its socket, one JSON line each way, every field checked here and there.
A watch connection brings its state, log lines (into jbweb's log) and BLE notifications (SSE "bt", "ble").
The Cardputer reaches it through jbweb's ctl socket: "bt status", "bt discoverable", "bt confirm 0|1", "bt diag".

GET  /api/bluetooth                {devices: [...]} (each with can_tether: it offers NAP, so cp0 can use its internet)
GET  /api/bluetooth/diag           jbweb-btd's pairing diagnostics (adapter, agent, window, last refusals, paired devices)
POST /api/bluetooth/scan           {devices: [...]}  (about 8 s of listening)
POST /api/bluetooth/<op> {mac}     {ok, out}
POST /api/bluetooth/serial {mac, on}   bind/release /dev/rfcommN to the device's SPP channel (from SDP)
GET  /api/bluetooth/state          jbweb-btd's state (blocked: true while Bluetooth is switched off, rfkill: pairing, scans and PAN then refuse); POST .../discoverable {}, .../confirm {accept}, .../settings {pan?, spp?}
POST /api/ble/scan {secs} | connect {mac} | read {id} | write {id, hex, response, confirm} | notify {id, on}
     | disconnect {} | stop {} (the page went away: notifications off);  GET /api/ble/tree
"""
import asyncio
import json
import logging
import re
import socket
import threading
import time

from .http import Response

log = logging.getLogger("jbweb.bluetooth")
MAC = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")
GATT_ID = re.compile(r"service[0-9a-f]{4}(/char[0-9a-f]{4}(/desc[0-9a-f]{4})?)?")
HEX = re.compile(r"([0-9a-f]{2}){1,512}")
RFCOMM = re.compile(r"(rfcomm[0-9]{1,2}) ([0-9A-F]{2}(?::[0-9A-F]{2}){5}) ([0-9]{1,2})")
OPS = ("pair", "connect", "disconnect", "trust", "remove")
OFF = "Bluetooth is off: turn it on in Services"
BTD_SOCK = "/run/jbweb-btd/ctl"
RETRY = 5.0


def parse(out):
    """The helper's bt-list lines: dev <MAC> <paired> <trusted> <connected> <rssi or -> <icon or -> <serial 0|1> <name>
    (serial: the device offers a Serial Port)."""
    rows = []
    for line in out.splitlines():
        f = line.split(" ", 8)
        if len(f) < 8 or f[0] != "dev" or not MAC.fullmatch(f[1]):
            continue
        rssi = f[5]
        rows.append({"mac": f[1].upper(), "paired": f[2] == "1", "trusted": f[3] == "1", "connected": f[4] == "1",
                     "rssi": int(rssi) if re.fullmatch(r"-?\d{1,3}", rssi) else None,
                     "kind": "" if f[6] == "-" else f[6][:32], "serial": f[7] == "1",
                     "name": (f[8] if len(f) > 8 else "").strip()[:64]})
    rows.sort(key=lambda d: (not d["connected"], not d["paired"], -(d["rssi"] or -999)))
    return rows


class BtdDown(Exception):
    """jbweb-btd is not there (bluetooth.service off, or not installed)."""


class BtdLink:
    """jbweb's end of jbweb-btd's socket: request() for one op, watch() (a thread) for the event stream."""

    def __init__(self, path, on_event):
        self.path, self.on_event, self.stopped = path, on_event, False

    def _connect(self, timeout):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(self.path)
        except OSError:
            s.close()
            raise BtdDown()
        return s

    @staticmethod
    def _lines(s):
        buf = b""
        while True:
            while b"\n" not in buf:
                d = s.recv(65536)
                if not d:
                    return
                buf += d
                if len(buf) > 1 << 20:
                    return
            line, buf = buf.split(b"\n", 1)
            yield json.loads(line)

    def request(self, obj, timeout=10.0):
        """One op -> its reply dict. BtdDown when it is not running or does not answer."""
        with self._connect(timeout) as s:
            try:
                s.sendall((json.dumps(obj) + "\n").encode())
                for r in self._lines(s):
                    return r if isinstance(r, dict) else {"ok": False, "err": "bad reply"}
            except (OSError, ValueError):
                pass
        raise BtdDown()

    def watch(self):
        """Forever (a daemon thread): the event stream; {"ev": "down"} each time it is lost, then again in RETRY s."""
        while not self.stopped:
            try:
                with self._connect(None) as s:
                    s.sendall(b'{"op": "watch"}\n')
                    for ev in self._lines(s):
                        if isinstance(ev, dict):
                            self.on_event(ev)
            except (BtdDown, OSError, ValueError):
                pass
            self.on_event({"ev": "down"})
            time.sleep(RETRY)


class Bluetooth:
    def __init__(self, app, btd_sock=BTD_SOCK):
        self.app = app
        self.lock = asyncio.Lock()
        self.state = None          # jbweb-btd's last state, None while it is down
        self.link = BtdLink(btd_sock, self._event)
        app.bt_live = self.live
        app.route("GET", "/api/bluetooth", self._list)
        app.route("POST", "/api/bluetooth/scan", self._scan)
        for op in OPS:
            app.route("POST", "/api/bluetooth/" + op, lambda req, op=op: self._op(req, op))
        app.route("POST", "/api/bluetooth/serial", self._serial)
        app.route("GET", "/api/bluetooth/state", self._state)
        app.route("GET", "/api/bluetooth/diag", lambda req: self._btd(req, {"op": "diag"}))
        app.route("POST", "/api/bluetooth/discoverable", self._discoverable)
        app.route("POST", "/api/bluetooth/confirm", self._confirm)
        app.route("POST", "/api/bluetooth/settings", self._settings)
        app.route("GET", "/api/ble/tree", lambda req: self._btd(req, {"op": "ble_tree"}))
        for op in ("scan", "connect", "read", "write", "notify", "disconnect", "stop"):
            app.route("POST", "/api/ble/" + op, lambda req, op=op: self._ble(req, op))
        auth = getattr(app, "auth", None)
        if auth is not None:
            auth.bt_handler = self.ctl_line

    def start(self):
        threading.Thread(target=self.link.watch, name="jbw-btd", daemon=True).start()

    # ---- jbweb-btd's events (the watch thread) ----
    def _event(self, ev):
        kind = ev.pop("ev", None)
        if kind == "state":
            self.state = ev
            self.app.publish_threadsafe("bt", ev)
        elif kind == "down":
            if self.state is not None:
                self.state = None
                self.app.publish_threadsafe("bt", {"down": True})
        elif kind == "log" and isinstance(ev.get("text"), str):
            self.app.store.log("bluetooth", "jbweb-btd", "cp0", ev["text"][:300])
        elif kind in ("notify", "ble"):
            self.app.publish_threadsafe("ble", ev)

    def clients(self):
        """[(name, "network" | "serial console")] connected to cp0 now."""
        s = self.state or {}
        return [(c.get("name") or "a device", what) for key, what in (("pan", "network"), ("spp", "serial console"))
                for c in (s.get(key) or {}).get("clients", [])]

    def live(self):
        """Live right now: a device connected to cp0 over Bluetooth (System -> Bluetooth)."""
        c = self.clients()
        if not c:
            return None
        return {"id": "bluetooth", "title": "Bluetooth: %s connected (%s)" % c[0],
                "detail": ", ".join("%s (%s)" % x for x in c[1:]), "href": "#system"}

    # ---- the Cardputer (jbweb's ctl socket, a pool thread) ----
    def ctl_line(self, rest):
        """"status" -> "OK <off|on|client> <secs discoverable> <code|-> <name|->" (name: the pairing device, else the
        first client; spaces as '_'); "discoverable"; "confirm 0|1"."""
        if rest == "status":
            s = self.state
            if not s or not s.get("ready"):
                return "OK off 0 - -"
            p, c = s.get("pairing"), self.clients()
            name = p["name"] if p else c[0][0] if c else "-"
            name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:24] or "-"
            return "OK %s %d %s %s" % ("client" if c else "on" if s.get("powered") else "off", s.get("discoverable", 0),
                                       p["code"] if p else "-", name)
        if rest == "diag":
            try:
                r = self.link.request({"op": "diag"})
            except BtdDown:
                return "ERR " + OFF
            if not r.get("ok"):
                return "ERR " + str(r.get("err") or "failed")[:100]
            a, last = r.get("adapter") or {}, (r.get("last_refusals") or [{}])[-1].get("why") or "-"
            return "OK %d %d %d %d %s" % (bool(a.get("powered")), bool(a.get("pairable")), r.get("window_left") or 0,
                                          bool(r.get("pending")), last.replace(" ", "_"))
        if rest == "discoverable":
            req = {"op": "discoverable"}
        elif rest in ("confirm 0", "confirm 1"):
            req = {"op": "confirm", "accept": rest == "confirm 1"}
        else:
            return "ERR unknown bt command"
        try:
            r = self.link.request(req)
        except BtdDown:
            return "ERR " + OFF
        if r.get("ok"):
            self.app.store.log("action", "screen", "cp0", "bluetooth %s" % rest)
        return "OK" if r.get("ok") else "ERR " + str(r.get("err") or "failed")[:100]

    # ---- the helper's verbs ----
    async def _verb(self, verb):
        if self.lock.locked():
            return None
        async with self.lock:
            return await asyncio.get_running_loop().run_in_executor(None, self.app.system._root_verb, verb)

    @staticmethod
    def _fail(r):
        if r is None:
            return Response.json({"err": "Another Bluetooth action is running"}, 409)
        code, out = r
        if code == 4:
            return Response.json({"err": OFF, "code": "bt_off"}, 409)
        return Response.json({"err": (out or "").strip()[-300:] or "Bluetooth failed (exit %d)" % code}, 502)

    async def _list(self, req):
        r, dg = await asyncio.gather(self._verb("bt-list"), self._ask({"op": "diag"}, 2.0))   # a hung btd must not stall the list
        if not (r and r[0] == 0):
            return self._fail(r)
        devs = self._mark(parse(r[1]))
        paired = (dg or {}).get("paired")
        tether = {p.get("mac") for p in paired if isinstance(p, dict) and p.get("can_tether")} if isinstance(paired, list) else set()
        for d in devs:
            d["can_tether"] = d["mac"] in tether
        return Response.json({"devices": devs})

    async def _scan(self, req):
        r = await self._verb("bt-scan")
        return Response.json({"devices": self._mark(parse(r[1]))}) if r and r[0] == 0 else self._fail(r)

    def _ports(self):
        m = self.app.store.get("bt.rfcomm", {})
        return m if isinstance(m, dict) else {}

    def _mark(self, devs):
        """Each device's bound serial port (rfcommN), if any."""
        by_mac = {v.get("mac"): k for k, v in self._ports().items() if isinstance(v, dict)}
        for d in devs:
            d["port"] = by_mac.get(d["mac"])
        return devs

    @staticmethod
    def _mac(req):
        body = req.json()
        mac = body.get("mac") if isinstance(body, dict) else None
        return mac.upper() if isinstance(mac, str) and MAC.fullmatch(mac) else None

    def _who(self, req):
        return req.peer[0] if req.peer else "?"

    async def _op(self, req, op):
        mac = self._mac(req)
        if not mac:
            return Response.json({"err": "bad MAC address"}, 400)
        r = await self._verb("bt-%s-%s" % (op, mac.replace(":", "").lower()))
        if r is not None and r[0] != 4:
            self.app.store.log("action", "web", self._who(req), "bluetooth %s %s: exit %d" % (op, mac, r[0]))
        if r and r[0] == 0 and op in ("disconnect", "remove"):   # the helper released its serial port too
            self.app.store.set("bt.rfcomm", {k: v for k, v in self._ports().items() if v.get("mac") != mac})
        if r and r[0] == 0:
            return Response.json({"ok": True, "out": r[1].strip()[-300:]})
        return self._fail(r)

    async def _serial(self, req):
        mac, body = self._mac(req), req.json()
        on = body.get("on") if isinstance(body, dict) else None
        if not mac or not isinstance(on, bool):
            return Response.json({"err": "expected {mac, on}"}, 400)
        r = await self._verb("bt-%s-%s" % ("rfbind" if on else "rfrelease", mac.replace(":", "").lower()))
        if r is not None and r[0] != 4:
            self.app.store.log("action", "web", self._who(req), "bluetooth serial port %s %s: exit %d" % (
                "bind" if on else "release", mac, r[0]))
        if not r or r[0] != 0:
            return self._fail(r)
        ports = {k: v for k, v in self._ports().items() if v.get("mac") != mac}
        m = RFCOMM.search(r[1]) if on else None
        if on and not m:
            return Response.json({"err": "the helper did not say which port"}, 502)
        if m:
            name = body.get("name") if isinstance(body.get("name"), str) and body.get("name").isprintable() else ""
            ports[m.group(1)] = {"mac": mac, "name": name[:64] or mac, "channel": int(m.group(3))}
        self.app.store.set("bt.rfcomm", ports)
        return Response.json({"ok": True, "port": m.group(1) if m else None})

    # ---- jbweb-btd ----
    async def _ask(self, obj, timeout=10.0):
        try:
            return await asyncio.get_running_loop().run_in_executor(None, self.link.request, obj, timeout)
        except BtdDown:
            return None

    @staticmethod
    def _reply(r, ok_status=200):
        if r is None:
            return Response.json({"err": OFF, "code": "bt_off"}, 409)
        if not r.get("ok"):
            return Response.json({"err": str(r.get("err") or "failed")[:300]}, 409)
        r.pop("ok", None)
        return Response.json(dict(r, ok=True), ok_status)

    async def _btd(self, req, obj, timeout=10.0):
        return self._reply(await self._ask(obj, timeout))

    async def _state(self, req):
        return await self._btd(req, {"op": "status"})

    async def _discoverable(self, req):
        r = await self._ask({"op": "discoverable"})
        if r and r.get("ok"):
            self.app.store.log("action", "web", self._who(req), "bluetooth: made discoverable")
        return self._reply(r)

    async def _confirm(self, req):
        body = req.json()
        if not isinstance(body, dict) or not isinstance(body.get("accept"), bool):
            return Response.json({"err": "expected {accept: true|false}"}, 400)
        r = await self._ask({"op": "confirm", "accept": body["accept"]})
        if r and r.get("ok"):
            self.app.store.log("action", "web", self._who(req), "bluetooth pairing %s" % ("accepted" if body["accept"] else "rejected"))
        return self._reply(r)

    async def _settings(self, req):
        body = req.json()
        new = {k: body[k] for k in ("pan", "spp") if isinstance(body, dict) and k in body}
        if not new or any(not isinstance(v, bool) for v in new.values()) or set(body) - {"pan", "spp"}:
            return Response.json({"err": "expected {pan?, spp?} true or false"}, 400)
        r = await self._ask(dict(new, op="set"))
        if r and r.get("ok"):
            self.app.store.log("action", "web", self._who(req), "bluetooth settings: %s" % ", ".join(
                "%s %s" % ({"pan": "network", "spp": "serial console"}[k], "on" if v else "off") for k, v in sorted(new.items())))
        return self._reply(r)

    async def _ble(self, req, op):
        body = req.json()
        if not isinstance(body, dict):
            return Response.json({"err": "expected a JSON object"}, 400)
        gid, mac = body.get("id"), body.get("mac")
        if op == "scan":
            secs = body.get("secs", 8)
            if type(secs) is not int or not 1 <= secs <= 30:
                return Response.json({"err": "secs must be 1-30"}, 400)
            return await self._btd(req, {"op": "ble_scan", "secs": secs}, secs + 10)
        if op == "connect":
            if not isinstance(mac, str) or not MAC.fullmatch(mac):
                return Response.json({"err": "bad MAC address"}, 400)
            r = await self._ask({"op": "ble_connect", "mac": mac.upper()}, 45)
            self.app.store.log("action", "web", self._who(req), "BLE connect %s: %s" % (mac.upper(), "ok" if r and r.get("ok")
                                                                                         else (r or {}).get("err", "Bluetooth off")))
            return self._reply(r)
        if op in ("disconnect", "stop"):
            return await self._btd(req, {"op": "ble_disconnect" if op == "disconnect" else "ble_stop_notify"})
        if not isinstance(gid, str) or not GATT_ID.fullmatch(gid) or "/char" not in gid:
            return Response.json({"err": "bad characteristic or descriptor id"}, 400)
        if op == "read":
            return await self._btd(req, {"op": "ble_read", "id": gid}, 30)
        if op == "notify":
            if not isinstance(body.get("on"), bool):
                return Response.json({"err": "on must be true or false"}, 400)
            return await self._btd(req, {"op": "ble_notify", "id": gid, "on": body["on"]}, 30)
        hx = body.get("hex")
        if not isinstance(hx, str) or not HEX.fullmatch(hx.lower()) or not isinstance(body.get("response"), bool):
            return Response.json({"err": "expected hex (1-512 bytes) and response true|false"}, 400)
        if body.get("confirm") is not True:   # the page asks first; a bare POST is refused
            return Response.json({"err": "confirm required"}, 400)
        r = await self._ask({"op": "ble_write", "id": gid, "hex": hx.lower(), "response": body["response"]}, 30)
        self.app.store.log("action", "web", self._who(req), "BLE write %d byte%s to %s: %s" % (
            len(hx) // 2, "" if len(hx) == 2 else "s", gid, "ok" if r and r.get("ok") else (r or {}).get("err", "Bluetooth off")))
        return self._reply(r)

"""Firewall page (core): what can reach cp0 from where, from jumpboxd's always-on nft guard (jumpbox >= 0.3.6).

GET  /api/firewall               the view below (jumpboxd's reply is read by fwstatus.py only)
POST /api/firewall/unban         {addr}  lift a ban ("fw unban <addr>")
POST /api/firewall/confirm               keep a firewall change jumpboxd armed to undo itself ("fw confirm")
POST /api/firewall/ftp_tailscale {on}    allow FTP over Tailscale or not ("fw allow-ftp-tailscale 0|1"); stored as the
                                         Backup server's ftp_tailscale setting, and sent again whenever jumpboxd's
                                         differs (it forgets it on a reboot)
POST /api/firewall/rule {action, zone, proto, port, src?, try?}   a custom allow|deny rule ("fw allow|deny ...")
POST /api/firewall/unallow {id, try?}    remove custom rule id ("fw unallow <id>")
POST /api/firewall/switch/<id> {on, try?}   a "<id>: allow all" switch in fwstatus.SWITCH_LABELS ("fw <id> all|off");
                                         /api/firewall/cambium is the old name of switch/cambium
Every change that could block something carries the requester's own connection ("via <zone> <port> <addr>"):
jumpboxd refuses one that would cut it off ("This would cut off your own connection via ..."), and the same for every
established SSH session. Safe mode ("fw safe") is the Cardputer screen's alone: jumpboxd refuses it from jbweb.
The FTP window itself is the Backup server's ftp_start/ftp_stop, which open and close the guard (backups.py).
A 30 s job (even with no browser) keeps the header's shield (app.fw_badge, the "firewall" event) and raises alerts:
FAIL_N failed SSH logins from one source within FAIL_WINDOW, and each new ban, rate limited per source by alerts.py."""
import asyncio
import fnmatch
import ipaddress
import json
import logging
import os
import re
import subprocess
import time

from . import fwstatus
from .auth import client_ip
from .ctl import CtlDown
from .http import Response
from .modules import Hub

log = logging.getLogger("jbweb")
FAIL_N, FAIL_WINDOW = 5, 600
TS_KEY = "mod.backups.s.ftp_tailscale"   # the Backup server's setting (its gear sheet shows it too)
_UPLOAD = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) upload (\S+) \((\d+) bytes\) by (\S+)$")
LEASES = ("/var/lib/NetworkManager/dnsmasq-ap0.leases", "/run/jbweb-btd/pan.leases")   # hotspot, Bluetooth PAN
# zone -> interface patterns when no fw status has been read yet (jumpbox's guard.c fw_zones)
PATTERNS = {"wifi": ["wlan0"], "eth": ["eth0", "eth0.*"], "hotspot": ["ap0"], "tailscale": ["tailscale0"],
            "bluetooth": ["pan0", "bnep*"]}
ZONE_IDS = ("wifi", "eth", "hotspot", "tailscale", "bluetooth", "other")


def connection_of(local, client, ips, patterns=PATTERNS, forwarded=False):
    """How a request reached cp0. local: (addr, port) of jbweb's socket; client: the requester (client_ip); ips:
    addresses() {ifname: [addr]}; forwarded: it came through tailscale serve (loopback + X-Forwarded-For).
    {"zone", "name", "addr", "via"}: via is the ctl words "<zone> <port> <addr>" for jumpboxd's own-connection check,
    None when no guard rule can touch the path (loopback, tailscale serve)."""
    la = (local[0] if local else "") or ""
    if la.startswith("::ffff:"):
        la = la[7:]
    if la in ("127.0.0.1", "::1"):
        if forwarded:   # tailscale serve: tailscaled hands it to loopback, the guard never sees it
            return {"zone": "tailscale", "name": "Tailscale", "addr": client, "via": None}
        return {"zone": None, "name": "this device", "addr": client, "via": None}
    ifname = next((n for n, addrs in ips.items() if la in addrs), None)
    zone = next((z for z, pats in patterns.items() if ifname and any(fnmatch.fnmatchcase(ifname, p) for p in pats)),
                "other" if ifname else None)
    if zone is None:
        return {"zone": None, "name": "an unknown interface", "addr": client, "via": None}
    return {"zone": zone, "name": fwstatus.zone_name(zone), "addr": client, "via": "%s %d %s" % (zone, local[1], client)}


def lease_names(texts):
    """dnsmasq leases ("expiry mac ip name clientid") -> {ip: name}, {mac: name}."""
    by_ip, by_mac = {}, {}
    for text in texts:
        for line in text.splitlines():
            f = line.split()
            if len(f) >= 4 and f[3] != "*":
                by_ip[f[2]] = by_mac[f[1].lower()] = f[3]
    return by_ip, by_mac


def neighbours(text):
    """`ip -j neigh` -> {ip: mac}."""
    try:
        ns = json.loads(text)
    except ValueError:
        return {}
    return {n["dst"]: n["lladdr"].lower() for n in (ns if isinstance(ns, list) else [])
            if isinstance(n, dict) and isinstance(n.get("dst"), str) and isinstance(n.get("lladdr"), str)}


def blocked_view(fw, names, now):
    """fw status' grouped drops with a name for the source (a lease's hostname, or "<switch> peer") and when."""
    peers = {p["addr"]: s["label"] + " peer" for s in fw.get("switches", []) for p in s["peers"]}
    out = []
    for b in fw.get("blocked", []):
        out.append(dict(b, name=names.get(b["src"]) or peers.get(b["src"]),
                        first_ts=now - b["first_s"], last_ts=now - b["last_s"]))
    return sorted(out, key=lambda b: b["last_s"])


def badge(fw):
    """The header shield: ok (green), temp (amber: FTP or USB/IP open for a while), armed (red: a change undoes itself
    unless confirmed), off (red: no guard), unknown."""
    if fw is None:
        return "unknown"
    if not fw["guard"]:
        return "off"
    if fw["armed_s"] > 0:
        return "armed"
    return "temp" if fw["ftp_left"] > 0 or fw["usbip"] else "ok"


def uploads(lines):
    """FTP log lines -> recent entries for the backups received."""
    out = []
    for line in lines:
        m = _UPLOAD.match(line)
        if m:
            try:
                ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            out.append({"ts": ts, "kind": "backup", "text": "Backup received over FTP: %s from %s" % (m.group(2).lstrip("/"), m.group(4))})
    return out


def addresses(text):
    """`ip -j -4 addr` -> {ifname: [addr]}."""
    try:
        ifs = json.loads(text)
    except ValueError:
        return {}
    return {i.get("ifname"): [a.get("local") for a in i.get("addr_info", []) if a.get("family") == "inet"]
            for i in (ifs if isinstance(ifs, list) else []) if isinstance(i, dict)}


def recent(fw, now):
    """jumpboxd's failures and logged drops/bans as recent entries."""
    out = [{"ts": now - f["age_s"], "kind": "fail", "text": "Failed %s login from %s%s" % (
        f["service"], f["addr"], " (%d×)" % f["count"] if f["count"] > 1 else "")} for f in fw["fails"]]
    for e in fw["events"]:
        z = fwstatus.zone_name(e["zone"])
        if e["kind"] == "ban":
            text = "Blocked %s on %s for guessing (port %d)" % (e["src"], z, e["dport"])
        else:
            text = "Dropped %s from %s on %s" % ("%s %d" % (e["proto"], e["dport"]) if e["proto"] else "a connection", e["src"], z)
        out.append({"ts": now - e["age_s"], "kind": e["kind"], "text": text})
    return out


class Firewall:
    tick_s = 30.0

    def __init__(self, app, mods, now=time.time, addrs=None):
        self.app, self.mods, self.now = app, mods, now
        self.addrs = addrs or (lambda: subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True,
                                                      text=True, timeout=5).stdout)
        self.hub = Hub(app, "firewall")
        self.bans = None   # ban addresses last seen; None until the first read (bans already there don't alert)
        self.fails = {}    # addr -> [(when, failure count jumpboxd showed)] over the last FAIL_WINDOW
        app.fw_badge = "unknown"
        app.route("GET", "/api/firewall", self._get)
        app.route("POST", "/api/firewall/unban", self._unban)
        app.route("POST", "/api/firewall/ftp_tailscale", self._ftp_tailscale)
        app.route("POST", "/api/firewall/confirm", self._confirm)
        app.route("POST", "/api/firewall/rule", self._rule)
        app.route("POST", "/api/firewall/unallow", self._unallow)
        for k in fwstatus.SWITCH_LABELS:   # the switches jbweb (and an add-on) knows; add_private() ran before
            app.route("POST", "/api/firewall/switch/" + k, lambda req, k=k: self._switch(req, k))
        app.route("POST", "/api/firewall/cambium", lambda req: self._switch(req, "cambium"))
        app.fw_live = self.live   # Home's Live strip (system.py)
        app.fw_conn = self.connection   # the header's "via" pill (/api/status)
        self._ips, self._ips_at, self.patterns = {}, -1e9, dict(PATTERNS)
        self.leases = LEASES
        self.neigh = lambda: subprocess.run(["ip", "-j", "neigh", "show"], capture_output=True, text=True, timeout=5).stdout

    def start(self):
        """Call on the loop (after app.loop is set)."""
        self.hub.every(lambda: self.tick_s, self.tick, always=True)

    def read(self):
        """fwstatus.read(), or None when jumpboxd is down or unreadable; keeps the shield in step."""
        try:
            fw = fwstatus.read(self.app.ctl)
        except CtlDown:
            fw = None
        except fwstatus.BadFw as e:
            log.warning("fw status unreadable: %s", e)
            fw = None
        if fw:
            self.patterns = {z["id"]: z["patterns"] for z in fw["zones"] if z["patterns"]} or self.patterns
        b = badge(fw)
        if b != self.app.fw_badge:
            self.app.fw_badge = b
            self.hub.publish("firewall", {"badge": b})
        return fw

    def live(self):
        """A Live-strip entry while a firewall change is armed to undo itself, else None (a fresh read)."""
        fw = self.read()
        if not fw or fw["armed_s"] <= 0:
            return None
        return {"id": "firewall", "title": "Firewall change pending", "href": "#firewall",
                "detail": "undoes itself in %d:%02d unless you confirm" % divmod(fw["armed_s"], 60)}

    def tick(self):
        fw = self.read()
        if not fw:
            return
        if fw["guard"]:
            self.resend(fw)
        self.check(fw)

    def resend(self, fw):
        """jumpboxd forgets its openings and ftp_tailscale on a reboot or upgrade: send them again while the Backup
        server's FTP or a USB/IP share still runs here (first at start, then every tick)."""
        want = bool(self.app.store.get(TS_KEY, False))
        if fw["ftp_tailscale"] != want:
            fwstatus.cmd(self.app.ctl, "fw allow-ftp-tailscale %d" % want, "allow FTP over Tailscale")
        b, u = self.mods.live.get("backups"), self.mods.live.get("usbip")
        if b and b[0].until is not None and fw["ftp_left"] == 0:
            left = int(b[0].until - b[0].clock())
            if left > 0:
                fwstatus.cmd(self.app.ctl, "fw open ftp %d" % min(240, max(1, (left + 59) // 60)), "open FTP")
        if u and u[0].shared and not fw["usbip"]:
            fwstatus.cmd(self.app.ctl, "fw open usbip", "open USB/IP")

    # ---- alerts ----
    def check(self, fw):
        """jumpboxd counts failures per source over an hour; the count within FAIL_WINDOW is the growth since the last
        sample at least that old. shortcut: a source first seen with a recent failure counts all its failures of the
        hour as recent (jumpboxd's reply has no first-failure time)."""
        now, seen = self.now(), {}
        for f in fw["fails"]:
            a, n = f["addr"], f["count"]
            hist = self.fails.get(a)
            if hist is None or n < hist[-1][1]:   # new, or jumpboxd forgot it and started again
                hist = [(now - FAIL_WINDOW, n if f["age_s"] > FAIL_WINDOW else 0)]
            hist.append((now, n))
            while len(hist) > 1 and hist[1][0] <= now - FAIL_WINDOW:
                hist.pop(0)
            seen[a] = hist
            if n - hist[0][1] >= FAIL_N:
                self.hub.alert("ssh." + a, "%d failed SSH logins from %s in the last 10 min" % (n - hist[0][1], a))
        self.fails = seen
        addrs = {b["addr"] for b in fw["bans"]}
        if self.bans is not None:
            for b in fw["bans"]:
                if b["addr"] not in self.bans:
                    self.hub.alert("ban." + b["addr"], "Blocked %s%s for guessing: %s" % (
                        b["addr"], " on " + b["zone_name"] if b["zone_name"] else "", b["why"]))
        self.bans = addrs

    # ---- who is asking ----
    def ips(self):
        """addresses(), at most every 30 s."""
        if time.monotonic() - self._ips_at > 30:
            try:
                self._ips = addresses(self.addrs())
            except (OSError, subprocess.SubprocessError):
                self._ips = {}
            self._ips_at = time.monotonic()
        return self._ips

    def connection(self, req):
        """connection_of() for this request."""
        peer = req.peer[0] if req.peer else ""
        fwd = peer in ("127.0.0.1", "::1") and bool(req.headers.get("x-forwarded-for", "").strip())
        return connection_of(getattr(req, "local", None), client_ip(req), self.ips(), self.patterns, fwd)

    def names(self):
        """{ip: hostname} from the hotspot and Bluetooth DHCP leases, by IP or (through the neighbour table) by MAC."""
        texts = []
        for p in self.leases:
            try:
                with open(p) as f:
                    texts.append(f.read(65536))
            except OSError:
                pass
        by_ip, by_mac = lease_names(texts)
        if by_mac:
            try:
                for ip, mac in neighbours(self.neigh()).items():
                    by_ip.setdefault(ip, by_mac.get(mac))
            except (OSError, subprocess.SubprocessError):
                pass
        return {k: v for k, v in by_ip.items() if v}

    # ---- the page ----
    def view(self, req=None):
        fw, now = self.read(), self.now()
        live = self.mods.live.get("backups")
        b = live[0] if live else None
        out = {"service": "down" if fw is None else "up", "badge": self.app.fw_badge}
        out.update(fw or fwstatus.parse(False, "jumpboxd is not running"))
        if fw:
            try:
                ips = addresses(self.addrs())
            except (OSError, subprocess.SubprocessError):
                ips = {}
            for z in out["zones"]:
                names = sorted(n for n in ips if any(fnmatch.fnmatchcase(n, p) for p in z["patterns"]))
                z["ifaces"] = names or z["patterns"]
                z["addr"] = next((a for n in names for a in ips[n]), None)
        rec = recent(fw, now) if fw else []
        for kind in ("backups", "usbip", "firewall"):   # jbweb's own log says who opened and closed what
            rec += [{"ts": r["ts"], "kind": kind, "text": r["text"]} for r in self.app.store.log_get(kind=kind, limit=12)]
        out["ftp"] = {"module": False, "tailscale": bool(self.app.store.get(TS_KEY, False))}
        if b:
            s = b.get_settings()
            out["ftp"].update(module=True, on=b.until is not None, minutes=s["ftp_minutes"], password_set=os.path.exists(b.hash),
                              left_s=max(0, int(b.until - b.clock())) if b.until is not None else None)
            from .modules.backups import tail
            rec += uploads(tail(b.ftp_log, 50))
        out["recent"] = sorted(rec, key=lambda r: -r["ts"])[:12]
        out["blocked"] = blocked_view(out, self.names() if out["blocked"] else {}, now)
        out["you"] = self.connection(req) if req is not None else None
        return out

    async def _get(self, req):
        return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.view, req))

    def _act(self, req, line, what, done):
        """One fw verb from the page, logged with who; jumpboxd's refusal is a 409 the page shows."""
        try:
            ok, text = self.app.ctl.cmd(line)
        except CtlDown:
            ok, text, st = False, "jumpboxd not running", 503
        else:
            st = 200 if ok else 409
        self.app.store.log("action", "web", client_ip(req), "firewall %s: %s" % (what, "ok" if ok else text))
        if ok:
            self.hub.log("firewall", done)
        return ok, ({"ok": True} if ok else {"err": text or "refused"}), st

    async def _unban(self, req):
        body = req.json()
        a = body.get("addr") if isinstance(body, dict) else None
        try:
            addr = str(ipaddress.ip_address(a if isinstance(a, str) else ""))   # not an int: ip_address(5) is 0.0.0.5
        except ValueError:
            return Response.json({"err": "bad address"}, 400)
        _, res, st = await asyncio.get_running_loop().run_in_executor(
            None, self._act, req, "fw unban " + addr, "unban " + addr, "Unblocked %s (by %s)" % (addr, client_ip(req)))
        return Response.json(res, st)

    async def _confirm(self, req):
        _, res, st = await asyncio.get_running_loop().run_in_executor(
            None, self._act, req, "fw confirm", "confirm", "Firewall change confirmed (by %s)" % client_ip(req))
        await asyncio.get_running_loop().run_in_executor(None, self.read)   # the shield turns back at once
        return Response.json(res, st)

    def _via(self, req):
        """ " via <zone> <port> <addr>" for jumpboxd's own-connection check, "" when no guard rule can touch the path."""
        v = self.connection(req)["via"]
        return " via " + v if v else ""

    async def _rule(self, req):
        body = req.json()
        if not isinstance(body, dict):
            return Response.json({"err": "expected an object"}, 400)
        act, zone, proto, port, src = (body.get(k) for k in ("action", "zone", "proto", "port", "src"))
        if act not in ("allow", "deny") or zone not in ZONE_IDS or proto not in ("tcp", "udp"):
            return Response.json({"err": "expected action allow|deny, a zone and tcp|udp"}, 400)
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            return Response.json({"err": "port must be 1-65535"}, 400)
        if src not in (None, ""):
            try:
                src = str(ipaddress.ip_address(src if isinstance(src, str) else ""))
            except ValueError:
                return Response.json({"err": "bad source address"}, 400)
        line = "fw %s %s %s %d%s%s%s" % (act, zone, proto, port, " " + src if src else "",
                                         self._via(req) if act == "deny" else "", " try" if body.get("try") is True else "")
        what = "%s %s %d on %s%s" % (act, proto, port, zone, " from " + src if src else "")
        _, res, st = await asyncio.get_running_loop().run_in_executor(
            None, self._act, req, line, what, "Custom rule: %s (by %s)" % (what, client_ip(req)))
        return Response.json(res, st)

    async def _unallow(self, req):
        body = req.json()
        i = body.get("id") if isinstance(body, dict) else None
        if not isinstance(i, int) or isinstance(i, bool) or i < 1:
            return Response.json({"err": "expected id"}, 400)
        line = "fw unallow %d%s%s" % (i, self._via(req), " try" if body.get("try") is True else "")
        _, res, st = await asyncio.get_running_loop().run_in_executor(
            None, self._act, req, line, "remove rule %d" % i, "Custom rule %d removed (by %s)" % (i, client_ip(req)))
        return Response.json(res, st)

    async def _switch(self, req, kind):
        label = fwstatus.SWITCH_LABELS[kind]
        body = req.json()
        on = body.get("on") if isinstance(body, dict) else None
        if not isinstance(on, bool):
            return Response.json({"err": "expected on: true or false"}, 400)
        line = "fw %s %s%s%s" % (kind, "all" if on else "off", self._via(req), " try" if body.get("try") is True else "")
        _, res, st = await asyncio.get_running_loop().run_in_executor(
            None, self._act, req, line, kind + " " + ("all" if on else "off"),
            "%s traffic %s (by %s)" % (label, "always allowed" if on else "limited to the port matrix", client_ip(req)))
        return Response.json(res, st)

    async def _ftp_tailscale(self, req):
        body = req.json()
        on = body.get("on") if isinstance(body, dict) else None
        if not isinstance(on, bool):
            return Response.json({"err": "expected on: true or false"}, 400)

        def run():
            ok, res, st = self._act(req, "fw allow-ftp-tailscale %d" % on, "ftp over tailscale " + ("on" if on else "off"),
                                    "FTP over Tailscale %s (by %s)" % ("allowed" if on else "off", client_ip(req)))
            if ok:   # the FTP server's own address filter follows from its next start
                self.app.store.set(TS_KEY, on)
            return res, st
        return Response.json(*await asyncio.get_running_loop().run_in_executor(None, run))

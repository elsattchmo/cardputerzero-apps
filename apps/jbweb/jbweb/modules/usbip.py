"""USB passthrough (USB/IP): share a USB device plugged into cp0 with a PC, which attaches it with usbip-win2 or
Linux usbip as if it were plugged in there.

jbweb lists /sys/bus/usb/devices by socket (jbweb/usbmap.py) and never offers the internal GL852G hub, the SR9900A
Ethernet on hub port 1 or any hub: sharing those cuts cp0 off. Share and Stop sharing go through the root helper
(packaging/jbweb-script, verbs usb-share-<busid> / usb-unshare-<busid> as jbweb-script@ instances that polkit
allows by pattern); the busid is checked here against BUSID_RE and the live list, and again by the helper, which
holds its own deny list. The helper binds the device to usbip-host and runs jbweb-usbipd.service (port 3240,
reachable from loopback, Tailscale and the hotspot subnet only: the unit's own IP filter, plus jumpboxd's firewall
while the hotspot is on) while anything is shared. A USB drive the Files module mounted is never shared.

A share ends by hand, when the device goes away, or after idle_min with no PC attached (usbip_status 2 = in use
restarts the clock). Each share is logged with who, which device and how long. auth.remote["usb"] is on while
anything is shared (the Cardputer's USB SHARED bar). jumpboxd's firewall guard opens port 3240 only while something is
shared ("fw open usbip" on each share, "fw close usbip" when the last one ends; best effort, a refusal is logged and
shown).
"""
import asyncio
import logging
import os
import re
import threading
import time

from . import Module, Setting
from .. import fwstatus
from ..auth import client_ip
from ..http import Response
from ..fileops import mounts
from ..usbmap import HUB, socket_of, usb_disks

log = logging.getLogger("jbweb.usbip")
BUSID_RE = re.compile(r"^[0-9]+-[0-9.]+$")   # always fullmatch: "$" alone lets a trailing newline through
DENY = {HUB: "the Cardputer's internal USB hub", "1-1.1": "the Cardputer's Ethernet adapter"}
DENY_IDS = {"05e3:0610": "the Cardputer's internal USB hub", "0fe6:9900": "the Cardputer's Ethernet adapter"}


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _driver(path):
    try:
        return os.path.basename(os.readlink(os.path.join(path, "driver")))
    except OSError:
        return ""


def denied(busid, ident, cls):
    """Why this device may never be shared, else None."""
    return DENY.get(busid) or DENY_IDS.get(ident) or ("a USB hub" if cls == "09" else None)


def scan(sys_root="/sys"):
    """Every USB device (not interfaces, not root hubs): [{busid, socket, id, product, driver, shared, status, deny}]."""
    base = os.path.join(sys_root, "bus/usb/devices")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    out = []
    for b in names:
        if not BUSID_RE.fullmatch(b):
            continue
        p = os.path.join(base, b)
        ident = "%s:%s" % (_read(os.path.join(p, "idVendor")), _read(os.path.join(p, "idProduct")))
        drv = _driver(p)
        ifdrv = sorted({_driver(os.path.join(p, i)) for i in os.listdir(p) if i.startswith(b + ":")} - {""})
        st = _read(os.path.join(p, "usbip_status"))
        out.append({"busid": b, "socket": socket_of(b), "id": ident,
                    "product": _read(os.path.join(p, "product")) or ident,
                    "maker": _read(os.path.join(p, "manufacturer")),
                    "driver": drv if drv not in ("usb", "") else ", ".join(ifdrv) or "none",
                    "shared": drv == "usbip-host", "status": int(st) if st.isdigit() else None,
                    "deny": denied(b, ident, _read(os.path.join(p, "bDeviceClass")))})
    return out


class Usbip(Module):
    id, title, heavy = "usbip", "USB passthrough", False
    settings = {"idle_min": Setting("int", 60, 1, 1440, label="Stop sharing after no PC attached for (min)")}
    quiet = ("status",)
    tick_s, minute = 30.0, 60.0   # tests shorten them

    def __init__(self, sys_root="/sys", root_verb=None, clock=time.monotonic, mountinfo="/proc/self/mountinfo"):
        super().__init__()
        self.sys, self.root_verb, self.clock, self.mountinfo = sys_root, root_verb, clock, mountinfo
        self.shared = {}   # busid -> {t0, seen (last time a PC was attached, or the share), by, what}
        self.lock = threading.Lock()   # one helper run at a time (executor threads)

    def start(self, hub):
        super().start(hub)
        if self.root_verb is None:
            self.root_verb = lambda verb: hub.app.system._root_verb(verb)
        self.adopt()
        hub.every(lambda: self.tick_s, self.tick, always=True)
        if getattr(hub.app, "auth", None):
            hub.app.auth.remote["usb"] = lambda: bool(self.shared)

    def stop(self):
        auth = getattr(self.hub.app, "auth", None) if self.hub else None
        if auth:
            auth.remote.pop("usb", None)
        # nothing stays exported without jbweb watching it; off the loop: the helper takes a few seconds
        busids = list(self.shared)
        if busids:
            threading.Thread(target=lambda: [self._unshare(b, "USB passthrough turned off") for b in busids]).start()

    def routes(self):
        return [("POST", "share", self.share_route), ("POST", "unshare", self.unshare_route)]

    def status(self):
        devs = [d for d in scan(self.sys) if not d["deny"]]
        now = self.clock()
        for d in devs:
            r = self.shared.get(d["busid"])
            if r:
                d["since_s"] = int(now - r["t0"])
                d["idle_left_s"] = max(0, int(r["seen"] + self.get_settings()["idle_min"] * self.minute - now))
                d["attached"] = d["status"] == 2
        return {"devices": devs, "shared": sorted(self.shared), "port": 3240}

    # ---- state ----
    def adopt(self):
        """Shares found in sysfs that jbweb has no record of (a jbweb restart) start their clocks now; records whose
        device is gone or no longer bound are closed."""
        now, live = self.clock(), {d["busid"]: d for d in scan(self.sys)}
        for b, d in live.items():
            if d["shared"] and b not in self.shared:
                self.shared[b] = {"t0": now, "seen": now, "by": "?", "what": "%s (%s) on %s" % (d["product"], d["id"], d["socket"])}
        for b in [b for b in self.shared if not (live.get(b) or {}).get("shared")]:
            self._closed(b, "the device went away")
            self._helper("usb-unshare-" + b)   # its usbipd stops with the last share
        return live

    def tick(self):
        live = self.adopt()
        now, limit = self.clock(), self.get_settings()["idle_min"] * self.minute
        for b, r in list(self.shared.items()):
            if live[b]["status"] == 2:   # a PC is attached
                r["seen"] = now
            elif now - r["seen"] >= limit:
                self._unshare(b, "no PC attached for %d min" % self.get_settings()["idle_min"])

    def _closed(self, b, why):
        r = self.shared.pop(b, None)
        if r:
            secs = int(self.clock() - r["t0"])
            self.hub.log("usbip", "USB %s %s shared by %s, stopped after %ds: %s" % (b, r["what"], r["by"], secs, why))
            log.info("usb %s unshared after %ds: %s", b, secs, why)
            if not self.shared:
                return self._fw("fw close usbip", "close USB/IP")
        return None

    def _fw(self, line, what):
        """The guard follows the shares: None, or why it didn't (logged)."""
        err = fwstatus.cmd(self.hub.ctl, line, what)
        if err:
            self.hub.log("usbip", err[0].upper() + err[1:])
        return err

    def _helper(self, verb):
        with self.lock:
            return self.root_verb(verb)

    def _unshare(self, b, why):
        code, out, err = *self._helper("usb-unshare-" + b), None
        if code == 0 or not any(d["busid"] == b and d["shared"] for d in scan(self.sys)):
            err = self._closed(b, why)
        return code, out, err

    # ---- the page ----
    def _check(self, req):
        body = req.json() if req.body else {}
        b = body.get("busid") if isinstance(body, dict) else None
        if not isinstance(b, str) or not BUSID_RE.fullmatch(b):
            raise ValueError("bad bus id")
        return b

    async def share_route(self, req):
        try:
            b = self._check(req)
        except ValueError as e:
            return Response.json({"err": str(e)}, 400)
        who = client_ip(req)
        return Response.json(*await asyncio.get_running_loop().run_in_executor(None, self._share, b, who))

    def _share(self, b, who):
        d = next((x for x in scan(self.sys) if x["busid"] == b), None)
        if not d:
            return {"err": "no such device"}, 404
        if d["deny"]:
            return {"err": "never shared: " + d["deny"]}, 403
        if b in self.shared:
            return {"err": "already shared"}, 409
        mounted = mounts(self.mountinfo)
        for disk in usb_disks(self.sys):
            for p in disk["parts"]:
                if (disk["busid"] == b or disk["busid"].startswith(b + ".")) and "/dev/" + p["dev"] in mounted:
                    return {"err": "a drive on it is mounted: unmount or eject it under Files first"}, 409
        code, out = self._helper("usb-share-" + b)
        self.hub.store.log("action", "web", who, "usbip share %s: exit %d" % (b, code))
        if code != 0:
            return {"err": out.strip() or "sharing failed", "code": code}, 502
        now = self.clock()
        what = "%s (%s) on %s" % (d["product"], d["id"], d["socket"])
        self.shared[b] = {"t0": now, "seen": now, "by": who, "what": what}
        self.hub.log("usbip", "USB %s %s shared by %s" % (b, what, who))
        err = self._fw("fw open usbip", "open USB/IP")
        return dict({"ok": True, "busid": b}, **({"fw_err": "Shared, but " + err} if err else {})), 200

    async def unshare_route(self, req):
        try:
            b = self._check(req)
        except ValueError as e:
            return Response.json({"err": str(e)}, 400)
        who = client_ip(req)

        def run():
            if b not in self.shared:
                return {"err": "not shared"}, 409
            code, out, err = self._unshare(b, "stopped by %s" % who)
            self.hub.store.log("action", "web", who, "usbip unshare %s: exit %d" % (b, code))
            if b in self.shared:
                return {"err": out.strip() or "failed", "code": code}, 502
            return dict({"ok": True}, **({"fw_err": "Stopped sharing, but " + err} if err else {})), 200
        return Response.json(*await asyncio.get_running_loop().run_in_executor(None, run))


MODULE = Usbip

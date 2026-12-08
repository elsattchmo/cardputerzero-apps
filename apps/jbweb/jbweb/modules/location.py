"""Location module: a gpsd client on one thread while the module is on; keeps only the latest TPV and SKY."""
import json
import logging
import math
import socket
import threading
import time

from . import Module, Setting

log = logging.getLogger("jbweb")
MAX_LINE = 65536
FIX = {2: "2D", 3: "3D"}


def _coord(v, lim):
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) <= lim
    return float(v) if ok else None


class Location(Module):
    id, title = "location", "Location"
    settings = {"interval": Setting("int", 10, min=5, max=60, label="Update every, seconds")}

    def __init__(self, host="127.0.0.1", port=2947, backoff=(1.0, 30.0)):
        super().__init__()
        self.addr, self.backoff = (host, port), backoff
        self.fix_at, self.tpv, self.sky, self.up, self.sock, self.thread = None, {}, {}, False, None, None
        self.stopev, self.pub_at = threading.Event(), -math.inf

    def start(self, hub):
        super().start(hub)
        self.stopev.clear()
        self.thread = threading.Thread(target=self._run, name="gpsd", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopev.set()
        s = self.sock
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()
        if self.thread:
            self.thread.join(1)  # runs on the loop thread; the thread is a daemon, so a laggard is left
            if self.thread.is_alive():
                log.warning("gpsd thread still running after stop")

    def status(self):
        t, s = self.tpv, self.sky
        lat, lon = _coord(t.get("lat"), 90), _coord(t.get("lon"), 180)
        fix = FIX.get(t.get("mode"), "none") if t and self.up else None  # a stale fix is not shown as current
        pos = fix in ("2D", "3D") and lat is not None and lon is not None
        sats = s.get("satellites")
        sats = sats if isinstance(sats, list) else None
        return {
            "gpsd": "connected" if self.up else "down", "fix": fix,
            "lat": lat if pos else None, "lon": lon if pos else None,
            "age_s": None if self.fix_at is None else round(time.monotonic() - self.fix_at),
            "time": t.get("time") if isinstance(t.get("time"), str) else None,
            "sats_used": sum(1 for x in sats if isinstance(x, dict) and x.get("used")) if sats is not None else None,
            "sats_seen": len(sats) if sats is not None else None,
            "osm": "https://www.openstreetmap.org/?mlat=%.6f&mlon=%.6f" % (lat, lon) if pos else None,
        }

    def _run(self):
        delay = self.backoff[0]
        while not self.stopev.is_set():
            try:
                if self._session():
                    delay = self.backoff[0]  # it had connected: retry soon
            except OSError:
                pass
            except Exception:
                log.exception("gpsd client failed")
            self.up = False
            self.stopev.wait(delay)
            delay = min(delay * 2, self.backoff[1])

    def _session(self):
        s = self.sock = socket.create_connection(self.addr, timeout=5)
        try:
            s.settimeout(5)  # so a stop() that races the connect still ends within one timeout
            s.sendall(b'?WATCH={"enable":true,"json":true}\n')
            self.up, buf = True, b""
            while not self.stopev.is_set():
                try:
                    d = s.recv(4096)
                except socket.timeout:
                    continue
                if not d:
                    break
                buf += d
                *lines, buf = buf.split(b"\n")
                if len(buf) > MAX_LINE or any(len(l) > MAX_LINE for l in lines):
                    break  # bad peer
                for l in lines:
                    self._line(l)
            return True
        finally:
            s.close()

    def _line(self, raw):
        try:
            o = json.loads(raw)
        except ValueError:
            return
        if not isinstance(o, dict) or o.get("class") not in ("TPV", "SKY"):
            return
        if o["class"] == "TPV":
            self.tpv = o
            if o.get("mode") in FIX:
                self.fix_at = time.monotonic()
        else:
            self.sky = o
        now = time.monotonic()
        if now - self.pub_at >= self.get_settings()["interval"]:
            self.pub_at = now
            if self.hub.app.sse:
                self.hub.publish("location", self.status())


MODULE = Location

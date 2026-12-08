"""How cp0 itself is connected, for the header, Home and the JumpBox page (one source, so every screen says the same):
the Wi-Fi it joined and Tailscale's real state, from jumpboxd's "wifi" and "ts" ctl replies (cached there, polled by
need), wlan0's address, and whether cp0 reaches the internet. jumpboxd's own status= internet/uplink are only tracked
while the JumpBox is on, and its tailscale= is the "VLANs over Tailscale" setting, not Tailscale's state.

{"wifi": {"state": "up|connecting|failed|off", "ssid", "addr"} | None (jumpboxd down or too old),
 "ts": {"state": "connected|starting|login|stopped|failed|missing|unknown", "addr", "tailnet"} | None,
 "internet": True | False | None (not checked yet, or no Wi-Fi/Ethernet link to check)}"""
import re
import socket
import threading
import time

from .ctl import CtlDown

CACHE_S = 4          # the header and the JumpBox module both ask every 5 s: one ctl round for both
INET_EVERY = 60      # s between internet checks for cp0 itself
INET_TARGET = ("1.1.1.1", 443)   # jumpboxd's check (jbd.c real_internet), over cp0's default route
TS_STATE = {"Running": "connected", "Reachable": "connected", "Starting": "starting", "NeedsLogin": "login", "NeedsMachineAuth": "login",
            "Stopped": "stopped", "missing": "missing"}
_WORD = re.compile(r'"((?:\\.|[^"\\])*)"|(\S+)')


def words(text):
    """jumpboxd's ctl words (ctl_word): bare, or double-quoted with backslash escapes."""
    return [b or re.sub(r"\\(.)", r"\1", q) for q, b in _WORD.findall(text)]


def parse_wifi(reply, addr=None):
    """"wifi" -> {"state", "ssid", "addr"}: <state> <ssid> <signal> ... (ctl.h)."""
    w = words(reply)
    if not w:
        return None
    up = w[0] == "up"
    return {"state": w[0], "ssid": (w[1] or None) if len(w) > 1 else None, "addr": addr if up else None}


def parse_ts(reply):
    """"ts" -> {"state", "addr", "tailnet"}: <state> <addr> <tailnet> <login_url> <err> [peers] (ctl.h)."""
    w = words(reply)
    if not w:
        return None
    st = TS_STATE.get(w[0], "unknown" if w[0] == "NoState" else "failed")   # NoState: not polled yet
    return {"state": st, "addr": (w[1] or None) if len(w) > 1 and st == "connected" else None,
            "tailnet": (w[2] or None) if len(w) > 2 and st == "connected" else None}


def reach(target=INET_TARGET, timeout=2.0):
    try:
        socket.create_connection(target, timeout).close()
        return True
    except OSError:
        return False


class Net:
    def __init__(self, wlan_addr, probe=reach):
        self.wlan_addr, self.probe = wlan_addr, probe
        self.lock = threading.Lock()
        self.cache, self.at = None, -1e9
        self.internet, self.inet_at, self.inet_busy = None, -1e9, False

    def _check(self):
        ok = self.probe()
        with self.lock:
            self.internet, self.inet_busy = ok, False

    def get(self, ctl, eth_up=False):
        """The net dict; blocking (two ctl round trips at most every CACHE_S): call from an executor thread."""
        now = time.monotonic()
        with self.lock:
            if self.cache is not None and now - self.at < CACHE_S:
                return dict(self.cache, internet=self.internet)
        out = {"wifi": None, "ts": None}
        try:
            ok, rest = ctl.cmd("wifi")
            out["wifi"] = parse_wifi(rest, self.wlan_addr()) if ok else None
            ok, rest = ctl.cmd("ts")
            out["ts"] = parse_ts(rest) if ok else None
        except CtlDown:
            pass
        linked = eth_up or bool(out["wifi"] and out["wifi"]["state"] == "up")
        with self.lock:
            self.cache, self.at = out, now
            if not linked:
                self.internet, self.inet_at = None, -1e9   # nothing to check over: not "no internet"
            elif not self.inet_busy and now - self.inet_at >= INET_EVERY:
                self.inet_at, self.inet_busy = now, True
                threading.Thread(target=self._check, daemon=True).start()
            return dict(out, internet=self.internet)

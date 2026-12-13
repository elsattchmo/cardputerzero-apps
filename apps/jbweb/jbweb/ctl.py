"""Client for the jumpboxd ctl socket: one line in, one `OK ...`/`ERR ...` line out."""
import re
import socket
import time

MAX_REQ = 511
MAX_REPLY = 8191   # "fw status" (zones, services, bans, events) is the longest


class CtlDown(Exception):
    pass


class Ctl:
    def __init__(self, path, timeout=1.0):
        self.path, self.timeout = path, timeout

    def cmd(self, line, timeout=None):
        """timeout: this call's own, for verbs that answer slowly (ts ping, ts up); else the client's."""
        timeout = timeout or self.timeout
        if "\n" in line or "\r" in line or len(line.encode()) > MAX_REQ:
            raise ValueError("bad ctl request")
        deadline = time.monotonic() + timeout
        buf = b""
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(timeout)
                s.connect(self.path)
                s.sendall(line.encode() + b"\n")
                while b"\n" not in buf and len(buf) <= MAX_REPLY:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise socket.timeout()
                    s.settimeout(left)
                    chunk = s.recv(1100)
                    if not chunk:
                        break
                    buf += chunk
        except OSError as e:  # includes socket.timeout
            raise CtlDown(str(e)) from e
        end = buf.find(b"\n")
        if end < 0 or end > MAX_REPLY:  # truncated at EOF, or oversize
            raise CtlDown("bad reply: no newline within %d bytes" % (MAX_REPLY + 1))
        text = buf[:end].decode("utf-8", "replace").rstrip("\r")
        if text == "OK" or text.startswith("OK "):
            return True, text[3:]
        if text == "ERR" or text.startswith("ERR "):
            return False, text[4:]
        raise CtlDown("bad reply: %r" % text[:60])


_INT = re.compile(r"-?[0-9]+", re.ASCII)


def _profile(p):
    name, vlan, addr, state = p.split(":", 3)
    if not name or state not in ("up", "down"):
        raise ValueError(p)
    return {"name": name, "vlan": int(vlan) if _INT.fullmatch(vlan) else vlan,
            "addr": addr, "up": state == "up"}


def _client(c):
    mac, at, ip = c.partition("@")
    if not mac or not at:
        raise ValueError(c)
    return {"mac": mac, "ip": None if ip in ("", "-") else ip}


def _items(raw, fn):
    out = []
    for e in raw.split(","):
        try:
            out.append(fn(e))
        except ValueError:
            pass  # skip malformed entries
    return out


def parse_status(reply):
    """Parse a status reply (with or without the leading OK) into a dict."""
    if reply.startswith("OK "):
        reply = reply[3:]
    m = re.search(r"(?:^|\s)err=(.*)$", reply, re.S)  # err is last and may hold spaces
    head, err = (reply[:m.start()], m.group(1)) if m else (reply, "-")
    raw = {}
    for tok in head.split():
        k, eq, v = tok.partition("=")
        if eq:
            raw[k] = v
    d = {k: int(v) if k != "ssid" and _INT.fullmatch(v) else v for k, v in raw.items()}
    d["profiles"] = _items(raw["profiles"], _profile) if raw.get("profiles", "-") != "-" else []
    d["clients_list"] = _items(raw["clients_list"], _client) if raw.get("clients_list", "-") != "-" else []
    d["err"] = None if err in ("", "-") else err
    return d

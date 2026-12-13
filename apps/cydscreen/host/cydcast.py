"""Cast (P4 firmware 1.2.0, CAPS "vnc"): the board shows a PC or phone over VNC. Its packets (cydproto.h VNC_*), the
names and targets the user sees or types, the Cardputer's keys as X11 keysyms, and the saved sources (cast.json:
host, port and name only, never a password: the board alone keeps one, in its NVS, when asked)."""
import json
import os
import re
import struct
import unicodedata

VNC_START, VNC_STOP, VNC_SCAN, VNC_KEY, VNC_GET = 0x1E, 0x1F, 0x20, 0x21, 0x22
VNC_STATE, VNC_RESULT, VNC_DONE = 0x94, 0x95, 0x96
VNC_SAVE = 1   # VNC_START flag: the board stores this password for this host:port
# Accept casts (CAPS "vnc_listen"): the board listens, the PC or phone connects (VNC's reverse connection)
VNC_LISTEN, VNC_ALLOWED, VNC_APPROVE, VNC_ALLOWED_R = 0x26, 0x27, 0x28, 0x99
APPROVE = ("deny", "once", "always")   # VNC_APPROVE's u8
INCOMING = 2   # VNC_STATE flags: the cast came in; host is the peer's address, port 0
LISTENING = 4  # VNC_STATE flags: the board listens now (Accept casts)
NEEDPASS = 8   # VNC_STATE flags: asking for the incoming cast's VNC password (firmware 1.2.2)
STATES = ("idle", "connecting", "on", "failed", "asking")   # CYD_VNC_*
WHYS = ("", "wifi_off", "wifi_unset", "not_joined", "connect", "auth", "password", "security", "size", "protocol",
        "lost", "stopped", "touch", "denied")   # CYD_VNC_W_*
NO_CAST = "this board has no Cast"
NO_BOARD = "no board linked"
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}")   # what the board takes (VNC_START)
PASS_MAX = 8   # VNC auth uses the first 8 characters
SAVED_MAX = 8
CAST_PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "cydscreen",
                         "cast.json")   # beside cydscreen's settings.conf


def start_payload(host, port, password, save):
    """VNC_START's payload; host "" resumes the board's last source (its saved password, if any)."""
    h, pw = host.encode("ascii"), password.encode("ascii")
    return bytes([len(h)]) + h + struct.pack("<H", port) + bytes([len(pw)]) + pw + bytes([VNC_SAVE if save else 0])


def approve_payload(answer, password="", save=False):
    """VNC_APPROVE's payload: the answer alone, or with a password (an incoming cast asking for one) and Save."""
    if not password and not save:
        return bytes([APPROVE.index(answer)])
    pw = password.encode("ascii")
    return bytes([APPROVE.index(answer), VNC_SAVE if save else 0, len(pw)]) + pw


def clean(b):
    """Remote text (mDNS names, desktop names, reasons) as plain text: UTF-8 with replacement, control characters
    (C0, DEL, C1) removed."""
    return "".join(c for c in b.decode("utf-8", "replace") if unicodedata.category(c) != "Cc")


def _strings(p, o, n):
    """n length-prefixed byte strings from p at o; ValueError when one runs past the end."""
    out = []
    for _ in range(n):
        if o >= len(p) or o + 1 + p[o] > len(p):
            raise ValueError("a VNC packet cut short")
        out.append(p[o + 1:o + 1 + p[o]])
        o += 1 + p[o]
    return out


def parse_state(p):
    """VNC_STATE: u8 state, u8 why, u16 w, u16 h, u16 port, u8 flags, then host, name and reason (u8 length each)."""
    if len(p) < 9:
        raise ValueError("VNC_STATE too short")
    s, why, w, h, port, flags = struct.unpack_from("<BBHHHB", p)
    host, name, reason = _strings(p, 9, 3)
    state = STATES[s] if s < len(STATES) else "failed"
    return {"state": state, "why": WHYS[why] if why < len(WHYS) else "protocol", "w": w, "h": h, "port": port,
            "saved_pw": bool(flags & 1), "incoming": bool(flags & INCOMING), "listening": bool(flags & LISTENING),
            "needs_password": state == "asking" and bool(flags & NEEDPASS), "host": clean(host), "name": clean(name),
            "reason": clean(reason), "busy": state in ("connecting", "on", "asking")}


def parse_allowed(p):
    """VNC_ALLOWED_R: u8 count, then "address|desktop name" (u8 length each), oldest first -> [{addr, name}]."""
    if not p:
        raise ValueError("VNC_ALLOWED_R too short")
    out = []
    for e in _strings(p, 1, p[0]):
        addr, _, name = e.partition(b"|")
        out.append({"addr": clean(addr), "name": clean(name)})
    return out


def parse_result(p):
    """VNC_RESULT: u8 ipv4[4], u16 port, then name and host (u8 length each)."""
    if len(p) < 6:
        raise ValueError("VNC_RESULT too short")
    name, host = _strings(p, 6, 2)
    return {"ip": "%d.%d.%d.%d" % tuple(p[:4]), "port": struct.unpack_from("<H", p, 4)[0], "name": clean(name),
            "host": clean(host)}


def parse_target(text):
    """What the user typed: host, host:N (N < 100 a display, port 5900 + N) or host:port. ValueError says why."""
    host, colon, port = text.strip().partition(":")
    if not HOST.fullmatch(host):
        raise ValueError("Type a host name or address: letters, digits, dots and dashes.")
    if not colon:
        return host, 5900
    if not re.fullmatch(r"[0-9]{1,5}", port) or int(port) > 65535:
        raise ValueError("After the colon: a display (0-99) or a port (100-65535).")
    n = int(port)
    return host, 5900 + n if n < 100 else n


def check_password(pw):
    """A VNC password: printable ASCII, at most 8 characters, else ValueError."""
    if len(pw) > PASS_MAX or any(not " " <= c <= "~" for c in pw):
        raise ValueError("A VNC password is at most 8 plain characters (letters, digits, symbols).")


# ---- the Cardputer's keys (evdev codes) as X11 keysyms; characters as apps/terminal/src/keys.c (US rows) ----
KEYSYMS = {42: 0xFFE1, 54: 0xFFE2, 29: 0xFFE3, 97: 0xFFE4, 56: 0xFFE9, 100: 0xFFEA, 125: 0xFFEB, 58: 0xFFE5,
           14: 0xFF08, 15: 0xFF09, 28: 0xFF0D, 96: 0xFF0D, 1: 0xFF1B, 102: 0xFF50, 105: 0xFF51, 103: 0xFF52,
           106: 0xFF53, 108: 0xFF54, 104: 0xFF55, 109: 0xFF56, 107: 0xFF57, 110: 0xFF63, 87: 0xFFC8, 88: 0xFFC9,
           **{59 + i: 0xFFBE + i for i in range(10)}}   # F1-F10 are 59-68, F11 87, F12 88
KEY_DELETE = 111   # Fn+Del on the Cardputer: Ctrl+Alt+Del
CTRL_ALT_DEL = (0xFFE3, 0xFFE9, 0xFFFF)
_ROWS = ((2, "1234567890", "!@#$%^&*()"), (16, "qwertyuiop", "QWERTYUIOP"), (30, "asdfghjkl", "ASDFGHJKL"),
         (44, "zxcvbnm", "ZXCVBNM"))
_PUNCT = {57: "  ", 12: "-_", 13: "=+", 26: "[{", 27: "]}", 43: "\\|", 40: "'\"", 41: "`~", 39: ";:", 51: ",<",
          52: ".>", 53: "/?"}


def char_for(code, shift):
    """The character a key types (US layout), "" for none."""
    for first, plain, shifted in _ROWS:
        if first <= code < first + len(plain):
            return (shifted if shift else plain)[code - first]
    pair = _PUNCT.get(code)
    return pair[bool(shift)] if pair else ""


def key_events(code, value, shift):
    """An evdev key event (value 0 up, 1 down, 2 repeat) as [(keysym, down)]: a character's own keysym (Latin-1:
    the character), the others from KEYSYMS; KEY_DELETE is Ctrl+Alt+Del, on press only."""
    if code == KEY_DELETE:
        return [(k, True) for k in CTRL_ALT_DEL] + [(k, False) for k in reversed(CTRL_ALT_DEL)] if value == 1 else []
    c = char_for(code, shift)
    sym = ord(c) if c else KEYSYMS.get(code)
    return [(sym, value != 0)] if sym is not None else []


# ---- the saved sources ----
def load_saved(path):
    """The saved sources, most recent first: [{host, port, name}]; [] when there is no (readable) file."""
    try:
        with open(path) as f:
            v = json.load(f)
    except (OSError, ValueError):
        return []
    return [{"host": s["host"], "port": s["port"], "name": s.get("name", "")} for s in v if isinstance(s, dict)
            and isinstance(s.get("host"), str) and isinstance(s.get("port"), int)][:SAVED_MAX] if isinstance(v, list) else []


def remember(path, host, port, name):
    """host:port first in the saved list (one entry each, SAVED_MAX at most). Only host, port and name are written."""
    keep = [s for s in load_saved(path) if (s["host"], s["port"]) != (host, port)]
    saved = [{"host": host, "port": port, "name": name}] + keep[:SAVED_MAX - 1]
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(saved, f)
    os.replace(tmp, path)

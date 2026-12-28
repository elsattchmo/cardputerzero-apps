"""JumpBox module: power, clients, VLAN profiles and settings, all through jumpboxd's ctl commands."""
import ipaddress
import re
import unicodedata

from ..ctl import CtlDown, parse_status
from . import DOWN, ActionError, BadReply, Module, Setting

NAME = re.compile(r"[A-Za-z0-9_-]{1,23}")
V4 = re.compile(r"[0-9.]{7,15}")


def _name(b):
    n = b.get("name")
    if not isinstance(n, str) or not NAME.fullmatch(n):
        raise ValueError("bad profile name")
    return n


def _ip(v, what):
    try:
        if isinstance(v, str) and V4.fullmatch(v):
            return str(ipaddress.IPv4Address(v))
    except ValueError:
        pass
    raise ValueError("bad " + what)


def profile_line(b):
    """`<name> <vlan|native> <dhcp|ip/prefix gateway> [dns=ip]` from validated fields."""
    vlan = b.get("vlan")
    if vlan != "native" and (isinstance(vlan, bool) or not isinstance(vlan, int) or not 1 <= vlan <= 4094):
        raise ValueError("vlan must be native or 1-4094")
    parts = [_name(b), str(vlan)]
    addr = b.get("addr")
    if addr == "dhcp":
        parts.append("dhcp")
    else:
        ip, _, pre = addr.partition("/") if isinstance(addr, str) else ("", "", "")
        if not (pre.isdigit() and pre.isascii() and 1 <= int(pre) <= 32):
            raise ValueError("bad address, use dhcp or a.b.c.d/prefix")
        parts += ["%s/%s" % (_ip(ip, "address"), int(pre)), _ip(b.get("gateway"), "gateway")]
    if b.get("dns"):
        parts.append("dns=" + _ip(b["dns"], "dns"))
    return " ".join(parts)


def join_string(ssid, psk):
    esc = lambda s: re.sub(r'[\\;,:"]', lambda m: "\\" + m.group(), s)
    return "WIFI:T:WPA;S:%s;P:%s;;" % (esc(ssid), esc(psk))


_TOK = re.compile(r' *(?:"((?:[^"\\]|\\.)*)"|([^ "]+))(?= |$)')   # linear: no nested repeats


def ctl_words(text):
    """Split a jumpboxd reply into words: bare, or "quoted" with \\" and \\ escapes (ctl_quote's output)."""
    out, pos = [], 0
    while True:
        m = _TOK.match(text, pos)
        if not m:
            if text[pos:].strip(" "):
                raise BadReply(text[:60])
            return out
        out.append(re.sub(r"\\(.)", r"\1", m.group(1)) if m.group(1) is not None else m.group(2))
        pos = m.end()


def _word(s):
    return '"%s"' % re.sub(r'(["\\])', r"\\\1", s)   # always quoted: ctl_word takes any word that way


def _ssid(v, what="network name"):
    """1-32 bytes of UTF-8 without control characters (what jumpboxd's ctl line can carry)."""
    try:
        ok = isinstance(v, str) and 1 <= len(v.encode()) <= 32 and not any(unicodedata.category(c) == "Cc" for c in v)
    except UnicodeEncodeError:
        ok = False
    if not ok:
        raise ValueError("%s must be 1-32 bytes, with no control characters" % what)
    return v


def _psk(v):
    if v is None or v == "":
        return ""
    if not isinstance(v, str) or not v.isascii() or not v.isprintable():
        raise ValueError("the password must be plain printable characters (letters, digits, symbols, spaces)")
    if re.fullmatch(r"[0-9A-Fa-f]{64}", v):
        raise ValueError("a 64-digit hex key can't be sent: use the Wi-Fi password (8-63 characters)")
    if not 8 <= len(v) <= 63:
        raise ValueError("the password must be 8-63 characters (or empty for an open network)")
    return v


def _int(v):
    return int(v) if re.fullmatch(r"-?[0-9]{1,9}", v) else -1


def parse_wifi(text):
    """`wifi` reply -> state, current network, via-chain step and each saved network."""
    w = ctl_words(text)
    if len(w) < 7:
        raise BadReply(text[:60])
    nets = [{"ssid": w[i], "via": w[i + 1], "signal": _int(w[i + 2]), "age": _int(w[i + 3]), "prio": _int(w[i + 4]),
             "auto": w[i + 5] == "1"} for i in range(7, len(w) - 5, 6)]   # a reply cut short loses only its last, partial network
    return {"state": w[0], "ssid": w[1], "signal": _int(w[2]), "step": w[3], "to": w[4], "via": w[5], "note": w[6],
            "nets": nets}


def parse_scan(text):
    w = ctl_words(text)
    return [{"ssid": w[i], "signal": _int(w[i + 1]), "secure": w[i + 2] == "1"} for i in range(0, len(w) - 2, 3)]


MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")


def _bool(b, key):
    if not isinstance(b.get(key), bool):
        raise ValueError("%s must be true or false" % key)
    return b[key]


def order_line(ssids):
    """`wifi order <ssid>...` (or `-` for none); one ctl line holds 511 bytes."""
    if not isinstance(ssids, list) or len(ssids) > 16 or not all(isinstance(x, str) for x in ssids) or len(set(ssids)) != len(ssids):
        raise ValueError("ssids: up to 16 different saved network names")
    line = "wifi order " + (" ".join(_word(_ssid(x)) for x in ssids) or "-")
    if len(line.encode()) > 511:
        raise ValueError("too many long network names to save at once")
    return line


def pref_line(lst):
    """`bt pref <mac:1|0>...` (or `-`) from [{mac, auto}]."""
    if isinstance(lst, list) and len(lst) > 8:   # jumpboxd's bt_pref holds 8
        raise ValueError("at most 8 preferred phones")
    if not isinstance(lst, list) or not all(isinstance(e, dict) and isinstance(e.get("mac"), str)
                                            and MAC.fullmatch(e["mac"].lower()) and isinstance(e.get("auto"), bool) for e in lst):
        raise ValueError("list: [{mac, auto}]")
    macs = [e["mac"].lower() for e in lst]
    if len(set(macs)) != len(macs):
        raise ValueError("list: each phone once")
    return "bt pref " + (" ".join("%s:%d" % (m, e["auto"]) for m, e in zip(macs, lst)) or "-")


TAB_IDS = ("conn", "status", "ports", "wifi", "ts", "join", "vlans", "cyd", "settings", "mesh")


def tabs_line(v):
    """The screen's shown tabs, in order, for `set tabs`; "-" (unset: every available tab) for an empty list."""
    if not isinstance(v, list) or not all(isinstance(t, str) and t in TAB_IDS for t in v) or len(set(v)) != len(v):
        raise ValueError("tabs: a list of " + ", ".join(TAB_IDS) + ", each once")
    return ",".join(v) or "-"


class JumpBox(Module):
    id, title = "jumpbox", "JumpBox"
    quiet = ("wifi", "wifi-state", "wifi-scan", "tabs", "autojoin", "bt-pref")
    settings = {
        "ssid": Setting("str", "", label="Wi-Fi name (SSID)"),
        "psk": Setting("str", "", label="Wi-Fi password"),
        "subnet": Setting("str", "10.77.0.0/24", label="Hotspot subnet"),
        "web_name": Setting("str", "", label="Web address: <name>.local (empty: the device's own name)", zero_ok=True),
        "internet_passthrough": Setting("bool", True, label="Share internet"),
        # no "uplink" (where hotspot clients' internet comes from): the setup module's uplink order replaces it
        "idle_off_min": Setting("int", 0, min=5, max=240, zero_ok=True, label="Idle off, minutes (0 = never)"),
        "start_on_boot": Setting("bool", False, label="Start on boot"),
        "tailscale": Setting("bool", False, label="VLANs over Tailscale (subnet routes)"),
        "via_wait": Setting("int", 45, min=5, max=300, label="Via wait (s)"),
    }

    def __init__(self):
        super().__init__()
        self.cache = None

    def start(self, hub):
        super().start(hub)
        hub.every(lambda: 5, self.refresh)  # keeps the cache fresh and the open page live

    def refresh(self):
        try:
            ok, rest = self.hub.ctl.cmd("status")
            if not ok:
                new = {"service": "error", "text": rest}
            else:
                new = dict(parse_status(rest), service="up")
                new["clients_list"] = new.get("clients_list", [])
                up = {p["name"]: p["up"] for p in new["profiles"]}
                ok, rest = self.hub.ctl.cmd("profiles")
                if ok:
                    new["profiles"] = [self._profile(e, up) for e in rest.split(",") if e != "-"]
        except CtlDown:
            new = {"service": "down", "text": DOWN}
        if hasattr(self.hub.app, "net_state"):
            new["net"] = self.hub.app.net_state()   # the header and Home read it from this event too
        if new != self.cache:
            self.cache = new
            self.hub.publish("jumpbox", new)
        return new

    @staticmethod
    def _profile(e, up):
        try:
            name, vlan, addr, state = e.split(":", 3)
        except ValueError:
            raise BadReply(e)
        return {"name": name, "vlan": int(vlan) if vlan.isdigit() else vlan, "addr": addr,
                "on": state == "on", "up": up.get(name, False)}

    def status(self):
        return self.cache or self.refresh()

    def _then_refresh(self, fn):
        def act(body):
            res = fn(body)
            self.refresh()
            return res or {"ok": True}
        return act

    def actions(self):
        def hotspot(b):
            self.ctl("ap on")
            self.ctl("routing off")

        def toggle(b):
            if not isinstance(b.get("on"), bool):
                raise ValueError("on must be true or false")
            self.ctl("profile %s %s" % ("on" if b["on"] else "off", _name(b)))

        def wifi(b):
            ssid, psk = self.ctl("get ssid"), self.ctl("get psk")
            return {"ssid": ssid, "psk": psk, "join": join_string(ssid, psk)}

        def wifi_state(b):
            st = parse_wifi(self.ctl("wifi"))
            ok, t = self.hub.ctl.cmd("ts")   # an older jumpboxd has no ts: the card just leaves Tailscale out
            try:
                w = ctl_words(t) if ok else []
            except BadReply:
                w = []
            st["ts"] = {"state": w[0], "addr": w[1] if len(w) > 1 else ""} if w else None
            return st

        def wifi_scan(b):
            return {"nets": parse_scan(self.ctl("wifi scan"))}

        def wifi_add(b):
            ssid, psk = _ssid(b.get("ssid")), _psk(b.get("psk"))
            ok, text = self.hub.ctl.cmd("wifi add %s%s" % (_word(ssid), " " + _word(psk) if psk else ""))
            if not ok:
                raise ActionError(409, text.replace(psk, "…") if psk else text)   # the password is never echoed
            self.hub.log("wifi", "added %s" % ssid)
            return {"ok": True}

        def wifi_one(verb):
            def act(b):
                self.ctl("wifi %s %s" % (verb, _word(_ssid(b.get("ssid")))))
                self.hub.log("wifi", "%s %s" % (verb, b["ssid"]))
                return {"ok": True}
            return act

        def wifi_via(b):
            ssid, via = _ssid(b.get("ssid")), b.get("via")
            if via not in (None, ""):
                if _ssid(via, "via") == "-" or via == ssid or via not in [n["ssid"] for n in parse_wifi(self.ctl("wifi"))["nets"]]:
                    raise ValueError("via must be another saved network, or none")
            self.ctl("wifi via %s %s" % (_word(ssid), _word(via) if via else "-"))
            self.hub.log("wifi", "%s now goes via %s" % (ssid, via or "nothing"))
            return {"ok": True}

        def tabs(b):   # no "tabs": just read them (quiet: the page reads them on open; a save is logged here)
            if "tabs" in b:
                line = tabs_line(b["tabs"])
                self.ctl("set tabs " + line)
                self.hub.log("action", "JumpBox: screen tabs " + line)
            v = self.ctl("get tabs")
            return {"tabs": [] if v == "-" else v.split(",")}   # []: unset, every available tab

        def radio(b):
            r = b.get("radio")
            if r not in ("wifi", "bt"):
                raise ValueError("radio must be wifi or bt")
            on = _bool(b, "on")
            note = self.ctl("radio %s %s" % (r, "on" if on else "off"))
            self.hub.log("action", "JumpBox: %s radio %s" % ("Wi-Fi" if r == "wifi" else "Bluetooth", "on" if on else "off"))
            return {"ok": True, "note": note}

        def wifi_order(b):
            line = order_line(b.get("ssids"))
            self.ctl(line)
            self.hub.log("wifi", "preferred order saved (%d)" % len(b["ssids"]))
            return {"ok": True}

        def wifi_auto(b):
            ssid, on = _ssid(b.get("ssid")), _bool(b, "on")
            self.ctl("wifi auto %s %d" % (_word(ssid), on))
            self.hub.log("wifi", "%s auto-join %s" % (ssid, "on" if on else "off"))
            return {"ok": True}

        def autojoin(b):   # {wifi?, bt?}: set those, then read the state back
            sets = [(k, _bool(b, k)) for k in ("wifi", "bt") if k in b]
            for k, v in sets:
                self.ctl("set %s_autojoin %d" % (k, v))
                self.hub.log("action", "JumpBox: %s auto-join %s" % ("Wi-Fi" if k == "wifi" else "Bluetooth", "on" if v else "off"))
            w = ctl_words(self.ctl("autojoin"))
            if len(w) != 5:
                raise BadReply(" ".join(w)[:60])
            return {"wifi": {"state": w[0], "name": w[1], "on": self.ctl("get wifi_autojoin") == "1",
                             "order_set": self.ctl("get wifi_order") not in ("", "-"), "hotspot": w[4]},
                    "bt": {"state": w[2], "name": w[3], "on": self.ctl("get bt_autojoin") == "1"}}

        def bt_pref(b):   # {list}: save the preferred phones; no list: just read them
            if "list" in b:
                self.ctl(pref_line(b["list"]))
                self.hub.log("action", "JumpBox: preferred phones saved (%d)" % len(b["list"]))
            v = self.ctl("get bt_pref")
            out = []
            for e in ([] if v in ("", "-") else v.split(",")):
                mac, _, a = e.rpartition(":")
                out.append({"mac": mac, "auto": a == "1"})
            return {"list": out}

        acts = {"on": lambda b: self.ctl("on"), "off": lambda b: self.ctl("off"), "hotspot-only": hotspot,
                "profile-add": lambda b: self.ctl("profile add " + profile_line(b)),
                "profile-del": lambda b: self.ctl("profile del " + _name(b)), "profile-toggle": toggle}
        out = {k: self._then_refresh(f) for k, f in acts.items()}
        out["wifi"] = wifi
        out.update({"wifi-state": wifi_state, "wifi-scan": wifi_scan, "wifi-add": wifi_add, "wifi-connect": wifi_one("connect"),
                    "wifi-forget": wifi_one("forget"), "wifi-via": wifi_via, "tabs": tabs,
                    "radio": radio, "wifi-order": wifi_order, "wifi-auto": wifi_auto, "autojoin": autojoin, "bt-pref": bt_pref})
        return out

    def get_settings(self):
        out = {}
        for k in self.settings:
            ok, v = self.hub.ctl.cmd("get " + k)
            if ok:
                out[k] = "" if k == "web_name" and v == "-" else v   # "-": unset
        return out

    def put_setting(self, key, value):
        self.ctl("set %s %s" % (key, "-" if key == "web_name" and value == "" else self.settings[key].wire(value)))
        self.refresh()


MODULE = JumpBox

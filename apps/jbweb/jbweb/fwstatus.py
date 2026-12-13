"""The one place that reads jumpboxd's firewall guard (jumpbox >= 0.3.6, table inet cp0_guard). Everything else in
jbweb uses the normalised dict parse() returns, so a change in jumpboxd's reply is a change here only.

"fw status" (jumpbox's ctl.h): one line of space-separated key=value; lists comma separated ("-" empty), fields inside
an entry '/' separated. Unknown keys are ignored.
  guard=0|1  armed=<secs left to "fw confirm" a new guard, 0 nothing armed>  reverted=0|1 (an unconfirmed guard was
  undone and is held off until "sudo jumpbox-fw arm")
  ftp=<secs left, 0 closed>  ftp_tailscale=0|1  usbip=0|1
  zones=<zone>/<if>[+<if>]...    wifi/wlan0,eth/eth0+eth0.*,hotspot/ap0,tailscale/tailscale0,bluetooth/pan0,phone/bnep*,other/*
                                 ("-": none now: wifi/- and phone/bnep*+wlan0 while cp0 is on the phone's hotspot)
  rules=<zone>/<svc>/<proto>/<ports>/<state>/<secs>   state open|closed|limited|timed, secs left when timed else 0;
                                                      ports "41641+51136": several (tailscaled's)
  drops=<zone>/<packets>    new connections dropped per zone since the guard was loaded
  bans=<n>  banned=<addr>/<secs left, -1 unknown>  over 6 new SSH connections a minute: every port, 15 min (first 8)
  fails=<addr>/<count>/<port 22|2222>/<age secs>   sshd auth failures per source in the last hour, newest first
  events=<age>/<drop|ban>/<zone>/<proto>/<src>/<dport>   the last logged drops, newest first
  keep=<zone>/<svc>/<proto>/<ports> (always reachable)
  custom=<id>/<allow|deny>/<zone>/<proto>/<ports>/<addr|->  safe=<secs left>
  blocked=<zone>/<proto>/<src>/<dport>/<count>/<first age>/<last age>   logged drops grouped, most recent first
  <id>=0|1 for each "<id>: allow all" switch jumpboxd has registered, each maybe followed by its peers key
  (SWITCH_INFO), e.g. cambium=0|1 cpeers=<addr>/<secs left> (Cambium radios heard: SNMP replies and traps). The line
  does not mark which keys are switches, so only the ids in SWITCH_LABELS (jbweb's, plus an add-on's) are read as ones
"ERR <reason>" (an older jumpboxd, or the guard refused) reads as guard not loaded, with that reason.
"""
from .ctl import CtlDown

ORDER = ("eth", "hotspot", "bluetooth", "tailscale", "wifi", "phone", "other")   # the page's card order
ZONES = {"eth": ("Ethernet + VLANs", "OT network"), "hotspot": ("Hotspot", "phones and laptops on the JumpBox Wi-Fi"),
         "tailscale": ("Tailscale", "your devices only"),
         "bluetooth": ("Bluetooth network", "paired, trusted phones and laptops (PAN)"), "wifi": ("Wi-Fi", "the network cp0 joined"),
         "phone": ("Phone", "cp0 on your phone's hotspot or Bluetooth tethering"),
         "other": ("Other interfaces", "USB networking and anything else")}
# a rule's service -> (chip, the chip it folds into); None: network basics, in the technical details only
SERVICES = {"ssh": "SSH", "sftp": "Backup SFTP", "jbweb": "Web", "jbweb-tls": "Web", "ftp": "FTP", "ftp-data": "FTP",
            "usbip": "USB/IP", "cambium-snmp": "Cambium SNMP", "dhcp": None, "dns": None, "mdns": None}
# well-known ports, for "what's being blocked" (proto None: either)
PORTS = {22: "SSH", 2222: "Backup SFTP",
         41641: "Tailscale", 5353: "mDNS", 5355: "LLMNR", 1900: "SSDP", 137: "NetBIOS", 138: "NetBIOS", 139: "NetBIOS",
         445: "SMB", 67: "DHCP", 68: "DHCP", 546: "DHCPv6", 547: "DHCPv6", 53: "DNS", 123: "NTP", 161: "SNMP",
         162: "SNMP trap", 514: "syslog", 21: "FTP", 23: "Telnet", 80: "HTTP", 443: "HTTPS", 8780: "jbweb", 8443: "jbweb",
         3240: "USB/IP", 3389: "RDP", 3702: "WS-Discovery", 10001: "Ubiquiti discovery", 5678: "MikroTik discovery",
         1194: "OpenVPN", 51820: "WireGuard", 502: "Modbus", 44818: "EtherNet/IP", 47808: "BACnet", 20000: "DNP3"}


# the guard's switches ("<id>: allow all") jbweb shows: label, and what the Firewall page says of each (optional;
# plain words without). Add-ons add theirs (jbweb/private). A key not listed here is never a switch
SWITCH_LABELS = {"cambium": "Cambium"}
SWITCH_INFO = {"cambium": {"peers": "cpeers",   # its status key of peers heard
                           "allowed": "SNMP replies (UDP 161) and traps (UDP 162) and every Cambium radio heard",
                           "limited": "radio traps and discovery replies may be blocked",
                           "risk": "SNMP traps and replies to discovery from PMP 450 radios may then be blocked."}}


def port_name(port):
    """A friendly name for a port, or None."""
    return PORTS.get(port)
STATES = ("open", "closed", "limited", "timed")
RANK = {"timed": 3, "open": 2, "limited": 1, "off": 0, "closed": 0}   # folded rules show the most open one


class BadFw(ValueError):
    """A reply this adapter cannot read."""


def _int(w):
    try:
        return int(w)
    except ValueError:
        raise BadFw("not a number: %r" % w[:20])


def _list(v, n):
    """'a/b,c/d' -> [[a, b], [c, d]], each entry exactly n fields."""
    out = []
    for e in ([] if v in ("", "-") else v.split(",")):
        f = e.split("/")
        if len(f) != n:
            raise BadFw("bad entry %r" % e[:60])
        out.append(f)
    return out


def zone_name(z):
    return ZONES.get(z, (z,))[0]


def parse(ok, text):
    """(ok, text) from Ctl.cmd("fw status") -> the normalised dict (see firewall.py); BadFw if unreadable."""
    if not ok:
        return {"guard": False, "reason": text or "the firewall guard is not loaded", "ftp_left": 0, "ftp_tailscale": False,
                "usbip": False, "armed_s": 0, "reverted": 0, "zones": [], "rules": [], "blocked_total": None, "bans_total": 0, "bans": [], "fails": [],
                "events": [], "switches": [], "keep": [], "custom": [], "safe_s": 0, "blocked": []}
    kv = dict(t.partition("=")[::2] for t in text.split() if "=" in t)
    if kv.get("guard") not in ("0", "1"):
        raise BadFw("no guard=")
    out = {"guard": kv["guard"] == "1", "reason": None, "ftp_left": _int(kv.get("ftp", "0")),
           "ftp_tailscale": kv.get("ftp_tailscale") == "1", "usbip": kv.get("usbip") == "1",
           "armed_s": max(0, _int(kv.get("armed", "0"))), "reverted": _int(kv.get("reverted", "0"))}
    if not out["guard"]:
        out["reason"] = ("a firewall change wasn't confirmed in time, so it was undone; the guard stays off until "
                         "sudo jumpbox-fw arm" if out["reverted"] else "the firewall guard is not loaded")
    zones = {}
    for z, ifs in _list(kv.get("zones", "-"), 2):
        zones[z] = {"id": z, "name": zone_name(z), "blurb": ZONES.get(z, ("", ""))[1],
                    "patterns": [] if ifs in ("*", "-") else ifs.split("+"), "ifaces": [], "addr": None, "blocked": 0, "services": []}
    for z, n in _list(kv.get("drops", "-"), 2):
        if z in zones:
            zones[z]["blocked"] = _int(n)
    out["rules"], chips = [], {}
    for z, svc, proto, ports, st, secs in _list(kv.get("rules", "-"), 6):
        if st not in STATES or z not in zones:
            raise BadFw("bad rule %s/%s/%s" % (z, svc, st))
        if svc == "usbip" and st == "open":
            st = "timed"   # open only while something is shared: "for a while", with no clock
        elif svc in ("ftp", "ftp-data") and z == "tailscale" and st == "closed" and not out["ftp_tailscale"]:
            st = "off"     # FTP over Tailscale not allowed: off here even while FTP is open elsewhere
        left = _int(secs) if st == "timed" and svc not in ("usbip",) else None
        out["rules"].append({"zone": z, "service": svc, "proto": proto, "ports": ports, "state": st, "left_s": left})
        name = SERVICES.get(svc, svc)
        if name is None:
            continue
        c = chips.get((z, name))
        if c is None:
            c = chips[(z, name)] = {"id": svc, "name": name, "state": st, "left_s": left}
            zones[z]["services"].append(c)
        elif RANK[st] > RANK[c["state"]]:
            c.update(state=st, left_s=left)
    out["zones"] = sorted(zones.values(), key=lambda z: ORDER.index(z["id"]) if z["id"] in ORDER else len(ORDER))
    out["blocked_total"] = sum(z["blocked"] for z in zones.values()) if zones else None
    out["bans_total"] = _int(kv.get("bans", "0"))
    out["fails"] = [{"addr": a, "count": _int(c), "service": "Backup SFTP" if p == "2222" else "SSH", "age_s": _int(age)}
                    for a, c, p, age in _list(kv.get("fails", "-"), 4)]
    out["events"] = [{"age_s": _int(age), "kind": k, "zone": z, "proto": None if pr == "-" else pr, "src": src,
                      "dport": _int(dp)} for age, k, z, pr, src, dp in _list(kv.get("events", "-"), 6)]
    out["switches"] = []
    for k, v in kv.items():   # in jumpboxd's order
        if k not in SWITCH_LABELS or v not in ("0", "1"):
            continue
        info = SWITCH_INFO.get(k, {})
        out["switches"].append(dict(info, id=k, on=v == "1", label=SWITCH_LABELS[k],
                                    peers=[{"addr": a, "left_s": _int(s)} for a, s in _list(kv.get(info.get("peers"), "-"), 2)]))
    out["keep"] = [{"zone": z, "zone_name": zone_name(z), "service": SERVICES.get(svc) or svc, "proto": p, "ports": ports}
                   for z, svc, p, ports in _list(kv.get("keep", "-"), 4)]
    out["custom"] = []
    for i, act, z, p, ports, src in _list(kv.get("custom", "-"), 6):
        if act not in ("allow", "deny"):
            raise BadFw("bad custom rule %s" % act[:10])
        out["custom"].append({"id": _int(i), "action": act, "zone": z, "zone_name": zone_name(z), "proto": p, "ports": ports,
                              "src": None if src == "-" else src,
                              "service": port_name(_int(ports)) if ports.isdigit() else None})
    out["safe_s"] = max(0, _int(kv.get("safe", "0")))
    out["blocked"] = [{"zone": z, "zone_name": zone_name(z), "proto": None if p == "-" else p, "src": src, "dport": _int(dp),
                       "count": _int(n), "first_s": _int(first), "last_s": _int(last), "service": port_name(_int(dp))}
                      for z, p, src, dp, n, first, last in _list(kv.get("blocked", "-"), 7)]
    fails = {f["addr"]: f for f in out["fails"]}
    out["bans"] = []
    for a, secs in _list(kv.get("banned", "-"), 2):
        ev = next((e for e in out["events"] if e["kind"] == "ban" and e["src"] == a), None)
        f = fails.get(a)
        out["bans"].append({"addr": a, "left_s": _int(secs) if _int(secs) >= 0 else None, "zone": ev["zone"] if ev else None,
                            "zone_name": zone_name(ev["zone"]) if ev else None,
                            "why": "over 6 SSH tries a minute" + (", %d failed logins" % f["count"] if f else "")})
    return out


def read(ctl):
    """jumpboxd's guard now: parse()'s dict; CtlDown if jumpboxd is not running."""
    ok, text = ctl.cmd("fw status")
    return parse(ok, text)


def cmd(ctl, line, what):
    """One fw verb, best effort: None when jumpboxd did it, else a sentence for the page (what: 'open FTP')."""
    try:
        ok, text = ctl.cmd(line)
    except CtlDown:
        return "the firewall didn't %s: jumpboxd not running" % what
    return None if ok else "the firewall didn't %s: %s" % (what, text or "refused")

"""Net tools: the field checks, the argv of each tool and the parsers of their output (no processes run here).

Every field is checked before it goes near an argv (argv lists only, never a shell); nothing may start with "-".
Subnets are a network plus a full dotted mask (255.255.255.0), turned into a prefix only for the tool, and at most
65,536 addresses (255.255.0.0).
"""
import datetime
import ipaddress
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

MAX_ADDRS = 65536
HOST = re.compile(r"(?=.{1,253}\.?$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?")
PORTS = re.compile(r"\d{1,5}(?:-\d{1,5})?(?:,\d{1,5}(?:-\d{1,5})?){0,99}")
DNS_TYPES = ("A", "AAAA", "MX", "TXT", "NS", "CNAME", "SOA", "PTR")
PROFILES = {"quick": ["--top-ports", "100"], "common": ["--top-ports", "1000"], "all": ["-p", "1-65535"]}
NMAP = ["nmap", "-T4", "--max-retries", "2", "--stats-every", "5s"]
SEC_HEADERS = ("strict-transport-security", "content-security-policy", "x-frame-options", "x-content-type-options",
               "referrer-policy", "permissions-policy")

# tool -> (binary, Debian package) for "not installed (sudo apt install X)"
BINARIES = {"find": ("nmap", "nmap"), "ports": ("nmap", "nmap"), "tls": ("nmap", "nmap"), "web": ("curl", "curl"),
            "dns": ("dig", "dnsutils"), "whois": ("whois", "whois"), "mtr": ("mtr", "mtr-tiny"),
            "sweep": ("fping", "fping"), "netbios": ("nbtscan", "nbtscan")}
TIMEOUTS = {"find": 120, "ports": 300, "tls": 120, "web": 90, "dns": 20, "whois": 30, "mtr": 90, "sweep": 120,
            "netbios": 120}


def _str(b, key, maxlen=253):
    v = b.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ValueError("%s: required" % key)
    v = v.strip()
    if len(v) > maxlen or v.startswith("-") or any(ord(c) < 33 or ord(c) == 127 for c in v):
        raise ValueError("%s: not valid" % key)
    return v


def ipv4(s, what="address"):
    try:
        return str(ipaddress.IPv4Address(s))
    except (ipaddress.AddressValueError, ValueError):
        raise ValueError("%s: expected an IPv4 address like 192.0.2.10" % what)


def host(b, key="host"):
    v = _str(b, key)
    if re.fullmatch(r"[\d.]+", v):
        return ipv4(v, key)
    if not HOST.fullmatch(v):
        raise ValueError("%s: expected an IPv4 address or a host name" % key)
    return v


def mask_prefix(mask):
    """A full dotted mask (255.255.255.0) -> its prefix length (24); ValueError for anything else (/24, 0.0.0.255)."""
    try:
        m = int(ipaddress.IPv4Address(mask))
    except (ipaddress.AddressValueError, ValueError):
        raise ValueError("mask: expected a full dotted mask like 255.255.255.0")
    p = bin(m).count("1")
    if m != (0xFFFFFFFF << (32 - p)) & 0xFFFFFFFF:
        raise ValueError("mask: %s is not a valid mask" % mask)
    return p


def subnet(b, key="subnet"):
    """"192.0.2.0/255.255.255.0" -> "192.0.2.0/24" (the tool's form). Dotted masks only, at most 65,536 addresses."""
    v = _str(b, key, 40)
    net, sep, mask = v.partition("/")
    if not sep or "." not in mask:
        raise ValueError("%s: expected network/mask with a full dotted mask, like 192.0.2.0/255.255.255.0" % key)
    p = mask_prefix(mask)
    n = ipaddress.IPv4Network("%s/%d" % (ipv4(net, key), p), strict=False)
    if n.num_addresses > MAX_ADDRS:
        raise ValueError("%s: at most 65,536 addresses (mask 255.255.0.0 or longer)" % key)
    return str(n)


def dotted(prefix_net):
    """"192.0.2.0/24" -> "192.0.2.0/255.255.255.0" (what the page shows)."""
    n = ipaddress.IPv4Network(prefix_net, strict=False)
    return "%s/%s" % (n.network_address, n.netmask)


def ports(b, key="ports"):
    v = _str(b, key, 600)
    if not PORTS.fullmatch(v):
        raise ValueError("%s: expected a list like 22,80,443,8000-8100" % key)
    for part in v.split(","):
        lo, _, hi = part.partition("-")
        lo, hi = int(lo), int(hi or lo)
        if not 1 <= lo <= hi <= 65535:
            raise ValueError("%s: ports are 1-65535" % key)
    return v


def port(b, key="port", default=443):
    v = b.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 65535:
        raise ValueError("%s: expected a port from 1 to 65535" % key)
    return v


def url(b, key="url"):
    v = _str(b, key, 300)
    u = urlsplit(v)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise ValueError("%s: expected http:// or https:// and a host" % key)
    h = u.hostname
    if not (HOST.fullmatch(h) or re.fullmatch(r"[\d.]+", h) and ipv4(h)):
        raise ValueError("%s: bad host" % key)
    try:
        p = u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        raise ValueError("%s: bad port" % key)
    return v, h, p


def plan(tool, b, xml_path):
    """(args shown in history, [argv steps]) for a run; ValueError for any bad field."""
    if tool == "find":
        s = subnet(b)
        return {"subnet": dotted(s)}, [NMAP + ["-sn", "-oX", xml_path, s]]
    if tool == "ports":
        tgt = subnet(b, "target") if "/" in str(b.get("target", "")) else host(b, "target")
        prof = b.get("profile")
        if prof == "custom":
            sel = ["-p", ports(b)]
        elif prof in PROFILES:
            sel = PROFILES[prof]
        else:
            raise ValueError("profile: quick, common, all or custom")
        sv = b.get("versions", False)
        if not isinstance(sv, bool):
            raise ValueError("versions: expected true or false")
        args = {"target": dotted(tgt) if "/" in tgt else tgt, "profile": prof, "versions": sv}
        if prof == "custom":
            args["ports"] = sel[1]
        return args, [NMAP + ["-sT"] + sel + (["-sV"] if sv else []) + ["-oX", xml_path, tgt]]
    if tool == "tls":
        hst, p = host(b), port(b)
        return {"host": hst, "port": p}, [NMAP + ["-sT", "-Pn", "-p", str(p), "--script", "ssl-cert,ssl-enum-ciphers",
                                                  "-oX", xml_path, hst]]
    if tool == "web":
        u, hst, p = url(b)
        return {"url": u}, [["curl", "-sSI", "-k", "--max-time", "20", u],
                            NMAP + ["-sT", "-Pn", "-p", str(p), "--script", "http-title,http-headers,http-methods",
                                    "-oX", xml_path, hst]]
    if tool == "dns":
        t = b.get("type", "A")
        if t not in DNS_TYPES:
            raise ValueError("type: one of " + ", ".join(DNS_TYPES))
        argv = ["dig", "+noall", "+comments", "+answer", "+time=3", "+tries=2"]
        args = {"name": None, "type": t}
        if b.get("server"):
            args["server"] = ipv4(_str(b, "server", 15), "server")
            argv.append("@" + args["server"])
        if t == "PTR":
            args["name"] = ipv4(_str(b, "name", 15), "name")
            argv += ["-x", args["name"]]
        else:
            args["name"] = host(b, "name")
            argv += [args["name"], t]
        return args, [argv]
    if tool == "whois":
        q = host(b, "query")
        return {"query": q}, [["whois", "--", q]]
    if tool == "mtr":
        hst = host(b)
        return {"host": hst}, [["mtr", "--report", "--json", "-c", "10", "--", hst]]
    if tool == "sweep":
        s = subnet(b)
        return {"subnet": dotted(s)}, [["fping", "-a", "-q", "-r", "1", "-g", s]]
    if tool == "netbios":
        s = subnet(b)
        return {"subnet": dotted(s)}, [["nbtscan", s]]
    raise ValueError("unknown tool")


def timeout(tool, args):
    return 900 if tool == "ports" and args.get("profile") == "all" else TIMEOUTS[tool]


# ---------------------------------------------------------------- parsers ----
def _script(el):
    """An nmap <script>/<table> element as plain data: keyed children -> dict, unkeyed -> list."""
    kids = [k for k in el if k.tag in ("elem", "table")]
    if kids and all(k.get("key") is not None for k in kids):
        return {k.get("key"): (k.text or "") if k.tag == "elem" else _script(k) for k in kids}
    return [(k.text or "") if k.tag == "elem" else _script(k) for k in kids]


def nmap_xml(text):
    """nmap -oX -> {hosts: [{addr, mac, vendor, names, state, latency_ms, ports: [...]}], up, total, elapsed}."""
    root = ET.fromstring(text)
    hosts = []
    for h in root.iter("host"):
        d = {"addr": None, "mac": None, "vendor": None, "names": [], "state": None, "latency_ms": None, "ports": [],
             "scripts": {}}
        st = h.find("status")
        d["state"] = st.get("state") if st is not None else None
        for a in h.findall("address"):
            if a.get("addrtype") == "ipv4":
                d["addr"] = a.get("addr")
            elif a.get("addrtype") == "mac":
                d["mac"], d["vendor"] = a.get("addr"), a.get("vendor")
        d["names"] = [n.get("name") for n in h.iter("hostname") if n.get("name")]
        t = h.find("times")
        if t is not None and t.get("srtt") not in (None, "-1"):
            d["latency_ms"] = round(int(t.get("srtt")) / 1000, 1)
        for p in h.iter("port"):
            s, sv = p.find("state"), p.find("service")
            ver = " ".join(x for x in ((sv.get("product"), sv.get("version"), sv.get("extrainfo")) if sv is not None else ()) if x)
            d["ports"].append({"port": int(p.get("portid")), "proto": p.get("protocol"),
                               "state": s.get("state") if s is not None else None,
                               "service": sv.get("name") if sv is not None else None, "version": ver or None,
                               "scripts": {sc.get("id"): {"output": sc.get("output") or "", "data": _script(sc)}
                                           for sc in p.findall("script")}})
        hosts.append(d)
    hs = root.find("runstats/hosts")
    fin = root.find("runstats/finished")
    return {"hosts": hosts, "up": int(hs.get("up")) if hs is not None else None,
            "total": int(hs.get("total")) if hs is not None else None,
            "elapsed": float(fin.get("elapsed")) if fin is not None and fin.get("elapsed") else None}


def vendors(path, macs):
    """{mac: vendor} from nmap-mac-prefixes ("001122 Name" lines) for the given MACs only."""
    want = {m.replace(":", "").upper()[:6]: m for m in macs if m}
    out = {}
    if not want:
        return out
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                pre = line[:6].upper()
                if pre in want and line[6:7] == " ":
                    out[want[pre]] = line[7:].strip()
    except OSError:
        pass
    return out


def neigh(text):
    """ip -j neigh -> {ip: mac}."""
    try:
        rows = json.loads(text or "[]")
    except ValueError:
        return {}
    return {r["dst"]: r["lladdr"].lower() for r in rows if isinstance(r, dict) and r.get("dst") and r.get("lladdr")}


def addr_subnets(text):
    """ip -j addr -> [{iface, addr, subnet: "192.0.2.0/255.255.255.0"}] for up interfaces (not lo), IPv4,
    and only the ones a sweep may take (65,536 addresses or fewer)."""
    try:
        rows = json.loads(text or "[]")
    except ValueError:
        return []
    out = []
    for r in rows:
        if r.get("ifname") == "lo" or "UP" not in (r.get("flags") or []):
            continue
        for a in r.get("addr_info") or []:
            if a.get("family") == "inet" and 16 <= int(a.get("prefixlen", 0)) <= 30:
                out.append({"iface": r["ifname"], "addr": a["local"],
                            "subnet": dotted("%s/%s" % (a["local"], a["prefixlen"]))})
    return out


def find_result(xml_text, neigh_text, prefixes_path):
    r = nmap_xml(xml_text)
    macs = neigh(neigh_text)
    rows = []
    for h in r["hosts"]:
        if h["state"] != "up":
            continue
        mac = h["mac"] or macs.get(h["addr"])
        rows.append({"ip": h["addr"], "name": (h["names"] or [None])[0], "mac": mac, "vendor": h["vendor"],
                     "latency_ms": h["latency_ms"]})
    v = vendors(prefixes_path, [x["mac"] for x in rows if not x["vendor"]])
    for x in rows:
        x["vendor"] = x["vendor"] or v.get(x["mac"])
    rows.sort(key=lambda x: ipaddress.IPv4Address(x["ip"]))
    return {"hosts": rows, "up": r["up"], "total": r["total"], "elapsed": r["elapsed"]}


def ports_result(xml_text):
    r = nmap_xml(xml_text)
    hosts = [{"ip": h["addr"], "name": (h["names"] or [None])[0], "state": h["state"],
              "ports": [{k: p[k] for k in ("port", "proto", "state", "service", "version")} for p in h["ports"]]}
             for h in r["hosts"] if h["state"] == "up"]
    return {"hosts": hosts, "up": r["up"], "total": r["total"], "elapsed": r["elapsed"]}


def _days_left(not_after, now=None):
    try:
        t = datetime.datetime.strptime(not_after[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return (t - now).days


def _dn(d):
    return ", ".join("%s=%s" % kv for kv in d.items()) if isinstance(d, dict) else None


def tls_result(xml_text, now=None):
    r = nmap_xml(xml_text)
    p = next((p for h in r["hosts"] for p in h["ports"]), None)
    if p is None:
        return {"state": None, "cert": None, "protocols": []}
    out = {"state": p["state"], "cert": None, "protocols": [], "least": None}
    sc = p["scripts"].get("ssl-cert")
    if sc and isinstance(sc["data"], dict):
        d = sc["data"]
        val = d.get("validity") or {}
        sans = re.search(r"Subject Alternative Name: (.*)", sc["output"])
        out["cert"] = {"subject": _dn(d.get("subject")), "cn": (d.get("subject") or {}).get("commonName"),
                       "issuer": _dn(d.get("issuer")), "not_before": val.get("notBefore"), "not_after": val.get("notAfter"),
                       "days_left": _days_left(val.get("notAfter"), now), "sig": d.get("sig_algo"),
                       "sans": [s.strip() for s in sans.group(1).split(",")] if sans else [],
                       "key": "%s %s" % ((d.get("pubkey") or {}).get("type", ""), (d.get("pubkey") or {}).get("bits", "")) if d.get("pubkey") else None}
    ce = p["scripts"].get("ssl-enum-ciphers")
    if ce and isinstance(ce["data"], dict):
        out["least"] = ce["data"].get("least strength")
        for proto, t in ce["data"].items():
            if isinstance(t, dict):
                ciphers = [{"name": c.get("name"), "kex": c.get("kex_info"), "grade": c.get("strength")}
                           for c in t.get("ciphers") or [] if isinstance(c, dict)]
                worst = max((c["grade"] or "" for c in ciphers), default=None)
                out["protocols"].append({"name": proto, "ciphers": ciphers, "grade": worst or None})
    return out


def curl_headers(text):
    """curl -sSI -> {status, version, headers{lower: value}} for the last response block."""
    blocks = [b for b in re.split(r"\r?\n\r?\n", text or "") if b.strip().upper().startswith("HTTP/")]
    if not blocks:
        return None
    lines = blocks[-1].strip().splitlines()
    m = re.match(r"(HTTP/[\d.]+)\s+(\d{3})\s*(.*)", lines[0].strip())
    hdrs = {}
    for ln in lines[1:]:
        k, sep, v = ln.partition(":")
        if sep:
            hdrs[k.strip().lower()] = v.strip()
    return {"version": m.group(1) if m else None, "status": int(m.group(2)) if m else None,
            "reason": m.group(3).strip() if m else None, "headers": hdrs}


def web_result(curl_text, xml_text):
    c = curl_headers(curl_text)
    hdrs = (c or {}).get("headers") or {}
    out = {"status": (c or {}).get("status"), "reason": (c or {}).get("reason"), "server": hdrs.get("server"),
           "headers": hdrs, "present": [h for h in SEC_HEADERS if h in hdrs],
           "missing": [h for h in SEC_HEADERS if h not in hdrs], "title": None, "methods": [], "port_state": None}
    if xml_text:
        r = nmap_xml(xml_text)
        p = next((p for h in r["hosts"] for p in h["ports"]), None)
        if p:
            out["port_state"] = p["state"]
            t = p["scripts"].get("http-title")
            if t:
                out["title"] = (t["data"].get("title") if isinstance(t["data"], dict) else None) or t["output"].strip() or None
            m = p["scripts"].get("http-methods")
            if m and isinstance(m["data"], dict):
                out["methods"] = list(m["data"].get("Supported Methods") or [])
            if not out["server"] and p["scripts"].get("http-headers"):
                s = re.search(r"^\s*Server:\s*(.+)$", p["scripts"]["http-headers"]["output"], re.M | re.I)
                out["server"] = s.group(1).strip() if s else None
    return out


def dig_result(text):
    m = re.search(r"status: ([A-Z]+)", text or "")
    recs = []
    for ln in (text or "").splitlines():
        if not ln.strip() or ln.startswith(";"):
            continue
        f = ln.split(None, 4)
        if len(f) == 5 and f[1].isdigit():
            recs.append({"name": f[0], "ttl": int(f[1]), "class": f[2], "type": f[3], "data": f[4].strip()})
    return {"status": m.group(1) if m else None, "records": recs}


WHOIS_KEYS = {
    "registrar": ("Registrar", "registrar", "Sponsoring Registrar"),
    "created": ("Creation Date", "created", "Created On", "Registered on", "RegDate", "Registration Time"),
    "updated": ("Updated Date", "last-modified", "Last Modified", "Updated", "changed"),
    "expires": ("Registry Expiry Date", "Registrar Registration Expiration Date", "Expiration Date", "Expiry date",
                "expires", "paid-till"),
    "org": ("Registrant Organization", "OrgName", "org-name", "Organization", "organisation", "owner"),
    "netrange": ("NetRange", "inetnum", "CIDR", "route"),
    "netname": ("NetName", "netname"),
    "country": ("Registrant Country", "Country", "country"),
}


def whois_result(text):
    vals, ns = {}, []
    for ln in (text or "").splitlines():
        if ln.lstrip().startswith(("%", "#", ">>>")):
            continue
        k, sep, v = ln.strip().partition(":")
        k, v = k.strip(), v.strip()
        if not sep or not v:
            continue
        if k.lower() in ("name server", "nserver", "name servers"):
            n = v.split()[0].lower().rstrip(".")
            if n not in ns:
                ns.append(n)
            continue
        for field, names in WHOIS_KEYS.items():
            if k in names and field not in vals:
                vals[field] = v
    vals["name_servers"] = ns
    return vals


def mtr_result(text):
    try:
        rep = json.loads(text)["report"]
    except (ValueError, KeyError, TypeError):
        raise ValueError("mtr gave no report")
    hops = [{"hop": int(h.get("count", i + 1)), "host": h.get("host"), "loss": h.get("Loss%"), "sent": h.get("Snt"),
             "last": h.get("Last"), "avg": h.get("Avg"), "best": h.get("Best"), "worst": h.get("Wrst"), "stdev": h.get("StDev")}
            for i, h in enumerate(rep.get("hubs") or [])]
    return {"dst": (rep.get("mtr") or {}).get("dst"), "hops": hops}


def fping_result(text, net):
    alive = [ln.strip() for ln in (text or "").splitlines() if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ln.strip())]
    alive.sort(key=ipaddress.IPv4Address)
    n = ipaddress.IPv4Network(net, strict=False)
    total = n.num_addresses - 2 if n.prefixlen <= 30 else n.num_addresses
    return {"alive": alive, "count": len(alive), "total": total}


MAC = re.compile(r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}")


def nbtscan_result(text):
    rows = []
    for ln in (text or "").splitlines():
        f = ln.split()
        if not f or not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", f[0]):
            continue
        mac = f[-1].lower() if MAC.fullmatch(f[-1]) else None
        mid = f[1:-1] if mac else f[1:]
        server = "<server>" in mid
        mid = [x for x in mid if x != "<server>"]
        name = mid[0] if mid else None
        user = mid[1] if len(mid) > 1 else None
        rows.append({"ip": f[0], "name": None if name == "<unknown>" else name, "server": server,
                     "user": None if user in (None, "<unknown>") else user, "mac": mac})
    return {"hosts": rows}

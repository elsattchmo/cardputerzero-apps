"""Links module (Cambium): a PMP 450 on cp0's Ethernet (SNMP v2c), the alignment tool (fast
SNMP poll, peak hold, the phone's and the Cardputer's alignment views), and the one write: the radio's color code.

Secrets (radio passwords and SNMP communities) live in <etc>/links-creds.json, mode 0600,
owned by jbweb. They are never sent to the page (it sees "set" and when last used) and never logged: they arrive only
through the creds_save route, which is outside the action log, and needs a fresh jbweb password.

Radio data is SNMP (WHISP-BOX-MIBV2 / WHISP-SM-MIB, Cambium enterprise 161), the way CNUT reads PMP 450s.
A factory SM answers on 169.254.1.1 (mask 255.255.0.0): cp0 gets a temporary 169.254.1.250 on eth0 from jumpboxd
("linklocal on", the kernel drops it after 30 min) while the Links page looks for one.
"""
import asyncio
import ipaddress
import json
import os
import re
import secrets
import threading
import time

from .. import snmp as S
from ..align import Align, tone_hz
from ..ctl import CtlDown
from ..http import Response
from . import ActionError, BadReply, Module, Setting, addon

try:   # the jbweb-private add-on's half of Links (absent, hidden, or of another version: Links is without it)
    _addon = addon()
    if _addon is None:
        raise ImportError("no add-on")
    Addon = _addon.links_half()
except (ImportError, AttributeError):   # AttributeError: an add-on without a Links half: Links runs without it
    class Addon:
        settings, quiet, kinds = {}, (), ()

        def cn_init(self): pass
        def cn_loaded(self): pass
        def cn_start(self, hub): pass
        def cn_status(self): return {}
        def cn_public(self): return {}
        def cn_apply(self, kind, body): return None
        def cn_actions(self): return {}

SMS = "1.3.6.1.4.1.161.19.3.2.2."   # WHISP-SM-MIB whispSmStatus
SMC = "1.3.6.1.4.1.161.19.3.2.1."   # WHISP-SM-MIB whispSmConfig
BOXS = "1.3.6.1.4.1.161.19.3.3.1."  # WHISP-BOX-MIBV2 whispBoxStatus
BOXC = "1.3.6.1.4.1.161.19.3.3.2."  # whispBoxConfig
CAMBIUM = "1.3.6.1.4.1.161."
O = {"descr": "1.3.6.1.2.1.1.1.0", "objid": "1.3.6.1.2.1.1.2.0", "sysname": "1.3.6.1.2.1.1.5.0",
     "sw": BOXS + "1.0", "esn": BOXS + "3.0", "devtype": BOXS + "6.0", "cc": BOXC + "2.0",
     "session": SMS + "1.0", "jitter": SMS + "3.0", "dbm": SMS + "8.0", "ap": SMS + "9.0", "dbm_int": SMS + "21.0",
     "txpwr": SMS + "23.0", "cur_cc": SMS + "65.0", "freq": SMS + "67.0", "snr_v": SMS + "95.0", "snr_h": SMS + "106.0",
     "dbm_h": SMS + "117.0", "dbm_v": SMS + "118.0"}
CC_LIST = [SMC + "%d.0" % n for n in range(97, 114, 2)]   # colorCode2..10 (SM's extra color codes)
REBOOT_IF_REQUIRED = "1.3.6.1.4.1.161.19.3.3.3.4.0"
IP_MASKS = "1.3.6.1.2.1.4.20.1.3"          # IP-MIB ipAdEntNetMask.<addr>
DEFAULT_GW = "1.3.6.1.2.1.4.21.1.7.0.0.0.0"   # RFC1213 ipRouteNextHop for 0.0.0.0
BACKUP_TREES = (BOXC[:-1], SMC[:-1], "1.3.6.1.4.1.161.19.3.1.1")   # box config, SM config, AP config
FACTORY_IP = "169.254.1.1"
CC_MIN, CC_MAX = 0, 254
NAME = re.compile(r"[A-Za-z0-9 ._-]{1,32}")
SECRET_FIELDS = ("password", "community", "write_community", "v3_auth", "v3_priv")
PLAIN_FIELDS = ("username", "snmp", "v3_user", "v3_auth_proto", "v3_priv_proto")
IDLE_STOP = 20      # s with no page or Cardputer watching: the alignment poll stops itself
ARP, ROUTE, CARRIER = "/proc/net/arp", "/proc/net/route", "/sys/class/net/eth0/carrier"
BACKUP_DIRS = ("/srv/backups/files/cambium", "/var/lib/jbweb/cambium-backups")


def _ip(v):
    if not isinstance(v, str):
        raise ValueError("not an IP address")
    try:
        a = ipaddress.IPv4Address(v.strip())
    except ValueError:
        raise ValueError("not an IPv4 address: %r" % v[:40])
    if a.is_multicast or a.is_unspecified or str(a).endswith(".255"):
        raise ValueError("not a radio's address")
    return str(a)


def _word(v):
    """A state as one ctl word: 'REGISTERED' -> 'registered'."""
    s = S.text(v) if isinstance(v, bytes) else None if v is None else str(v)
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:20] or "-" if s else "-"


def _txt(v):
    return S.text(v) if isinstance(v, bytes) else (None if v is None else str(v))


def write_secret(path, obj):
    """Atomically replace path with obj as JSON, mode 0600, never following a link."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, ".links-creds.%s.tmp" % secrets.token_hex(6))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_many(agent, names):
    """{name: value} for O[name]s; an old agent that fails the whole GET for one unknown object is asked one by one."""
    try:
        r = agent.get([O[n] for n in names])
        return {n: r.get(O[n]) for n in names}
    except S.SnmpTimeout:
        raise
    except S.SnmpError:
        out = {}
        for n in names:
            try:
                out[n] = agent.get([O[n]]).get(O[n])
            except S.SnmpTimeout:
                raise
            except S.SnmpError:
                out[n] = None
        return out


def role_of(devtype, session):
    t = (devtype or "").lower()
    if "subscriber" in t or re.search(r"\bsm\b", t):
        return "SM"
    if "access point" in t or re.search(r"\bap\b", t) or "backhaul master" in t or "bhm" in t:
        return "AP"
    return "SM" if session is not None else "AP"


def freq_mhz(v):
    n = S.number(v)
    if not n:
        return None
    return round(n / 1000, 3) if n > 100000 else n   # kHz on 450 firmware


class Links(Addon, Module):
    id, title = "links", "Links"
    settings = {"align_hz": Setting("int", 5, 2, 10, label="Alignment polls per second"), **Addon.settings}
    quiet = ("creds_get", "detect", "radio_info", "align_get", "align_beep", "cc_preview", "test_radio", "linklocal") + Addon.quiet

    def __init__(self, snmp_factory=None, clock=time.time, paths=None, **addon):
        super().__init__()
        self.snmp_factory = snmp_factory or (lambda host, community, timeout=1.0, retries=1:
                                             S.Snmp(host, community, timeout=timeout, retries=retries))
        self.cn_init(**addon)
        self.now = clock
        p = dict(arp=ARP, route=ROUTE, carrier=CARRIER, backups=BACKUP_DIRS, creds=None)
        p.update(paths or {})
        self.paths = p
        self.lock = threading.Lock()
        self.creds = {"radios": {}}
        self.cn_loaded()
        self.radio = None   # the last radio found or read: {"ip", "cred", ...}
        self.al, self.al_thread, self.al_stop = Align(), None, threading.Event()
        self.al_target, self.al_seen, self.al_why, self.al_beep, self.al_tone_at = None, 0, None, False, 0
        self.ll_at = -1e9   # when "linklocal on" was last sent

    # ---- lifecycle ----
    def start(self, hub):
        super().start(hub)
        if not self.paths["creds"]:
            self.paths["creds"] = os.path.join(hub.app.cfg.etc, "links-creds.json")
        self.creds = self._load()
        self.cn_start(hub)
        auth = getattr(hub.app, "auth", None)
        if auth is not None:
            auth.align_handler = self.screen_line

    def stop(self):
        auth = getattr(self.hub.app, "auth", None) if self.hub else None
        if auth is not None and getattr(auth, "align_handler", None) == self.screen_line:
            auth.align_handler = None
        self._align_stop("module off")

    def status(self):
        return {**self.cn_status(), "radios": len(self.creds["radios"]), "align": self.al_thread is not None}

    # ---- credentials ----
    def _load(self):
        try:
            with open(self.paths["creds"]) as f:
                c = json.load(f)
            if isinstance(c, dict):
                c = {**c, "radios": c.get("radios") if isinstance(c.get("radios"), dict) else {}}   # other keys kept as stored
                self.creds = c
                self.cn_loaded()
                return c
        except (OSError, ValueError):
            pass
        self.creds = {"radios": {}}
        self.cn_loaded()
        return self.creds

    def _save(self):
        write_secret(self.paths["creds"], self.creds)

    def _used(self, kind, name=None, ok=None):
        with self.lock:
            c = self.creds["radios"].get(name) if kind == "radio" else self.creds.get(kind)
            if c is None:
                return
            c["last_used"] = int(self.now())
            if ok is not None:
                c["last_ok"] = bool(ok)
            try:
                self._save()
            except OSError:
                pass

    def public_creds(self):
        """What the page may see: never a secret, only whether it is set."""
        radios = []
        for name, r in sorted(self.creds["radios"].items()):
            radios.append({"name": name, "username": r.get("username", ""), "snmp": r.get("snmp", "v2c"),
                           "password_set": bool(r.get("password")), "community_set": bool(r.get("community")),
                           "write_set": bool(r.get("write_community")), "v3_user": r.get("v3_user", ""),
                           "v3_auth_set": bool(r.get("v3_auth")), "v3_priv_set": bool(r.get("v3_priv")),
                           "last_used": r.get("last_used"), "last_ok": r.get("last_ok")})
        return {**self.cn_public(), "radios": radios}

    @staticmethod
    def _str(v, what, n=128, empty=True):
        if v is None:
            return None
        if not isinstance(v, str) or len(v) > n or any(ord(c) < 32 or ord(c) == 127 for c in v) or (not empty and not v):
            raise ValueError("%s: up to %d printable characters" % (what, n))
        return v

    async def _creds_save(self, req):
        """Outside actions(): the body holds secrets, so it never reaches the action log. Fresh jbweb password needed."""
        if not self.hub.app.is_elevated(req):
            return Response.json({"err": "Enter the web password again first"}, 403)
        try:
            body = json.loads(req.body)
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, TypeError):
            return Response.json({"err": "Bad JSON body"}, 400)
        try:
            what = self._apply_creds(body)
        except ValueError as e:
            return Response.json({"err": str(e)}, 400)
        self.hub.log("action", "Links: %s (from %s)" % (what, req.peer[0] if getattr(req, "peer", None) else "?"))
        return Response.json(dict(self.public_creds(), ok=True))

    def _apply_creds(self, body):
        kind = body.get("kind")
        with self.lock:
            done = self.cn_apply(kind, body)
            if done:
                return done
            if kind == "radio":
                name = body.get("name")
                if not isinstance(name, str) or not NAME.fullmatch(name):
                    raise ValueError("name: 1-32 letters, digits, space . _ -")
                if body.get("delete") is True:
                    if self.creds["radios"].pop(name, None) is None:
                        raise ValueError("no such credential set")
                    self._save()
                    return "radio credentials %r removed" % name
                if name not in self.creds["radios"] and len(self.creds["radios"]) >= 16:
                    raise ValueError("at most 16 credential sets")
                r = dict(self.creds["radios"].get(name, {}))
                for k in PLAIN_FIELDS + SECRET_FIELDS:
                    v = self._str(body.get(k), k.replace("_", " "), 64)
                    if v is not None and (v or k in PLAIN_FIELDS):
                        r[k] = v
                if body.get("clear_write") is True:
                    r.pop("write_community", None)
                if r.get("snmp", "v2c") not in ("v2c", "v3"):
                    raise ValueError("snmp must be v2c or v3")
                for k in ("v3_auth_proto", "v3_priv_proto"):
                    if r.get(k, "") not in ("", "MD5", "SHA", "DES", "AES"):
                        raise ValueError("%s: MD5, SHA, DES or AES" % k)
                self.creds["radios"][name] = r
                self._save()
                return "radio credentials %r saved" % name
        raise ValueError("kind must be %s" % " or ".join(self.kinds + ("radio",)))

    def _cred(self, name):
        if not isinstance(name, str) or name not in self.creds["radios"]:
            raise ActionError(409, "Pick a saved radio credential set first (Saved credentials)")
        return self.creds["radios"][name]

    def _agent(self, ip, name, write=False, timeout=1.0, retries=1):
        c = self._cred(name)
        if c.get("snmp") == "v3":
            raise ActionError(409, "SNMPv3 polling is not built in yet: add a v2c community to this set")
        comm = c.get("write_community") if write else c.get("community")
        if not comm:
            raise ActionError(409, "This set has no SNMP %s community" % ("write (read-write)" if write else "read"))
        self._keep_ll(ip)
        return self.snmp_factory(ip, comm, timeout=timeout, retries=retries)

    def _keep_ll(self, ip):
        """A 169.254 radio: renew cp0's link-local address at most once a minute (NetworkManager may drop it when eth0
        (re)activates; shortcut: assumed, not seen on cp0 yet)."""
        if ip.startswith("169.254.") and self.now() - self.ll_at > 60 and self.hub:
            self.ll_at = self.now()
            self.linklocal()

    # ---- the radio on cp0's Ethernet ----
    def _read(self, path):
        try:
            with open(path) as f:
                return f.read()
        except OSError:
            return ""

    def candidates(self):
        """Addresses to try: complete ARP entries on eth0 (and its VLANs), eth0's default gateway, the factory SM."""
        out, macs = [], {}
        for line in self._read(self.paths["arp"]).splitlines()[1:]:
            f = line.split()
            if len(f) >= 6 and f[2] == "0x2" and (f[5] == "eth0" or f[5].startswith("eth0.")):
                out.append(f[0])
                macs[f[0]] = f[3].lower()
        for line in self._read(self.paths["route"]).splitlines()[1:]:
            f = line.split()
            if len(f) >= 3 and f[0] == "eth0" and f[1] == "00000000":
                gw = str(ipaddress.IPv4Address(bytes(reversed(bytes.fromhex(f[2])))))
                if gw != "0.0.0.0" and gw not in out:
                    out.append(gw)
        if FACTORY_IP not in out:
            out.append(FACTORY_IP)
        return out[:16], macs

    def linklocal(self):
        """jumpboxd's temporary 169.254.1.250/16 on eth0 (jumpbox >= 0.3.10); the reason as text when it can't."""
        try:
            ok, text = self.hub.ctl.cmd("linklocal on")
        except CtlDown:
            return "jumpboxd not running: 169.254.1.1 can't be reached"
        return None if ok else "no 169.254 address on eth0 (%s)" % (text or "jumpboxd refused")

    def detect(self, cred):
        carrier = self._read(self.paths["carrier"])[:1] == "1"
        note = self.linklocal()
        self.ll_at = self.now()
        ips, macs = self.candidates()
        found = []
        for ip in ips:
            try:
                r = get_many(self._agent(ip, cred, timeout=0.7, retries=0), ["objid", "sysname", "sw", "devtype", "esn"])
            except S.SnmpTimeout:
                continue
            except S.SnmpError:
                continue
            objid = r.get("objid") or ""
            if not str(objid).startswith(CAMBIUM) and r.get("sw") is None:
                continue
            found.append({"ip": ip, "name": _txt(r.get("sysname")), "model": _txt(r.get("devtype")),
                          "firmware": _txt(r.get("sw")), "mac": S.mac(r.get("esn")) or macs.get(ip)})
        self._used("radio", cred, ok=bool(found))
        if found:
            self.radio = dict(found[0], cred=cred)
        return {"link": carrier, "tried": ips, "radios": found, "note": note}

    def radio_info(self, ip, cred):
        a = self._agent(ip, cred)
        try:
            r = get_many(a, list(O))
        except S.SnmpTimeout as e:
            self._used("radio", cred, ok=False)
            raise ActionError(504, str(e))
        role = role_of(_txt(r.get("devtype")), r.get("session"))
        ccs = []
        if role == "SM":
            try:
                got = a.get(CC_LIST)
                ccs = [int(v) for v in (got.get(o) for o in CC_LIST) if isinstance(v, int) and v > 0]
            except S.SnmpError:
                pass
        ips = []
        try:
            for oid, mask in a.walk(IP_MASKS, limit=16):
                ips.append({"ip": oid[len(IP_MASKS) + 1:], "mask": mask})
            gw = a.get([DEFAULT_GW]).get(DEFAULT_GW)
        except S.SnmpError:
            gw = None
        self._used("radio", cred, ok=True)
        rx = S.number(r.get("dbm_int"))
        out = {"ip": ip, "cred": cred, "name": _txt(r.get("sysname")), "model": _txt(r.get("devtype")),
               "description": _txt(r.get("descr")), "firmware": _txt(r.get("sw")), "mac": S.mac(r.get("esn")), "role": role,
               "session": _txt(r.get("session")), "registered_to": S.mac(r.get("ap")),
               "color_code": r.get("cc") if isinstance(r.get("cc"), int) else None,
               "ap_color_code": r.get("cur_cc") if isinstance(r.get("cur_cc"), int) and r.get("cur_cc") >= 0 else None,
               "color_codes_extra": ccs, "freq_mhz": freq_mhz(r.get("freq")), "tx_power_dbm": S.number(r.get("txpwr")),
               "rx_dbm": rx if rx is not None else S.number(r.get("dbm")),
               "snr_v": S.number(r.get("snr_v")), "snr_h": S.number(r.get("snr_h")),
               "addresses": [x for x in ips if x["ip"] != "127.0.0.1"], "gateway": gw if gw and gw != "0.0.0.0" else None}
        self.radio = out
        return out

    # ---- alignment ----
    def _align_sample(self, agent):
        r = get_many(agent, ["session", "jitter", "dbm_int", "dbm", "dbm_h", "dbm_v", "snr_v", "snr_h"])
        rx = S.number(r.get("dbm_int"))
        if rx is None:
            rx = S.number(r.get("dbm"))
        if rx is None:
            pol = [x for x in (S.number(r.get("dbm_h")), S.number(r.get("dbm_v"))) if x is not None]
            rx = max(pol) if pol else None
        if rx is not None and (rx >= 0 or rx < -120):   # 0 or nonsense: not in session
            rx = None
        return dict(rx=rx, snr_v=S.number(r.get("snr_v")), snr_h=S.number(r.get("snr_h")),
                    jitter=S.number(r.get("jitter")), state=_word(r.get("session")))

    def _align_loop(self, agent, stop):
        while not stop.is_set():
            t0 = self.now()
            try:
                self.al.add(t0, **self._align_sample(agent))
            except S.SnmpTimeout:
                self.al.add(t0, state="no_answer")
            except S.SnmpError as e:
                self.al.add(t0, state="error")
                self.al_why = str(e)
            if t0 - self.al_seen > IDLE_STOP:
                self.al_why = "stopped: nobody watching for %d s" % IDLE_STOP
                break
            self._beep(t0)
            self._keep_ll(agent.host)
            stop.wait(max(0.05, 1.0 / self.get_settings()["align_hz"] - (self.now() - t0)))
        with self.lock:
            if self.al_stop is stop:
                self.al_thread = None

    def _beep(self, t):
        """The Cardputer's speaker (jbweb-audio "tone", needs the intercom module), about 3 a second."""
        if not self.al_beep or t - self.al_tone_at < 0.33:
            return
        hz = tone_hz((self.al.last or {}).get("rx"))
        mods = getattr(self.hub.app, "mods", None)
        ic = mods.live.get("intercom") if mods else None
        ic = ic[0] if ic else None
        link = getattr(ic, "link", None)
        if not hz or not link or not getattr(link, "connected", False) or getattr(ic, "state", "idle") != "idle":
            return
        self.al_tone_at = t
        try:
            asyncio.run_coroutine_threadsafe(link.cmd("tone %d 90" % hz), self.hub.app.loop)
        except RuntimeError:
            pass

    def align_start(self, ip, cred):
        agent = self._agent(ip, cred, timeout=0.6, retries=0)
        self._align_stop(None)
        with self.lock:
            self.al.reset()
            self.al_stop = threading.Event()
            self.al_target, self.al_seen, self.al_why = {"ip": ip, "cred": cred}, self.now(), None
            self.al_thread = threading.Thread(target=self._align_loop, args=(agent, self.al_stop), daemon=True,
                                              name="jbw-align")
            self.al_thread.start()
        self._used("radio", cred)
        self.hub.log("action", "Links: alignment started on %s" % ip)
        return self.align_get(watch=True)

    def _align_stop(self, why):
        with self.lock:
            t, self.al_thread = self.al_thread, None
            self.al_stop.set()
            if why:
                self.al_why = why
        if t and t is not threading.current_thread():
            t.join(2)

    def align_get(self, watch=True):
        if watch:
            self.al_seen = self.now()
        s = self.al.snapshot(self.now())
        s.update(on=self.al_thread is not None, target=self.al_target, why=self.al_why, beep=self.al_beep)
        return s

    def screen_line(self, rest):
        """The Cardputer (jbweb's ctl socket): align status|watch|start|stop|beep 0|1. One line back:
        OK <on|off> <rx x10|-> <snr V|-> <snr H|-> <peak x10|-> <best x10|-> <state> <beep 0|1>"""
        w = rest.split()
        try:
            if w == ["start"]:
                r = self.radio or self.al_target
                if not r or not r.get("cred"):
                    return "ERR no radio yet: find one on the Links page first"
                self.align_start(r["ip"], r["cred"])
            elif w == ["stop"]:
                self._align_stop("stopped on the Cardputer")
            elif len(w) == 2 and w[0] == "beep" and w[1] in ("0", "1"):
                self.al_beep = w[1] == "1"
            elif w not in (["status"], ["watch"]):
                return "ERR expected align status|watch|start|stop|beep 0|1"
        except ActionError as e:
            return "ERR " + e.err
        s = self.align_get(watch=w != ["status"])
        f10 = lambda v: "-" if v is None else str(int(round(v * 10)))
        f1 = lambda v: "-" if v is None else str(int(round(v)))
        return "OK %s %s %s %s %s %s %s %d" % ("on" if s["on"] else "off", f10(s["rx"]), f1(s["snr_v"]), f1(s["snr_h"]),
                                             f10(s["peak"]), f10(s["best"]), _word(s["state"]) if s["state"] else "-",
                                             1 if self.al_beep else 0)

    # ---- color code ----
    def _cc(self, body):
        v = body.get("new")
        if isinstance(v, bool) or not isinstance(v, int) or not CC_MIN <= v <= CC_MAX:
            raise ValueError("color code must be a whole number from %d to %d" % (CC_MIN, CC_MAX))
        return v

    def cc_preview(self, ip, cred, new):
        info = self.radio_info(ip, cred)
        cur, name, role = info["color_code"], info["name"] or ip, info["role"]
        if cur is None:
            raise ActionError(409, "This radio did not report its color code over SNMP")
        warn = []
        if new == cur:
            warn.append("That is already the color code: nothing would change.")
        if role == "SM":
            ap = info["ap_color_code"]
            if ap is not None and ap != new and new not in info["color_codes_extra"]:
                warn.append("This SM is registered to an AP with color code %d. With %d it will only register to an AP "
                            "using %d: the link drops until one does." % (ap, new, new))
            if new == 0:
                warn.append("Color code 0 on an SM is the factory value; pick the AP's color code instead.")
            what = "the SM will re-register (and may reboot)"
        else:
            warn.append("This is an AP: every SM registered to it drops unless it lists color code %d too." % new)
            what = "every SM re-registers (the AP may reboot)"
        cred_c = self._cred(cred)
        return {"ip": ip, "name": name, "role": role, "current": cur, "new": new, "changes": new != cur,
                "summary": "Color code %d → %d on %s %s: %s" % (cur, new, role, name, what), "warnings": warn,
                "writable": bool(cred_c.get("write_community")), "backup_dir": self.backup_dir()}

    def backup_dir(self):
        for d in self.paths["backups"]:
            parent = os.path.dirname(d)
            if os.path.isdir(d) or (os.path.isdir(parent) and os.access(parent, os.W_OK)):
                return d
        return self.paths["backups"][-1]

    def backup(self, agent, info):
        """The radio's configuration subtrees, walked over SNMP, as JSON in the backups folder. The file name."""
        tree = {}
        for root in BACKUP_TREES:
            for oid, v in agent.walk(root, limit=3000):
                tree[oid] = v.hex() if isinstance(v, bytes) else v
        if not tree:
            raise ActionError(502, "The radio returned no configuration to back up: nothing was changed")
        d = self.backup_dir()
        os.makedirs(d, exist_ok=True)
        mac = (info.get("mac") or info["ip"]).replace(":", "")
        fn = "pmp450_%s_%s.json" % (mac, time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now())))
        doc = {"kind": "cambium-snmp-config", "ip": info["ip"], "name": info.get("name"), "model": info.get("model"),
               "firmware": info.get("firmware"), "mac": info.get("mac"), "taken": int(self.now()),
               "note": "OCTET STRING values are hex", "oids": tree}
        with open(os.path.join(d, fn), "w") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
        return fn

    async def _cc_apply(self, req):
        if not self.hub.app.is_elevated(req):
            return Response.json({"err": "Enter the web password again first"}, 403)
        try:
            body = json.loads(req.body)
            if not isinstance(body, dict):
                raise ValueError
            ip, cred, new = _ip(body.get("ip")), body.get("cred"), self._cc(body)
            current = body.get("current")
            if isinstance(current, bool) or not isinstance(current, int):
                raise ValueError("current: the color code the preview showed")
        except (ValueError, TypeError) as e:
            return Response.json({"err": str(e) or "Bad JSON body"}, 400)
        reboot = body.get("reboot", True) is True
        who = req.peer[0] if getattr(req, "peer", None) else "?"
        try:
            r = await self.hub.app.loop.run_in_executor(None, self._cc_do, ip, cred, new, current, reboot)
        except ActionError as e:
            self.hub.log("action", "Links: color code change on %s to %d failed (from %s): %s" % (ip, new, who, e.err))
            return Response.json({"err": e.err}, e.status)
        self.hub.log("action", "Links: color code %d -> %d on %s %s (from %s); backup %s; read back %s%s" % (
            r["old"], new, r["role"], r["name"], who, r["backup"], r["readback"], "; reboot if required sent" if r["rebooted"] else ""))
        return Response.json(r)

    def _cc_do(self, ip, cred, new, current, reboot):
        info = self.radio_info(ip, cred)
        if info["color_code"] != current:
            raise ActionError(409, "The color code is now %s, not %d: preview again" % (info["color_code"], current))
        if new == current:
            raise ActionError(409, "That is already the color code")
        w = self._agent(ip, cred, write=True, timeout=2.0, retries=1)
        try:
            fn = self.backup(self._agent(ip, cred, timeout=2.0), info)
        except S.SnmpError as e:
            raise ActionError(502, "Backup failed, nothing was changed: %s" % e)
        except OSError as e:
            raise ActionError(500, "Backup could not be saved, nothing was changed: %s" % e.strerror)
        try:
            w.set_int(O["cc"], new)
        except S.SnmpError as e:
            raise ActionError(502, "The radio refused the change (%s): check the write community" % e)
        try:
            back = self._agent(ip, cred, timeout=2.0).get([O["cc"]]).get(O["cc"])
        except S.SnmpError:
            back = None
        rebooted = False
        if back == new and reboot:
            try:
                w.set_int(REBOOT_IF_REQUIRED, 1)
                rebooted = True
            except S.SnmpError:
                pass
        if back != new:
            raise ActionError(502, "Sent, but the radio reads back %s, not %d. Backup %s" % (back, new, fn))
        return {"ok": True, "old": current, "new": new, "readback": back, "backup": fn, "rebooted": rebooted,
                "role": info["role"], "name": info["name"] or ip}

    # ---- HTTP ----
    def actions(self):
        def cred_ip(body):
            return _ip(body.get("ip")), body.get("cred")

        def test_radio(body):
            ip, cred = cred_ip(body)
            try:
                r = get_many(self._agent(ip, cred), ["sysname", "sw", "devtype"])
            except S.SnmpError as e:
                self._used("radio", cred, ok=False)
                raise ActionError(504, str(e))
            self._used("radio", cred, ok=True)
            return {"ok": True, "text": "SNMP read OK: %s %s" % (_txt(r.get("devtype")) or "radio", _txt(r.get("sw")) or "")}

        def detect(body):
            return self.detect(body.get("cred"))

        def radio_info(body):
            return self.radio_info(*cred_ip(body))

        def align_start(body):
            return self.align_start(*cred_ip(body))

        def align_stop(body):
            self._align_stop("stopped from the page")
            return self.align_get(watch=False)

        def align_get(body):
            return self.align_get()

        def align_beep(body):
            if not isinstance(body.get("on"), bool):
                raise ValueError("on: true or false")
            self.al_beep = body["on"]
            return {"beep": self.al_beep}

        def cc_preview(body):
            ip, cred = cred_ip(body)
            return self.cc_preview(ip, cred, self._cc(body))

        def linklocal(body):   # {"set": "on"|"off"} or nothing (status): jumpboxd answers "<on|off> <seconds left>"
            v = body.get("set", "status")
            if v not in ("on", "off", "status"):
                raise ValueError("set: on or off")
            w = self.ctl("linklocal " + v).split()
            if v != "status":   # quiet (the page polls the status): log the switch itself
                self.hub.log("action", "Links: link-local 169.254.1.250 on eth0 " + v)
            if len(w) < 2 or w[0] not in ("on", "off") or not w[1].isdigit():
                raise BadReply(" ".join(w)[:60])
            return {"on": w[0] == "on", "left_s": int(w[1])}

        return {"creds_get": lambda body: self.public_creds(), "test_radio": test_radio, "linklocal": linklocal,
                "detect": detect, "radio_info": radio_info,
                "align_start": align_start, "align_stop": align_stop, "align_get": align_get, "align_beep": align_beep,
                "cc_preview": cc_preview, **self.cn_actions()}

    def routes(self):
        return [("POST", "creds_save", self._creds_save), ("POST", "cc_apply", self._cc_apply)]


MODULE = Links

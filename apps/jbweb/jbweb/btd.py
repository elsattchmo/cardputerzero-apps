"""jbweb-btd: cp0's own side of Bluetooth, as root beside bluetoothd (jbweb-btd.service, started with bluetooth.service).

Reach cp0 over Bluetooth, with the same services as the hotspot (the guard's zone `bluetooth`):
- PAN: a NAP on bridge pan0 (10.78.0.1/24). A dnsmasq child hands out 10.78.0.10-60 with no router and no DNS, so a
  client keeps its own internet; jbweb listens on 10.78.0.1 while pan0 has it. On unless switched off.
- Serial console: an SPP profile (RFCOMM channel 1) whose connections get a login (agetty on a pty). Off unless on.
- Pairing: discoverable and pairable only for WINDOW s after "Make discoverable" (jbweb or the Cardputer). The agent
  shows a numeric-comparison code on the Cardputer and the web page and pairs only on a yes there; that device is then
  trusted. Pairing with no code (just works) from outside is refused; NAP and the console are for paired and trusted
  devices only (bluetoothd asks the agent for anything else, and the agent says no).
- The BLE explorer for jbweb: scan, connect (one device at a time), the GATT tree, read, write, notifications.
Every pairing, connection, refusal and BLE connect/write is logged (the journal, and jbweb's log through watch).

jbweb talks to it on SOCK (mode 0666; SO_PEERCRED lets only root and jbweb in): one JSON request line, one JSON reply
line ({"ok": true, ...} or {"ok": false, "err": why}). {"op": "watch"} keeps the connection open and streams events:
{"ev": "state", ...state()}, {"ev": "log", "seq", "t", "text"}, {"ev": "notify", "id", "hex", "t"}.
Ops: status | discoverable | confirm {accept} | set {pan?, spp?} | ble_scan {secs} | ble_connect {mac} | ble_tree
| diag | ble_read {id} | ble_write {id, hex, response} | ble_notify {id, on} | ble_disconnect. A GATT id is the object's path
under the connected device ("service000a/char000b[/desc000d]"); nothing else from jbweb reaches D-Bus.

The logic (Btd, Server) is plain Python over a small bus/loop interface so the tests run it on a fake BlueZ;
Bluez/GLoop below are the real ones (python3-dbus, python3-gi), imported only by main().
"""
import errno
import json
import os
import pwd
import re
import signal
import socket
import struct
import subprocess
import time

SOCK = "/run/jbweb-btd/ctl"
SETTINGS = "/var/lib/jbweb-btd/settings.json"
LEASES = "/run/jbweb-btd/pan.leases"
PAN_IF, PAN_GW, PAN_PREFIX = "pan0", "10.78.0.1", 24
DHCP_RANGE = "10.78.0.10,10.78.0.60,255.255.255.0,12h"
WINDOW = 120          # s discoverable and pairable after "Make discoverable"
CONFIRM_WAIT = 60     # s a pairing code waits for a yes
DEFAULTS = {"pan": True, "spp": False}
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
AGETTY = "/sbin/agetty"
UUID_SPP = "00001101-0000-1000-8000-00805f9b34fb"
UUID_PANU = "00001115-0000-1000-8000-00805f9b34fb"
UUID_NAP = "00001116-0000-1000-8000-00805f9b34fb"
MAC = re.compile(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}")
GATT_ID = re.compile(r"service[0-9a-f]{4}(/char[0-9a-f]{4}(/desc[0-9a-f]{4})?)?")
HEX = re.compile(r"([0-9a-f]{2})*")
DEV, SVC, CHR, DSC = "org.bluez.Device1", "org.bluez.GattService1", "org.bluez.GattCharacteristic1", "org.bluez.GattDescriptor1"
ADAPTER = "org.bluez.Adapter1"
MAX_WRITE = 512


def bt_blocked(root="/sys/class/rfkill"):
    """True while any Bluetooth radio is soft-blocked (jumpboxd's `radio bt off`)."""
    try:
        for n in os.listdir(root):
            def rd(f):
                with open(os.path.join(root, n, f)) as fh:
                    return fh.read().strip()
            try:
                if rd("type") == "bluetooth" and rd("soft") == "1":
                    return True
            except OSError:
                pass
    except OSError:
        pass
    return False


def mac_of(path):
    """/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF[/...] -> "AA:BB:CC:DD:EE:FF", else None."""
    m = re.search(r"/dev_([0-9A-F]{2}(?:_[0-9A-F]{2}){5})(?:/|$)", path or "")
    return m.group(1).replace("_", ":") if m else None


class Btd:
    def __init__(self, bus, loop, settings_path=SETTINGS, run=None, spawn=None, sys_net="/sys/class/net", popen=subprocess.Popen,
                 rfkill="/sys/class/rfkill"):
        self.bus, self.loop, self.settings_path, self.sys_net, self.rfkill = bus, loop, settings_path, sys_net, rfkill
        self.run = run or (lambda argv: subprocess.run(argv, env=ENV, capture_output=True, text=True, timeout=10))
        self.spawn = spawn or spawn_getty
        self.popen = popen             # dnsmasq
        self.adapter = None            # "/org/bluez/hci0" once there
        self.window_until, self.window_timer = 0, None
        self.pending = None            # the pairing waiting for a yes: {mac, name, code, ok, err, timer}
        self.confirmed = set()         # MACs a yes was given for: trusted once paired
        self.events, self.seq = [], 0  # the last 50 log lines
        self.watchers = set()          # callables taking one event dict
        self.settings = dict(DEFAULTS)
        try:
            with open(settings_path) as f:
                s = json.load(f)
            self.settings.update({k: v for k, v in s.items() if k in DEFAULTS and isinstance(v, bool)})
        except (OSError, ValueError, AttributeError):
            pass
        self.pan_up, self.dnsmasq, self.profile_up = False, None, False
        self.consoles = {}             # MAC -> Console
        self.ble = None                # {mac, path, notify: set of ids}
        self.ble_busy = False
        self.refusals = []             # the last 10 refused or failed pairings: {t, mac, why}
        self.agent_up = False
        self.auth_refusals = []        # the last 5 refused service authorizations (not pairing)

    # ---- events ----
    def log(self, text):
        self.seq += 1
        e = {"seq": self.seq, "t": int(time.time()), "text": text}
        self.events = (self.events + [e])[-50:]
        print(text, flush=True)   # the journal
        self.emit(dict(e, ev="log"))

    def refused(self, mac, why):
        """Record a refusal or failure (the caller logs it): never the pairing code."""
        self.refusals = (self.refusals + [{"t": int(time.time()), "mac": mac, "why": why}])[-10:]

    def emit(self, ev):
        for w in list(self.watchers):
            w(ev)

    def changed(self):
        self.emit(dict(self.state(), ev="state"))

    def _dev(self, path, objs=None):
        return (objs if objs is not None else self.bus.objects()).get(path, {}).get(DEV, {})

    def _name(self, path, props=None):
        p = props if props is not None else self._dev(path)
        return re.sub(r"[\x00-\x1f\x7f]", "", str(p.get("Alias") or p.get("Name") or mac_of(path) or "a device"))[:64]

    def window_left(self):
        return max(0, int(round(self.window_until - self.loop.now()))) if self.window_until else 0

    def state(self):
        objs = self.bus.objects() if self.adapter else {}
        ad = objs.get(self.adapter, {}).get(ADAPTER, {}) if self.adapter else {}
        p = self.pending
        return {"ready": bool(self.adapter), "blocked": bt_blocked(self.rfkill), "powered": bool(ad.get("Powered")), "name": ad.get("Alias") or "",
                "address": ad.get("Address") or "", "discoverable": self.window_left(),
                "pairing": {"mac": p["mac"], "name": p["name"], "code": p["code"]} if p else None,
                "settings": dict(self.settings), "pan": {"on": self.pan_up, "address": PAN_GW, "clients": self.pan_clients(objs)},
                "spp": {"on": self.profile_up, "clients": [{"mac": m, "name": c.name} for m, c in sorted(self.consoles.items())]},
                "ble": {"mac": self.ble["mac"], "name": self._name(self.ble["path"], objs.get(self.ble["path"], {}).get(DEV, {})),
                        "notify": sorted(self.ble["notify"])} if self.ble else None}

    def diag(self):
        """Why pairing works or not: adapter, agent, window, pending (no code), the last refusals, the paired devices."""
        objs = self.bus.objects() if self.adapter else {}
        ad = objs.get(self.adapter, {}).get(ADAPTER, {}) if self.adapter else {}
        p, paired = self.pending, []
        for path, ifs in sorted(objs.items()):
            d = ifs.get(DEV)
            if d and d.get("Paired") and mac_of(path):
                u = [str(x).lower() for x in d.get("UUIDs", [])]
                paired.append({"mac": mac_of(path), "name": self._name(path, d), "trusted": bool(d.get("Trusted")),
                               "connected": bool(d.get("Connected")), "uuids": u[:32], "can_tether": UUID_NAP in u,
                               "panu": UUID_PANU in u})
        return {"adapter": {"powered": bool(ad.get("Powered")), "pairable": bool(ad.get("Pairable")),
                            "discoverable": bool(ad.get("Discoverable")), "class": int(ad.get("Class") or 0)},
                "agent": {"registered_at_start": self.agent_up}, "window_left": self.window_left(),
                "pending": {"mac": p["mac"], "name": p["name"]} if p else None,
                "last_refusals": list(self.refusals), "last_authorize_refusals": list(self.auth_refusals), "paired": paired}

    # ---- start ----
    def start(self):
        """Find the adapter (bluetoothd may still be bringing hci0 up: again in 5 s), register the agent, apply settings."""
        objs = self.bus.objects()
        ads = sorted(p for p, ifs in objs.items() if ADAPTER in ifs)
        if not ads:
            self.loop.later(5, self.start)
            return
        self.adapter = ads[0]
        for k, v in (("Discoverable", False), ("Pairable", False)):   # nobody pairs until "Make discoverable"
            self._set(k, v)
        self.bus.agent()
        self.agent_up = True
        self.apply()
        self.log("Bluetooth ready (%s)" % (objs[self.adapter][ADAPTER].get("Address") or self.adapter))
        self.changed()

    def _set(self, name, value, path=None, iface=ADAPTER):
        try:
            self.bus.set(path or self.adapter, iface, name, value)
            return True
        except Exception as e:
            self.log("Bluetooth: could not set %s: %s" % (name, e))
            return False

    def save(self):
        tmp = self.settings_path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
            with open(tmp, "w") as f:
                json.dump(self.settings, f)
            os.replace(tmp, self.settings_path)
        except OSError as e:
            self.log("Bluetooth: settings not saved: %s" % e)

    def apply(self):
        if self.settings["pan"] != self.pan_up:
            self.pan_start() if self.settings["pan"] else self.pan_stop()
        if self.settings["spp"] != self.profile_up:
            ok = self.bus.profile(self.settings["spp"])
            self.profile_up = self.settings["spp"] and ok
            if not self.settings["spp"]:
                for c in list(self.consoles.values()):
                    c.end("the serial console was switched off")
            self.log("Serial console over Bluetooth %s" % ("on (RFCOMM channel 1)" if self.profile_up
                                                          else "off" if ok else "could not be registered"))

    # ---- the pairing window ----
    def discoverable(self):
        if not self.adapter:
            return "Bluetooth is not ready"
        for k, v in (("Powered", True), ("Pairable", True), ("DiscoverableTimeout", WINDOW), ("Discoverable", True)):
            if not self._set(k, v):
                return "could not make cp0 discoverable"
        if self.window_timer:
            self.window_timer.cancel()
        self.window_until = self.loop.now() + WINDOW
        self.window_timer = self.loop.later(WINDOW, self.close_window)
        self.log("Discoverable and pairable for %d s" % WINDOW)
        self.changed()
        return None

    def close_window(self):
        self.window_timer = None
        if self.window_until:
            self.window_until = 0
            self._set("Discoverable", False)
            self._set("Pairable", False)
            self.log("No longer discoverable")
            self.changed()

    # ---- the agent (bluetoothd calls these through Bluez) ----
    def agent_confirm(self, path, passkey, ok, err):
        mac, name = mac_of(path), self._name(path)
        if not self.window_left():
            self.log("Refused pairing from %s (%s): cp0 is not discoverable" % (name, mac))
            self.refused(mac, "window closed")
            return err()
        if self.pending:
            self.log("Refused pairing from %s (%s): another pairing is waiting" % (name, mac))
            self.refused(mac, "another pairing pending")
            return err()
        code = "%06d" % (passkey % 1000000)
        self.pending = {"mac": mac, "name": name, "code": code, "ok": ok, "err": err,
                        "timer": self.loop.later(CONFIRM_WAIT, lambda: self.answer(False, "no answer"))}
        self.log("Pairing request from %s (%s): code %s" % (name, mac, code))
        self.changed()

    def answer(self, accept, why=""):
        """The yes or no for the waiting pairing (web page, Cardputer key, or the timeout). False: nothing waits."""
        p, self.pending = self.pending, None
        if not p:
            return False
        p["timer"].cancel()
        if accept:
            self.confirmed.add(p["mac"])
            p["ok"]()
            self.log("Pairing with %s (%s) confirmed" % (p["name"], p["mac"]))
        else:
            p["err"]()
            self.refused(p["mac"], "timed out" if why == "no answer" else "rejected")
            self.log("Pairing with %s (%s) rejected%s" % (p["name"], p["mac"], ": " + why if why else ""))
        self.changed()
        return True

    def agent_cancel(self):
        p, self.pending = self.pending, None
        if p:
            p["timer"].cancel()
            self.log("Pairing with %s (%s) cancelled by the device" % (p["name"], p["mac"]))
            self.refused(p["mac"], "failed: cancelled by the device")
            self.changed()
        else:
            self.log("Pairing cancelled by bluetoothd")
            self.refused(None, "failed: cancelled by bluez")

    def agent_no_code(self, path, kind):
        """RequestPinCode / RequestPasskey / DisplayPinCode: the phone wants a PIN or passkey, the agent only does yes/no."""
        self.log("Refused %s from %s (%s): only numeric comparison" % (kind, self._name(path), mac_of(path)))
        self.refused(mac_of(path), "no code method")

    def agent_authorize(self, path, uuid, ok, err):
        """AuthorizeService (uuid) or RequestAuthorization (None: pairing with no code): paired + trusted only."""
        d = self._dev(path)
        if uuid and d.get("Paired") and d.get("Trusted"):
            return ok()
        self.log("Refused %s from %s (%s): %s" % ("service " + uuid if uuid else "pairing without a code",
                                                 self._name(path, d), mac_of(path), "not paired and trusted" if uuid
                                                 else "only numeric-comparison pairing is accepted"))
        if uuid:
            self.auth_refusals = (self.auth_refusals + [{"t": int(time.time()), "mac": mac_of(path), "uuid": uuid}])[-5:]
        else:
            self.refused(mac_of(path), "no code method")
        err()

    def props_changed(self, path, iface, changed):
        if iface == DEV:
            mac = mac_of(path)
            if changed.get("Paired") is True and mac in self.confirmed:
                self.confirmed.discard(mac)
                self._set("Trusted", True, path, DEV)
                self.log("Paired and trusted: %s (%s)" % (self._name(path), mac))
            if changed.get("Connected") is False and mac in self.confirmed:   # a yes was given, the link dropped before Paired
                self.log("Pairing with %s (%s) failed: disconnected before it finished" % (self._name(path), mac))
                self.refused(mac, "failed: disconnected before pairing finished")
            if "Connected" in changed:
                self.log("%s (%s) %s" % (self._name(path), mac, "connected" if changed["Connected"] else "disconnected"))
                if not changed["Connected"] and self.ble and self.ble["path"] == path:
                    self.ble = None
                    self.emit({"ev": "ble", "connected": False})
            if {"Paired", "Connected", "Trusted"} & set(changed):
                self.changed()
        elif iface == ADAPTER and changed.get("Discoverable") is False and self.window_until:
            self.close_window()
        elif iface == CHR and "Value" in changed and self.ble and path.startswith(self.ble["path"] + "/"):
            gid = path[len(self.ble["path"]) + 1:]
            if gid in self.ble["notify"]:
                self.emit({"ev": "notify", "id": gid, "hex": bytes(changed["Value"]).hex(), "t": time.time()})

    # ---- PAN ----
    def pan_start(self):
        steps = [["ip", "link", "add", PAN_IF, "type", "bridge"], ["ip", "addr", "replace", "%s/%d" % (PAN_GW, PAN_PREFIX),
                 "dev", PAN_IF], ["ip", "link", "set", PAN_IF, "up"]]
        for i, argv in enumerate(steps):
            r = self.run(argv)
            if r.returncode and not (i == 0 and "exists" in (r.stderr or "")):
                self.log("Bluetooth network not started: %s: %s" % (" ".join(argv), (r.stderr or "").strip()[:200]))
                return
        try:
            self.dnsmasq = self.popen(
                ["dnsmasq", "--keep-in-foreground", "--conf-file=/dev/null", "--interface=" + PAN_IF, "--bind-interfaces",
                 "--except-interface=lo", "--port=0", "--dhcp-range=" + DHCP_RANGE, "--dhcp-option=3", "--dhcp-option=6",
                 "--dhcp-leasefile=" + LEASES, "--dhcp-authoritative", "--pid-file="], env=ENV,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.log("Bluetooth network: no DHCP (dnsmasq: %s)" % e)
        self.bus.call(self.adapter, "org.bluez.NetworkServer1", "Register", ["nap", PAN_IF],
                      lambda _r: self._pan(True), lambda e: self.log("Bluetooth network not registered: %s" % e))

    def _pan(self, up):
        self.pan_up = up
        self.log("Bluetooth network (PAN) %s" % ("on: %s" % PAN_GW if up else "off"))
        self.changed()

    def pan_stop(self):
        self.bus.call(self.adapter, "org.bluez.NetworkServer1", "Unregister", ["nap"], None, None)
        if self.dnsmasq:
            self.dnsmasq.terminate()
            try:
                self.dnsmasq.wait(3)
            except subprocess.TimeoutExpired:
                self.dnsmasq.kill()
            self.dnsmasq = None
        self.run(["ip", "link", "del", PAN_IF])
        self._pan(False)

    def pan_clients(self, objs):
        """The devices on the bridge: one bnep port each; named by the connected devices, those that offer PANU first
        (Windows may not list it; the bridge does not say which device a bnep port is)."""
        try:
            ports = sorted(n for n in os.listdir(os.path.join(self.sys_net, PAN_IF, "brif")) if n.startswith("bnep"))
        except OSError:
            return []
        devs = sorted(((p, d) for p, ifs in objs.items() for d in [ifs.get(DEV)] if d and d.get("Connected") and d.get("Trusted")),
                      key=lambda x: UUID_PANU not in [str(u).lower() for u in x[1].get("UUIDs", [])])
        out = [{"mac": mac_of(p), "name": self._name(p, d)} for p, d in devs[:len(ports)]]
        return out + [{"mac": None, "name": "a device"}] * (len(ports) - len(out))

    # ---- the serial console (SPP) ----
    def console_new(self, path, fd):
        mac, d = mac_of(path), self._dev(path)
        if not (self.profile_up and d.get("Paired") and d.get("Trusted")) or mac in self.consoles:
            os.close(fd)
            self.log("Refused the serial console to %s (%s): %s" % (self._name(path, d), mac, "already open" if mac in self.consoles
                     else "not paired and trusted" if self.profile_up else "the console is off"))
            return
        try:
            self.consoles[mac] = Console(self, fd, mac, self._name(path, d))
        except OSError as e:
            os.close(fd)
            self.log("Serial console for %s failed: %s" % (mac, e))
            return
        self.log("Serial console opened by %s (%s)" % (self._name(path, d), mac))
        self.changed()

    def console_drop(self, path):
        c = self.consoles.get(mac_of(path))
        if c:
            c.end("the device disconnected")

    # ---- BLE ----
    def _dev_path(self, mac):
        return "%s/dev_%s" % (self.adapter, mac.replace(":", "_"))

    def ble_scan(self, secs, reply):
        def stop():
            objs = self.bus.objects()
            devs = []
            for p, ifs in objs.items():
                d = ifs.get(DEV)
                if not d or not p.startswith(self.adapter + "/") or d.get("RSSI") is None:
                    continue
                devs.append({"mac": mac_of(p), "name": str(d.get("Name") or d.get("Alias") or "")[:64], "rssi": int(d["RSSI"]),
                             "uuids": [str(u).lower() for u in d.get("UUIDs", [])][:32], "connected": bool(d.get("Connected")),
                             "paired": bool(d.get("Paired")), "type": d.get("AddressType") or "",
                             "mfr": {"%04x" % int(k): bytes(v).hex() for k, v in (d.get("ManufacturerData") or {}).items()}})
            devs.sort(key=lambda x: -x["rssi"])
            self.bus.call(self.adapter, ADAPTER, "StopDiscovery", [], None, None)
            self.ble_busy = False
            reply({"ok": True, "devices": devs[:100]})

        def started(_r):
            self.loop.later(secs, stop)

        def failed(e):
            self.ble_busy = False
            reply({"ok": False, "err": "scan failed: %s" % e})
        self._set("Powered", True)
        self.ble_busy = True
        self.bus.call(self.adapter, ADAPTER, "SetDiscoveryFilter", [{"Transport": "le"}], None, None)
        self.bus.call(self.adapter, ADAPTER, "StartDiscovery", [], started, failed)

    def ble_connect(self, mac, reply):
        if self.ble:
            return reply({"ok": False, "err": "one device at a time: disconnect %s first" % self.ble["mac"]})
        path = self._dev_path(mac)
        if not self._dev(path):
            return reply({"ok": False, "err": "%s is not known: scan first" % mac})
        self.ble_busy = True
        tries = [40]

        def resolved(_r=None):
            if self._dev(path).get("ServicesResolved"):
                self.ble_busy = False
                self.ble = {"mac": mac, "path": path, "notify": set()}
                self.log("BLE: connected to %s (%s)" % (self._name(path), mac))
                self.changed()
                return reply({"ok": True, "tree": self.tree()})
            tries[0] -= 1
            if tries[0] <= 0:
                self.ble_busy = False
                self.bus.call(path, DEV, "Disconnect", [], None, None)
                return reply({"ok": False, "err": "connected, but the device never listed its services"})
            self.loop.later(0.25, resolved)

        def failed(e):
            self.ble_busy = False
            reply({"ok": False, "err": "connect failed: %s" % e})
        self.bus.call(path, DEV, "Connect", [], resolved, failed)

    def tree(self):
        """The connected device's services -> characteristics -> descriptors, by GATT id, in handle order."""
        if not self.ble:
            return []
        objs, base = self.bus.objects(), self.ble["path"] + "/"
        rel = sorted(p[len(base):] for p in objs if p.startswith(base) and GATT_ID.fullmatch(p[len(base):]))
        svcs = []
        for r in rel:
            ifs = objs[base + r]
            if SVC in ifs:
                svcs.append({"id": r, "uuid": str(ifs[SVC].get("UUID", "")).lower(), "primary": bool(ifs[SVC].get("Primary")),
                             "chars": []})
            elif CHR in ifs and svcs and r.startswith(svcs[-1]["id"] + "/"):
                svcs[-1]["chars"].append({"id": r, "uuid": str(ifs[CHR].get("UUID", "")).lower(),
                                          "flags": [str(f) for f in ifs[CHR].get("Flags", [])], "descs": []})
            elif DSC in ifs and svcs and svcs[-1]["chars"] and r.startswith(svcs[-1]["chars"][-1]["id"] + "/"):
                svcs[-1]["chars"][-1]["descs"].append({"id": r, "uuid": str(ifs[DSC].get("UUID", "")).lower()})
        return svcs

    def _gatt(self, gid):
        """(path, interface) of a GATT id on the connected device, else None."""
        if not self.ble or not isinstance(gid, str) or not GATT_ID.fullmatch(gid) or "/char" not in gid:
            return None
        path = self.ble["path"] + "/" + gid
        ifs = self.bus.objects().get(path, {})
        return (path, CHR) if CHR in ifs else (path, DSC) if DSC in ifs else None

    def ble_read(self, gid, reply):
        g = self._gatt(gid)
        if not g:
            return reply({"ok": False, "err": "no such characteristic or descriptor"})
        self.bus.call(g[0], g[1], "ReadValue", [{}], lambda v: reply({"ok": True, "id": gid, "hex": bytes(v).hex()}),
                      lambda e: reply({"ok": False, "err": "read failed: %s" % e}))

    def ble_write(self, gid, data, response, reply):
        g = self._gatt(gid)
        if not g:
            return reply({"ok": False, "err": "no such characteristic or descriptor"})

        def done(_r):
            self.log("BLE: wrote %d byte%s to %s on %s%s" % (len(data), "" if len(data) == 1 else "s", gid, self.ble["mac"],
                                                            "" if response else " (no response)"))
            reply({"ok": True})
        self.bus.write(g[0], g[1], data, response, done, lambda e: reply({"ok": False, "err": "write failed: %s" % e}))

    def ble_notify(self, gid, on, reply):
        g = self._gatt(gid)
        if not g or g[1] != CHR:
            return reply({"ok": False, "err": "no such characteristic"})
        if on == (gid in self.ble["notify"]):
            return reply({"ok": True})

        def done(_r):
            if self.ble:
                (self.ble["notify"].add if on else self.ble["notify"].discard)(gid)
            reply({"ok": True})
        self.bus.call(g[0], CHR, "StartNotify" if on else "StopNotify", [], done,
                      lambda e: reply({"ok": False, "err": "notify failed: %s" % e}))

    def ble_disconnect(self, reply=None):
        b, self.ble = self.ble, None
        if b:
            for gid in b["notify"]:
                self.bus.call(b["path"] + "/" + gid, CHR, "StopNotify", [], None, None)
            self.bus.call(b["path"], DEV, "Disconnect", [], None, None)
            self.log("BLE: disconnected from %s" % b["mac"])
            self.changed()
        if reply:
            reply({"ok": True})

    def stop_notify_all(self):
        """The explorer page went away: notifications stop (the connection stays)."""
        if self.ble:
            for gid in list(self.ble["notify"]):
                self.bus.call(self.ble["path"] + "/" + gid, CHR, "StopNotify", [], None, None)
            self.ble["notify"].clear()

    # ---- requests ----
    def handle(self, req, reply):
        """One request dict from jbweb; reply(dict) exactly once, maybe later. Everything is validated here too."""
        op = req.get("op") if isinstance(req, dict) else None
        busy_ops = ("ble_scan", "ble_connect")
        if op not in ("status", "diag", "discoverable", "confirm", "set", "ble_scan", "ble_connect", "ble_tree", "ble_read",
                      "ble_write", "ble_notify", "ble_disconnect", "ble_stop_notify"):
            return reply({"ok": False, "err": "unknown op"})
        if op not in ("status", "diag") and not self.adapter:
            return reply({"ok": False, "err": "Bluetooth is not ready"})
        if op in busy_ops and self.ble_busy:
            return reply({"ok": False, "err": "a BLE scan or connect is running"})
        if op == "status":
            return reply(dict(self.state(), ok=True, events=self.events[-20:]))
        if op == "diag":
            return reply(dict(self.diag(), ok=True))
        if op in ("discoverable", "ble_scan", "ble_connect") or (op == "set" and req.get("pan") is True):
            if bt_blocked(self.rfkill):
                return reply({"ok": False, "err": "Bluetooth is off"})
        if op == "discoverable":
            why = self.discoverable()
            return reply({"ok": False, "err": why} if why else {"ok": True, "left": self.window_left()})
        if op == "confirm":
            if not isinstance(req.get("accept"), bool):
                return reply({"ok": False, "err": "accept must be true or false"})
            return reply({"ok": True} if self.answer(req["accept"], "rejected by the user" if not req["accept"] else "")
                         else {"ok": False, "err": "no pairing is waiting"})
        if op == "set":
            new = {k: req[k] for k in DEFAULTS if k in req}
            if not new or any(not isinstance(v, bool) for v in new.values()):
                return reply({"ok": False, "err": "expected pan and/or spp, true or false"})
            self.settings.update(new)
            self.save()
            self.apply()
            self.changed()
            return reply({"ok": True, "settings": dict(self.settings)})
        if op == "ble_scan":
            secs = req.get("secs", 8)
            if type(secs) is not int or not 1 <= secs <= 30:
                return reply({"ok": False, "err": "secs must be 1-30"})
            return self.ble_scan(secs, reply)
        if op == "ble_connect":
            mac = req.get("mac")
            if not isinstance(mac, str) or not MAC.fullmatch(mac.upper()):
                return reply({"ok": False, "err": "bad MAC address"})
            return self.ble_connect(mac.upper(), reply)
        if op == "ble_tree":
            return reply({"ok": True, "tree": self.tree(), "mac": self.ble and self.ble["mac"]})
        if op == "ble_read":
            return self.ble_read(req.get("id"), reply)
        if op == "ble_write":
            hx = req.get("hex")
            if not isinstance(hx, str) or not HEX.fullmatch(hx.lower()) or not 0 < len(hx) <= 2 * MAX_WRITE:
                return reply({"ok": False, "err": "hex must be 1-%d bytes" % MAX_WRITE})
            if not isinstance(req.get("response"), bool):
                return reply({"ok": False, "err": "response must be true or false"})
            return self.ble_write(req.get("id"), bytes.fromhex(hx), req["response"], reply)
        if op == "ble_notify":
            if not isinstance(req.get("on"), bool):
                return reply({"ok": False, "err": "on must be true or false"})
            return self.ble_notify(req.get("id"), req["on"], reply)
        if op == "ble_stop_notify":
            self.stop_notify_all()
            return reply({"ok": True})
        return self.ble_disconnect(reply)


def spawn_getty(tty):
    """agetty on the pty (its own session: it takes the tty as its controlling terminal), the login as any console."""
    return subprocess.Popen([AGETTY, "-L", "-8", "--noclear", tty, "115200", "vt100"], env=ENV, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


class Console:
    """One SPP connection: the RFCOMM socket <-> a pty whose other end runs a login (agetty). Ends with either side."""

    def __init__(self, btd, fd, mac, name):
        self.btd, self.fd, self.mac, self.name, self.done = btd, fd, mac, name, False
        self.master, self.slave = os.openpty()
        try:
            self.proc = btd.spawn(os.ttyname(self.slave)[len("/dev/"):])
        except Exception:
            os.close(self.master)
            os.close(self.slave)
            raise
        # the slave stays open here until the end: reads on the master never see EIO between logins
        self.watches = [btd.loop.watch(fd, self._from_bt), btd.loop.watch(self.master, self._from_tty),
                        btd.loop.child(self.proc.pid, lambda: self.end("logged out"))]

    def _pump(self, src, dst):
        try:
            data = os.read(src, 4096)
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EINTR):
                return
            data = b""
        if not data:
            return self.end("the connection closed")
        try:
            while data:
                data = data[os.write(dst, data):]
        except OSError:
            self.end("the connection closed")

    def _from_bt(self):
        self._pump(self.fd, self.master)

    def _from_tty(self):
        self._pump(self.master, self.fd)

    def end(self, why):
        if self.done:
            return
        self.done = True
        for w in self.watches:
            w.cancel()
        for f in (self.fd, self.master, self.slave):
            try:
                os.close(f)
            except OSError:
                pass
        try:
            os.killpg(self.proc.pid, signal.SIGHUP)
        except (OSError, AttributeError):
            pass
        self.btd.consoles.pop(self.mac, None)
        self.btd.log("Serial console for %s (%s) closed: %s" % (self.name, self.mac, why))
        self.btd.changed()


class Server:
    """The jbweb socket: JSON lines, peers checked by SO_PEERCRED (allowed uids)."""

    def __init__(self, btd, loop, path, uids):
        self.btd, self.loop, self.uids = btd, loop, uids
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        os.chmod(path, 0o666)   # who may talk is SO_PEERCRED's job: jbweb has no group in common with root
        self.sock.listen(8)
        self.sock.setblocking(False)
        self.clients = {}
        self.loop.watch(self.sock.fileno(), self._accept)

    def _accept(self):
        try:
            c, _ = self.sock.accept()
        except OSError:
            return
        uid = struct.unpack("3i", c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        if uid not in self.uids or len(self.clients) >= 16:
            c.close()
            return
        c.setblocking(False)
        st = self.clients[c] = {"buf": b"", "watch": None, "w": None}
        st["w"] = self.loop.watch(c.fileno(), lambda: self._read(c))

    def _close(self, c):
        st = self.clients.pop(c, None)
        if st:
            st["w"].cancel()
            self.btd.watchers.discard(st["watch"])
            if st["watch"]:
                self.btd.stop_notify_all()   # jbweb went away: nobody sees the notifications any more
        c.close()

    def _send(self, c, obj):
        if c not in self.clients:
            return
        try:
            c.setblocking(True)
            c.settimeout(2)
            c.sendall((json.dumps(obj) + "\n").encode())
            c.setblocking(False)
        except OSError:
            self._close(c)

    def _read(self, c):
        try:
            data = c.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        st = self.clients.get(c)
        if not data or not st:
            return self._close(c)
        st["buf"] += data
        if len(st["buf"]) > 8192:
            return self._close(c)
        while b"\n" in st["buf"]:
            line, st["buf"] = st["buf"].split(b"\n", 1)
            try:
                req = json.loads(line)
            except ValueError:
                req = None
            if isinstance(req, dict) and req.get("op") == "watch":
                st["watch"] = lambda ev, c=c: self._send(c, ev)
                self.btd.watchers.add(st["watch"])
                self._send(c, dict(self.btd.state(), ev="state"))
                continue
            try:
                self.btd.handle(req, lambda r, c=c: self._send(c, r))
            except Exception as e:   # a bug must not take the daemon (and the agent) down
                self.btd.log("jbweb-btd: %s failed: %s" % (req.get("op") if isinstance(req, dict) else "request", e))
                self._send(c, {"ok": False, "err": "internal error"})


# ---------------------------------------------------------------- the real bus and loop (device only) ----

class _Handle:
    def __init__(self, cancel):
        self._cancel = cancel

    def cancel(self):
        c, self._cancel = self._cancel, None
        if c:
            c()


class GLoop:
    def __init__(self):
        from gi.repository import GLib
        self.G = GLib

    def now(self):
        return time.monotonic()

    def later(self, secs, fn):
        h = None

        def fire():
            h._cancel = None
            fn()
            return False
        sid = self.G.timeout_add(int(secs * 1000), fire)
        h = _Handle(lambda: self.G.source_remove(sid))
        return h

    def watch(self, fd, fn):
        def cb(*_a):
            fn()
            return True
        sid = self.G.io_add_watch(fd, self.G.PRIORITY_DEFAULT, self.G.IO_IN | self.G.IO_HUP | self.G.IO_ERR, cb)
        return _Handle(lambda: self.G.source_remove(sid))

    def child(self, pid, fn):
        h = None

        def cb(*_a):
            if h._cancel:
                h._cancel = None
                fn()
        sid = self.G.child_watch_add(self.G.PRIORITY_DEFAULT, pid, cb)
        h = _Handle(lambda: self.G.source_remove(sid))
        return h

    def run(self):
        self.G.MainLoop().run()


class Bluez:
    """BlueZ over dbus-python: objects, calls, properties, PropertiesChanged, and cp0's agent and SPP profile."""
    AGENT, PROFILE = "/org/jbweb/agent", "/org/jbweb/console"

    def __init__(self):
        import dbus
        import dbus.mainloop.glib
        import dbus.service
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self.dbus, self.bus, self.btd = dbus, dbus.SystemBus(), None

    def native(self, v):
        d = self.dbus
        if isinstance(v, d.Boolean):
            return bool(v)
        if isinstance(v, d.Array) and v.signature == "y":
            return bytes(bytearray(v))
        if isinstance(v, dict):
            return {self.native(k): self.native(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [self.native(x) for x in v]
        return int(v) if isinstance(v, int) else float(v) if isinstance(v, float) else str(v) if isinstance(v, str) else v

    def attach(self, btd):
        self.btd = btd
        self.bus.add_signal_receiver(lambda iface, ch, _inv, path=None: btd.props_changed(str(path), str(iface), self.native(ch)),
                                     "PropertiesChanged", "org.freedesktop.DBus.Properties", "org.bluez", path_keyword="path")
        self._objects()

    def objects(self):
        om = self.dbus.Interface(self.bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
        return self.native(om.GetManagedObjects())

    def call(self, path, iface, method, args, ok, err, timeout=25):
        d = self.dbus
        args = [d.Dictionary(a, signature="sv") if isinstance(a, dict) else a for a in args]
        getattr(d.Interface(self.bus.get_object("org.bluez", path), iface), method)(
            *args, reply_handler=lambda *r: ok and ok(self.native(r[0]) if r else None),
            error_handler=lambda e: err and err(e.get_dbus_message() or e.get_dbus_name()), timeout=timeout)

    def write(self, path, iface, data, response, ok, err):
        d = self.dbus
        opts = d.Dictionary({"type": "request" if response else "command"}, signature="sv")
        self.call(path, iface, "WriteValue", [d.Array([d.Byte(b) for b in data], signature="y"), opts], ok, err)

    def set(self, path, iface, name, value):
        d = self.dbus
        v = d.Boolean(value) if isinstance(value, bool) else d.UInt32(value) if isinstance(value, int) else value
        d.Interface(self.bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties").Set(iface, name, v)

    def _objects(self):
        d, btd = self.dbus, self.btd

        class Rejected(d.DBusException):
            _dbus_error_name = "org.bluez.Error.Rejected"

        class Agent(d.service.Object):
            @d.service.method("org.bluez.Agent1", in_signature="", out_signature="")
            def Release(self):
                pass

            @d.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
            def RequestPinCode(self, device):
                btd.agent_no_code(str(device), "RequestPinCode")
                raise Rejected("PIN pairing is not accepted")

            @d.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
            def RequestPasskey(self, device):
                btd.agent_no_code(str(device), "RequestPasskey")
                raise Rejected("passkey entry is not accepted")

            @d.service.method("org.bluez.Agent1", in_signature="ouq", out_signature="")
            def DisplayPasskey(self, device, passkey, entered):
                pass

            @d.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
            def DisplayPinCode(self, device, pincode):
                btd.agent_no_code(str(device), "DisplayPinCode")
                raise Rejected("PIN pairing is not accepted")

            @d.service.method("org.bluez.Agent1", in_signature="ou", out_signature="", async_callbacks=("ok", "err"))
            def RequestConfirmation(self, device, passkey, ok, err):
                btd.agent_confirm(str(device), int(passkey), ok, lambda: err(Rejected("rejected")))

            @d.service.method("org.bluez.Agent1", in_signature="o", out_signature="", async_callbacks=("ok", "err"))
            def RequestAuthorization(self, device, ok, err):
                btd.agent_authorize(str(device), None, ok, lambda: err(Rejected("rejected")))

            @d.service.method("org.bluez.Agent1", in_signature="os", out_signature="", async_callbacks=("ok", "err"))
            def AuthorizeService(self, device, uuid, ok, err):
                btd.agent_authorize(str(device), str(uuid), ok, lambda: err(Rejected("rejected")))

            @d.service.method("org.bluez.Agent1", in_signature="", out_signature="")
            def Cancel(self):
                btd.agent_cancel()

        class Profile(d.service.Object):
            @d.service.method("org.bluez.Profile1", in_signature="", out_signature="")
            def Release(self):
                pass

            @d.service.method("org.bluez.Profile1", in_signature="oha{sv}", out_signature="")
            def NewConnection(self, device, fd, props):
                btd.console_new(str(device), fd.take())

            @d.service.method("org.bluez.Profile1", in_signature="o", out_signature="")
            def RequestDisconnection(self, device):
                btd.console_drop(str(device))

        self._agent, self._profile = Agent(self.bus, self.AGENT), Profile(self.bus, self.PROFILE)

    def agent(self):
        m = self.dbus.Interface(self.bus.get_object("org.bluez", "/org/bluez"), "org.bluez.AgentManager1")
        try:
            m.RegisterAgent(self.AGENT, "DisplayYesNo")
        except self.dbus.DBusException as e:
            if "AlreadyExists" not in e.get_dbus_name():
                raise
        m.RequestDefaultAgent(self.AGENT)

    def profile(self, on):
        """The SPP console profile registered (on) or not. True when that worked."""
        d = self.dbus
        m = d.Interface(self.bus.get_object("org.bluez", "/org/bluez"), "org.bluez.ProfileManager1")
        try:
            if on:
                m.RegisterProfile(self.PROFILE, UUID_SPP, d.Dictionary({
                    "Name": "cp0 console", "Role": "server", "Channel": d.UInt16(1), "AutoConnect": False,
                    "RequireAuthentication": True, "RequireAuthorization": True}, signature="sv"))
            else:
                m.UnregisterProfile(self.PROFILE)
            return True
        except d.DBusException as e:
            self.btd.log("Serial console profile: %s" % (e.get_dbus_message() or e.get_dbus_name()))
            return not on


def main():
    loop, bus = GLoop(), Bluez()
    btd = Btd(bus, loop)
    bus.attach(btd)
    os.makedirs(os.path.dirname(SOCK), exist_ok=True)
    uids = {0}
    try:
        uids.add(pwd.getpwnam("jbweb").pw_uid)
    except KeyError:
        pass
    Server(btd, loop, SOCK, uids)
    signal.signal(signal.SIGTERM, lambda *_a: (btd.settings["pan"] and btd.pan_up and btd.pan_stop(), os._exit(0)))
    btd.start()
    loop.run()


if __name__ == "__main__":
    main()

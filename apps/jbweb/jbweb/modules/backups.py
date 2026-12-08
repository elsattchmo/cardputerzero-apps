"""Backup server for Cambium PTP 820 radios (and other gear that pushes config backups to a file server).

Account jbbackup (made by the package; Debian's own "backup" user is something else), home /srv/backups:
  SFTP  always, on port 2222: jumpbox's cp0-sftp.service, an sshd for jbbackup only (jumpbox >= 0.3.6). The main sshd
        on 22 also takes it through a Match block (/etc/ssh/sshd_config.d/50-jbweb-backup.conf): chrooted to
        /srv/backups, landing in /files, SFTP only, with a password; the page offers 22 only as the hotspot/Tailscale
        alternative.
  FTP   on demand: jbweb-ftp.service (packaging/jbweb-ftp, user jbbackup, same folder), started and stopped by the root
        helper (ftp-start, ftp-start-ts with Tailscale allowed, ftp-stop), reachable only from the eth0, VLAN and
        hotspot subnets, and turned off here after ftp_minutes.
There is no default password: both refuse until one is set here. The password goes to the root helper in a 0600
request file (/run/jbweb/backup-pass, never an argument); the helper runs chpasswd for jbbackup only and writes the FTP
server's scrypt copy, /etc/jbweb-ftp.hash, whose existence is "password set". The files (/srv/backups/files, setgid
group jbbackup, which jbweb is in) are also the Files page's Backups place, which the page uses for download, rename
and delete. jumpboxd's firewall guard opens FTP only while it runs here ("fw open ftp <min>" / "fw close ftp", best
effort: a refusal is logged and shown, the FTP server's own address filter still holds).
"""
import asyncio
import json
import logging
import os
import re
import subprocess
import threading
import time

from . import ActionError, Module, Setting
from .. import fileops, fwstatus
from ..auth import client_ip
from ..http import Response

log = logging.getLogger("jbweb.backups")
ROOT, HASH, FTP_LOG = "/srv/backups/files", "/etc/jbweb-ftp.hash", "/var/log/jbweb-backup/ftp.log"
USER, SFTP_PORT, FTP_PORT, PASV = "jbbackup", 2222, 21, "50000-50009"
SFTP_ALT = 22   # the main sshd also takes jbbackup (Match block); tell radios only from the hotspot or Tailscale
SYSTEMCTL = "/usr/bin/systemctl"
GEAR = re.compile(r"eth0(\.([0-9]{1,4}))?|ap0")
PW_RE = re.compile(r"[ -~]{8,64}")   # printable ASCII: what radios' forms take, and one chpasswd line


def candidates(text):
    """`ip -j -4 addr` -> the gear-side addresses: [{ifname, addr, net, kind (eth|vlan|hotspot), vlan}]."""
    try:
        ifs = json.loads(text)
    except ValueError:
        return []
    out = []
    for i in ifs if isinstance(ifs, list) else []:
        m = GEAR.fullmatch(str(i.get("ifname", "")))
        if not m:
            continue
        for a in i.get("addr_info", []):
            if a.get("family") != "inet" or not isinstance(a.get("prefixlen"), int):
                continue
            kind = "hotspot" if i["ifname"] == "ap0" else "vlan" if m.group(1) else "eth"
            out.append({"ifname": i["ifname"], "addr": a.get("local"), "prefix": a["prefixlen"], "kind": kind,
                        "vlan": int(m.group(2)) if m.group(2) else None})
    return out


def tail(path, n=20):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return lines[-n:]


class Backups(Module):
    id, title, heavy = "backups", "Backup server", False
    settings = {"ftp_minutes": Setting("int", 30, 5, 240, label="Turn FTP off after (min)"),
                "ftp_tailscale": Setting("bool", False, label="Allow FTP over Tailscale"),
                "site": Setting("str", "site", label="Site name, for suggested file names")}
    tick_s, minute = 30.0, 60.0   # tests shorten them

    def __init__(self, root=ROOT, hash_path=HASH, ftp_log=FTP_LOG, root_verb=None, addrs=None, active=None,
                 clock=time.monotonic, req=None):
        super().__init__()
        self.root, self.hash, self.ftp_log, self.root_verb, self.clock, self.req = root, hash_path, ftp_log, root_verb, clock, req
        self.addrs = addrs or (lambda: subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True,
                                                      text=True, timeout=5).stdout)
        self.active = active or (lambda: subprocess.run([SYSTEMCTL, "is-active", "--quiet", "jbweb-ftp.service"],
                                                        timeout=10).returncode == 0)
        self.until = None              # FTP on: when it turns off (clock)
        self.lock = threading.Lock()   # one helper run at a time

    def start(self, hub):
        super().start(hub)
        if self.root_verb is None:
            self.root_verb = lambda verb: hub.app.system._root_verb(verb)
        if self.req is None:
            self.req = os.path.join(hub.app.cfg.run, "backup-pass")
        hub.every(lambda: self.tick_s, self.tick, always=True)

    def stop(self):
        if self.until is not None:   # nothing serves without jbweb's auto-off watching it
            threading.Thread(target=lambda: self._ftp_off("Backup server turned off")).start()

    def _helper(self, verb):
        with self.lock:
            return self.root_verb(verb)

    # ---- FTP on demand ----
    def tick(self):
        on, now = self.active(), self.clock()
        if not on:
            if self.until is not None:
                self.hub.log("backups", "FTP stopped")
                self._fw("fw close ftp", "close FTP")
            self.until = None
        elif self.until is None:   # running with no record (a jbweb restart): its clock starts now
            self.until = now + self.get_settings()["ftp_minutes"] * self.minute
        elif now >= self.until:
            self._ftp_off("off after %d min" % self.get_settings()["ftp_minutes"])

    def _ftp_off(self, why):
        code, out = self._helper("ftp-stop")
        if code == 0:
            self.until = None
            self.hub.log("backups", "FTP off: " + why)
            return code, out, self._fw("fw close ftp", "close FTP")
        return code, out, None

    def _fw(self, line, what):
        """The guard follows FTP: None, or why it didn't (logged)."""
        err = fwstatus.cmd(self.hub.ctl, line, what)
        if err:
            self.hub.log("backups", err[0].upper() + err[1:])
        return err

    def settings_saved(self, keys):
        if "ftp_tailscale" in keys:
            self._fw("fw allow-ftp-tailscale %d" % self.get_settings()["ftp_tailscale"], "change FTP over Tailscale")

    def actions(self):
        return {"ftp_start": self.ftp_start, "ftp_stop": self.ftp_stop}

    def ftp_start(self, body):
        if not os.path.exists(self.hash):
            raise ActionError(409, "Set a backup password first")
        s = self.get_settings()
        code, out = self._helper("ftp-start-ts" if s["ftp_tailscale"] else "ftp-start")
        if code != 0:
            raise ActionError(409 if code == 3 else 502, out.strip() or "FTP did not start")
        self.until = self.clock() + s["ftp_minutes"] * self.minute
        self.hub.log("backups", "FTP on for %d min: %s" % (s["ftp_minutes"], out.strip()))
        err = self._fw("fw open ftp %d" % s["ftp_minutes"], "open FTP")
        return dict({"ok": True, "out": out.strip()}, **({"fw_err": "FTP is on, but " + err} if err else {}))

    def ftp_stop(self, body):
        code, out, err = self._ftp_off("stopped from the page")
        if code != 0:
            raise ActionError(502, out.strip() or "FTP did not stop")
        return dict({"ok": True}, **({"fw_err": "FTP is off, but " + err} if err else {}))

    # ---- the page ----
    def files(self):
        try:
            ents = fileops.do(self.root, False, "list", {"path": ""})[0]["entries"]
        except fileops.OpError as e:
            return None, e.text
        ents = sorted((e for e in ents if not e["dir"]), key=lambda e: -e["mtime"])[:50]
        return [{"name": e["name"], "size": e["size"], "mtime": e["mtime"]} for e in ents], None

    def status(self):
        s, now = self.get_settings(), self.clock()
        files, err = self.files()
        try:
            addrs = candidates(self.addrs())
        except (OSError, subprocess.SubprocessError):
            addrs = []
        return {"password_set": os.path.exists(self.hash), "user": USER, "path": "/", "sftp_port": SFTP_PORT, "sftp_alt_port": SFTP_ALT,
                "ftp": {"on": self.until is not None, "left_s": max(0, int(self.until - now)) if self.until is not None else None,
                        "port": FTP_PORT, "pasv": PASV, "tailscale": s["ftp_tailscale"], "minutes": s["ftp_minutes"]},
                "addresses": addrs, "site": s["site"], "suggest": "%s-%s.cfg" % (s["site"], time.strftime("%Y%m%d")),
                "files": files or [], "files_err": err, "activity": tail(self.ftp_log)}

    def routes(self):
        return [("POST", "password", self._password)]

    async def _password(self, req):
        """Outside actions() so the body (the password) never reaches the action log."""
        if not self.hub.app.is_elevated(req):
            return Response.json({"err": "Enter the web password again first"}, 403)
        try:
            pw = json.loads(req.body).get("pw")
        except (ValueError, AttributeError):
            pw = None
        if not isinstance(pw, str) or not PW_RE.fullmatch(pw):
            return Response.json({"err": "Password must be 8-64 printable ASCII characters"}, 400)
        code, out = await asyncio.get_running_loop().run_in_executor(None, self._set_password, pw)
        self.hub.store.log("action", "web", client_ip(req), "backups/password: %s" % ("ok" if code == 0 else "exit %d" % code))
        if code != 0:
            return Response.json({"err": out.strip() or "the root helper failed"}, 409 if code == 3 else 502)
        self.hub.log("backups", "backup password changed (SFTP and FTP)")
        return Response.json({"ok": True})

    def _set_password(self, pw):
        """The request file (0600, jbweb's) for the helper's backup-passwd, which removes it; never left behind."""
        try:
            try:
                os.unlink(self.req)
            except FileNotFoundError:
                pass
            fd = os.open(self.req, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(pw)
            return self._helper("backup-passwd")
        finally:
            try:
                os.unlink(self.req)
            except FileNotFoundError:
                pass


MODULE = Backups

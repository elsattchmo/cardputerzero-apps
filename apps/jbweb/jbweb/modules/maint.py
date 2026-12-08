"""Maintenance module: config backup/restore through jumpboxd's ctl, the opt-in .deb update, and app updates from
GitHub releases (jbweb/updates.py).

jbweb never installs anything itself: it stores the upload and asks systemd to start jbweb-update@<name>.service
(root, packaging/jbweb-update), which re-validates the file. The name is limited to [a-z0-9._-], so unit-name
escaping is never needed.

App updates: a daily check (and Check now) reads the releases and keeps the offers in memory. Install on tap re-plans
from those releases, downloads each deb of the offer (a base and its add-on) into the upload dir, checks its sha256
against the release's SHA256SUMS and its Package/Version with dpkg-deb, then starts the helper on set-<id> (a list of
the debs). The add-ons token lives in <state>/github-token (0600) and is read only to build the GitHub client: it is
never in the status, a log line, the store or an error text."""
import asyncio
import base64
import binascii
import hashlib
import logging
import os
import random
import re
import secrets
import subprocess
import time

from ..ctl import CtlDown
from ..http import HTTPError, Response
from . import DOWN, ActionError, BadReply, Module

MAX_CFG = 64 * 1024        # jumpboxd's IMPORT_MAX
RAW_CHUNK = 300            # raw bytes per `import chunk` (400 base64 characters)
MAX_DEB = 8 * 1024 * 1024
PIECE = 64 * 1024
NAME = re.compile(r"[a-z0-9._-]+\.deb")
EXPORT = re.compile(r"total=([0-9]{1,9}) data=([A-Za-z0-9+/=]*)")
HINT = "Turn JumpBox off first, then restore"
LOG_LINES = 100
STALE = 35 * 60  # TimeoutStartSec is 30 min
ADDONS_REPO = "elsattchmo/cardputerzero-addons"   # the add-ons' releases (used only with a token; a setting)
TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,255}")      # a GitHub token's characters: nothing that could break a header
DAY = 24 * 3600
FIRST = (5 * 60, 60 * 60)   # the first daily check: a random time this long after start
CHECK_GAP = 60              # Check now: at most once a minute
REPO = re.compile(r"([A-Za-z0-9._-]{1,100})/([A-Za-z0-9._-]{1,100})", re.ASCII)
SOURCE_CHANGED = "check for updates first (add-on source changed)"   # an offer's note
REPO_KEY = "mod.maint.s.addons_repo"   # the store key it had as a module setting: a value stored then is kept
log = logging.getLogger("jbweb.maint")


def _u():
    """jbweb.updates, imported on first use: it loads urllib.request (about 2 MB), which startup never needs."""
    from .. import updates
    return updates


async def _u_async():
    """_u() for the loop thread: the first import (reading files) happens in the executor."""
    return await asyncio.get_running_loop().run_in_executor(None, _u)


def valid_repo(v):
    """owner/name of [A-Za-z0-9._-], neither part . or .. (updates.valid_repo, without importing it)."""
    m = REPO.fullmatch(v) if isinstance(v, str) else None
    return bool(m) and not {m.group(1), m.group(2)} & {".", ".."}


def _arch():
    r = subprocess.run(["/usr/bin/dpkg", "--print-architecture"], capture_output=True, text=True, timeout=10)
    return r.stdout.strip() if r.returncode == 0 else None


def _deb_fields(path):
    """(Package, Version) from the deb's control file, or None."""
    try:
        r = subprocess.run(["/usr/bin/dpkg-deb", "-f", path, "Package", "Version"], capture_output=True, text=True,
                           timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode:
        return None
    f = {}
    for line in r.stdout.splitlines():
        k, _, v = line.partition(":")
        f[k.strip()] = v.strip()
    return (f["Package"], f["Version"]) if "Package" in f and "Version" in f else None


def valid_name(n):
    return bool(n) and len(n) <= 100 and not n.startswith(".") and NAME.fullmatch(n) is not None


def _err(status, msg, **extra):
    return Response.json(dict(extra, err=msg), status)


class Maint(Module):
    id, title = "maint", "Maintenance"
    quiet = ("backup",)
    # update_enabled is not a generic Setting: turning it on needs the password again (route update_enabled)
    # addons_repo (where add-on debs come from, installed as root) is not a generic Setting either: changing it needs
    # the password again (route update_source)

    def __init__(self, upload_dir=None, log_path="/var/log/jbweb-update.log", run=subprocess.run, deadline=600, probe=None,
                 opener=None, arch=None, installed=None, deb_fields=None, net=None):
        """opener: urllib opener for the GitHub client (tests: a fake); arch, installed, deb_fields(path), net:
        dpkg --print-architecture, updates.installed, (Package, Version) of a deb, and whether cp0 has internet."""
        super().__init__()
        self.upload_dir, self.log_path, self.run, self.deadline = upload_dir, log_path, run, deadline
        self.probe = probe  # tests: callable returning the list-units text
        self.opener, self.arch_fn, self.installed = opener, arch or _arch, installed or (lambda: _u().installed())
        self.deb_fields, self.net = deb_fields or _deb_fields, net or self._net
        self.arch = None
        self.uploading = False
        self.lock = asyncio.Lock()  # one backup or restore at a time: jumpboxd has one export snapshot, one import buffer
        self.paths = []
        # app updates: the last check's result (offers without URLs) and its releases, for the re-plan at install
        self.upd = {"state": None, "error": None, "reset": None, "checked_at": None, "offers": []}
        self.cache = None
        self.checking, self.last_check = False, None
        self.check_lock = asyncio.Lock()
        self.next_at, self.daily, self.recheck = None, None, None   # next_at: monotonic time of the next daily check
        self.reap_every, self.reap_window = 5, STALE   # s: how often, and how long, a set's leftovers are watched
        self.tasks = set()
        self.bad_token = False   # an unusable token file was reported (once)

    def start(self, hub):
        super().start(hub)
        state = hub.app.cfg.state
        self.upload_dir = self.upload_dir or os.path.join(state, "upload")
        self.token_path = os.path.join(state, "github-token")
        # at startup nothing is in flight: drop temp files and any package or set a killed update left behind; but when
        # an update unit runs (the module re-enabled mid-install), its fresh files stay
        try:
            names = os.listdir(self.upload_dir)
        except OSError:
            names = []
        old = [f for f in names if f.endswith(".deb") or (f.startswith("set-") and f.endswith(".list"))]
        keep = set()
        if old and self.running_units():
            keep = {f for f in old if self._fresh(f)}
        _unlink(os.path.join(self.upload_dir, f) for f in names
                if f not in keep and (f.startswith(".up-") or f in old))
        for method, name, fn, kw in (("GET", "backup", self.backup, {}),
                                     ("POST", "restore", self.restore, {"max_body": MAX_CFG}),
                                     ("POST", "update_enabled", self.set_enabled, {}),
                                     ("POST", "update", self.update, {"stream": True, "max_body": MAX_DEB}),
                                     ("POST", "update_check", self.update_check, {}),
                                     ("POST", "update_token", self.update_token, {}),
                                     ("POST", "update_install", self.update_install, {}),
                                     ("POST", "update_source", self.update_source, {})):
            self.paths.append("/api/m/maint/" + name)
            hub.app.route(method, self.paths[-1], fn, **kw)
        self.next_at = time.monotonic() + random.uniform(*FIRST)
        self.daily = hub.every(self.daily_wait, self.daily_check, always=True)   # reads only: whatever update_enabled is

    def stop(self):
        for p in self.paths:
            self.hub.app.routes.pop(p, None)
        self.paths = []
        for t in list(self.tasks):
            t.cancel()

    def _task(self, coro):
        t = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    def status(self):
        try:
            with open(self.log_path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 16384))
                log = "\n".join(f.read().decode("utf-8", "replace").splitlines()[-LOG_LINES:])
        except OSError:
            log = ""
        return {"update_enabled": self.update_enabled(), "log": log, "updates": self.updates_status()}

    def update_enabled(self):
        return self.hub.store.get("mod.maint.s.update_enabled", False) is True

    def set_enabled(self, req):
        on = req.json().get("on") if isinstance(req.json(), dict) else None
        if not isinstance(on, bool):
            return _err(400, "expected true or false")
        if on and not self.hub.app.is_elevated(req):
            return _err(403, "Enter the web password again first.")
        self.hub.store.set("mod.maint.s.update_enabled", on)
        self.hub.log("action", "update %s" % ("allowed" if on else "off"))
        return Response.json({"ok": True})

    async def _guard(self, fn, *a):
        """fn in a thread, with the module framework's error mapping (409 ERR, 503 down, 502 bad reply)."""
        try:
            return await asyncio.get_running_loop().run_in_executor(None, fn, *a)
        except ActionError as e:
            return _err(e.status, e.err, **e.extra)
        except CtlDown:
            return _err(503, DOWN)
        except BadReply:
            return _err(502, "bad reply from jumpboxd")
        except ValueError as e:
            return _err(400, str(e))

    # ---- backup / restore ----
    def _backup(self):
        out, total, off = b"", None, 0
        while total is None or off < total:
            m = EXPORT.fullmatch(self.ctl("export %d" % off))
            if not m:
                raise BadReply()
            try:
                chunk = base64.b64decode(m[2], validate=True)
            except binascii.Error:
                raise BadReply()
            t = int(m[1])
            if t > MAX_CFG or total not in (None, t) or (not chunk and off < t):
                raise BadReply()
            total, out, off = t, out + chunk, off + len(chunk)
        if off != total:
            raise BadReply()
        return Response(200, out, "text/plain; charset=utf-8", [(
            "Content-Disposition", 'attachment; filename="jumpbox-config-%s.txt"' % time.strftime("%Y-%m-%d"))])

    async def _locked(self, fn, *a):
        if self.lock.locked():
            return _err(409, "another backup or restore is running")
        async with self.lock:
            return await self._guard(fn, *a)

    def backup(self, req):
        return self._locked(self._backup)

    def _restore(self, data):
        if not data:
            raise ValueError("empty file")
        try:
            self.ctl("import begin")
            for i in range(0, len(data), RAW_CHUNK):  # on any ERR we stop here: commit is never sent
                self.ctl("import chunk " + base64.b64encode(data[i:i + RAW_CHUNK]).decode())
            self.ctl("import commit")
        except ActionError as e:
            if "turn jumpbox off" in e.err.lower():
                e.extra = dict(e.extra, hint=HINT)
            raise
        return Response.json({"ok": True})

    async def restore(self, req):
        res = await self._locked(self._restore, req.body)
        self.hub.log("action", "restore: " + ("ok" if res.status == 200 else "failed"))
        return res

    # ---- update ----
    def running_units(self):
        """True if systemd has a jbweb-update@ unit starting or running (covers a jbweb restart mid-install)."""
        try:
            if self.probe:
                return bool(self.probe().strip())
            r = self.run(["/usr/bin/systemctl", "list-units", "--no-legend", "--state=activating,active",
                          "jbweb-update@*"], capture_output=True, text=True, timeout=3)
            return bool((r.stdout or "").strip())
        except (OSError, subprocess.SubprocessError):
            return False

    def _fresh(self, f):
        """Younger than the unit's runtime: maybe in use. Older: a leftover from a killed update."""
        try:
            return time.time() - os.stat(os.path.join(self.upload_dir, f)).st_mtime < STALE
        except OSError:
            return False

    def _busy(self):
        if self.running_units():
            return True
        try:
            return any((f.endswith(".deb") or f.endswith(".list")) and self._fresh(f) for f in os.listdir(self.upload_dir))
        except OSError:  # no dir yet
            return False

    async def update(self, req):
        if not self.update_enabled():
            return _err(403, "App update is off. Turn it on on the Maintenance page first.")
        if not self.hub.app.is_elevated(req):
            return _err(403, "Enter the web password again first (needed within 5 minutes before an update).")
        name = req.headers.get("x-jbw-filename", "")
        if not valid_name(name):
            return _err(400, "bad file name: use lowercase letters, digits, . _ - and end in .deb")
        cl = req.headers.get("content-length", "")
        if "transfer-encoding" in req.headers or not (cl.isascii() and cl.isdigit()):
            return _err(411, "Content-Length required")
        n = int(cl)
        if n > MAX_DEB:
            return _err(413, "file too big (8 MB max)")
        if n < 8:
            return _err(400, "not a .deb file")
        if self.uploading:  # claimed before any await, so two requests cannot both pass
            return _err(409, "an update is already running")
        self.uploading = True
        try:
            if await asyncio.get_running_loop().run_in_executor(None, self._busy):
                return _err(409, "an update is already running")
            return await self._store(req, name, n) or await self._start(name)
        finally:
            self.uploading = False

    async def _store(self, req, name, n):
        """Stream the body to a 0600 temp file, then rename. None when stored, else the error Response."""
        os.makedirs(self.upload_dir, mode=0o700, exist_ok=True)
        end = asyncio.get_running_loop().time() + self.deadline
        tmp, fd, left, first = os.path.join(self.upload_dir, ".up-" + secrets.token_hex(8)), None, n, True
        try:
            while left:
                try:  # per-piece timeout, and one deadline for the whole body
                    wait = min(self.hub.app.body_timeout, end - asyncio.get_running_loop().time())
                    if wait <= 0:
                        raise asyncio.TimeoutError()
                    piece = await asyncio.wait_for(req.reader.readexactly(min(left, PIECE)), wait)
                except asyncio.TimeoutError:
                    raise HTTPError(408)
                except asyncio.IncompleteReadError:
                    raise HTTPError(400)
                if first:
                    if not piece.startswith(b"!<arch>\n"):
                        return _err(400, "not a .deb file")
                    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    first = False
                os.write(fd, piece)  # shortcut: blocking write on the loop thread, 64 KB at a time
                left -= len(piece)
            os.close(fd)
            fd = None
            os.replace(tmp, os.path.join(self.upload_dir, name))
            req.body_read = True
            return None
        finally:
            if fd is not None:
                os.close(fd)
            try:
                os.unlink(tmp)  # already gone after a successful rename
            except OSError:
                pass

    async def _start(self, name, files=None, what=""):
        """Start the helper on name (a deb, or set-<id>); on failure delete files (default: the deb)."""
        unit = "jbweb-update@%s.service" % name
        argv = ["/usr/bin/systemctl", "start", "--no-block", unit]
        try:
            ok = (await asyncio.get_running_loop().run_in_executor(
                None, lambda: self.run(argv, capture_output=True, timeout=20))).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            _unlink(files if files is not None else [os.path.join(self.upload_dir, name)])
            return _err(502, "could not start the update service")
        self.hub.log("action", "update started: " + name + what)
        return Response.json({"ok": True, "unit": unit})

    # ---- app updates: check ----
    def addons_repo(self):
        v = self.hub.store.get(REPO_KEY, ADDONS_REPO)
        return v if valid_repo(v) else ADDONS_REPO

    async def update_source(self, req):
        """{repo}: the add-ons repo (owner/name). Elevated: its debs are installed as root."""
        if not self.hub.app.is_elevated(req):
            return _err(403, "Enter the web password again first.")
        body = req.json()
        repo = body.get("repo") if isinstance(body, dict) else None
        if not valid_repo(repo):
            return _err(400, "expected owner/name")
        await asyncio.get_running_loop().run_in_executor(None, self.hub.store.set, REPO_KEY, repo)
        self._source_changed()
        self.hub.log("action", "update source changed: " + repo)
        self._recheck()
        return Response.json({"ok": True, "addons_repo": repo})

    def _token(self):
        try:
            with open(self.token_path) as f:
                t = f.read(1024).strip()
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            t = ""
        if TOKEN.fullmatch(t):
            self.bad_token = False
            return t
        if not self.bad_token:   # never its content
            self.bad_token = True
            log.warning("%s is not usable: ignored (set the token again)", self.token_path)
        return None

    def _github(self, token=None):
        """The client, with the stored token (or the one given) when there is one."""
        return _u().GitHub(token or self._token(), opener=self.opener)

    def _arch(self):
        if self.arch is None:
            try:
                a = self.arch_fn()
            except (OSError, subprocess.SubprocessError):
                a = None
            self.arch = a if isinstance(a, str) and re.fullmatch(r"[a-z0-9-]{1,20}", a) else None
        return self.arch

    def _net(self):
        f = getattr(self.hub.app, "net_state", None)
        try:
            return f().get("internet") if f else None
        except Exception:
            return None

    def updates_status(self):
        """The updates block of the status: no URL, no token."""
        tok = self._token() is not None
        return dict(self.upd, offers=list(self.upd["offers"]), checking=self.checking, addons_repo=self.addons_repo(),
                    token={"set": tok, "expires": self.hub.store.get("mod.maint.token_expires") if tok else None})

    def _result(self, state, error=None, reset=None, tried=True):
        """A failed (or skipped: tried False, checked_at stays) check: the last offers stay, the state says why."""
        self.upd = dict(self.upd, state=state, error=error, reset=reset,
                        checked_at=time.time() if tried else self.upd["checked_at"])

    def _check_now(self):
        """One check (executor thread)."""
        try:
            arch = self._arch()
            if not arch:
                return self._result("error", "could not read the device architecture")
            gh = self._github()
            repo = self.addons_repo() if gh.has_token else None
            offers, public, addons = _u().check(gh, self.installed(), arch, addons_repo=repo)
        except _u().UpdateError as e:
            kind = e.kind if e.kind in ("offline", "rate_limited", "token_rejected") else "error"
            return self._result(kind, str(e), e.reset)
        except Exception as e:   # the type only: a message could hold anything
            log.warning("update check failed: %s", type(e).__name__)
            return self._result("error", "check failed")
        # addons_repo: where these add-on releases came from; _stage installs add-ons only from the source shown
        self.cache = {"public": public, "addons": addons, "addons_repo": repo}
        self.upd = {"state": "ok", "error": None, "reset": None, "checked_at": time.time(),
                    "offers": [{"pkg": o["pkg"], "current": o["current"], "new": o["new"], "changes": o["changes"],
                                "note": o["note"], "pkgs": [i[0] for i in o["items"]]} for o in offers]}
        if repo is not None and repo != self.addons_repo():   # the source changed while this check ran
            self._source_changed()

    def _source_changed(self):
        """The add-ons repo changed: its old releases go, and an offer with an add-on is not installable until a check
        from the new one (offers without an add-on stay)."""
        if self.cache is not None:
            self.cache = dict(self.cache, addons=None, addons_repo=None)
        self.upd = dict(self.upd, offers=[
            dict(o, note=SOURCE_CHANGED, pkgs=[]) if any(p.endswith("-private") for p in o["pkgs"]) else o
            for o in self.upd["offers"]])

    async def _check(self, manual=False):
        async with self.check_lock:
            now = time.monotonic()
            self.next_at, self.checking = now + DAY, True    # any check moves the daily one a day on
            if manual:
                self.last_check = now
            try:
                await asyncio.get_running_loop().run_in_executor(None, self._check_now)
            finally:
                self.checking = False

    async def update_check(self, req):
        if self.check_lock.locked():
            return _err(409, "a check is running")
        if self.last_check is not None and time.monotonic() - self.last_check < CHECK_GAP:
            return _err(429, "checked less than a minute ago, try again in %d s"
                        % max(1, CHECK_GAP - (time.monotonic() - self.last_check)))
        await self._check(manual=True)
        return Response.json({"ok": True, "updates": await asyncio.get_running_loop().run_in_executor(
            None, self.updates_status)})

    def daily_wait(self):
        """The time left until next_at, whenever hub.every asks (after a run, or on a reschedule): a reschedule never
        pushes the check back. Divided by the battery saver's multiplier, which hub.every applies to it."""
        left = max(0.05, self.next_at - time.monotonic())
        return left / max(1e-6, float(getattr(self.hub.app, "interval_mult", 1) or 1))

    async def daily_check(self):
        """hub.every's job: a check once next_at has come (a run before it does nothing); with no internet it is
        skipped until the next day (state offline)."""
        if time.monotonic() < self.next_at or self.check_lock.locked():
            return
        if await asyncio.get_running_loop().run_in_executor(None, self.net) is False:
            self.next_at = time.monotonic() + DAY
            return self._result("offline", "no internet", tried=False)
        await self._check()

    def _recheck(self):
        """After a token or source change or an install: a fresh check, so the offers are current (not when one runs;
        the user's once-a-minute limit is not used)."""
        if not self.check_lock.locked():
            self.recheck = self._task(self._check())

    # ---- app updates: token ----
    def _save_token(self, token, expires):
        d = os.path.dirname(self.token_path)
        tmp, fd = os.path.join(d, ".github-token-" + secrets.token_hex(8)), None
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, (token + "\n").encode())
            os.fsync(fd)
            os.close(fd)
            fd = None
            os.replace(tmp, self.token_path)
        finally:
            if fd is not None:
                os.close(fd)
            _unlink([tmp])
        self.hub.store.set("mod.maint.token_expires", expires)

    def _drop_token(self):
        _unlink([self.token_path])
        self.hub.store.set("mod.maint.token_expires", None)

    async def update_token(self, req):
        """{token}: tested with one GET of the add-ons repo, then stored; {token: null} deletes it."""
        if not self.hub.app.is_elevated(req):
            return _err(403, "Enter the web password again first.")
        body = req.json()
        if not isinstance(body, dict) or "token" not in body:
            return _err(400, "expected a token")
        tok, loop = body["token"], asyncio.get_running_loop()
        upd = await _u_async()
        if tok is None:
            await loop.run_in_executor(None, self._drop_token)
            self.hub.log("action", "update token removed")
            self._recheck()
            return Response.json({"ok": True, "token": await loop.run_in_executor(None, lambda: self.updates_status()["token"])})
        if not isinstance(tok, str) or not TOKEN.fullmatch(tok):
            return _err(400, "that is not a GitHub token")
        repo = self.addons_repo()
        try:
            expires = await loop.run_in_executor(None, lambda: self._github(tok).check_repo(repo))
        except upd.UpdateError as e:
            if e.kind == "token_rejected":
                return _err(400, "token rejected or expired")
            if e.kind == "not_found":
                return _err(400, "%s not found with this token (no access, or no such repo)" % repo)
            return _err(502, str(e))
        try:
            await loop.run_in_executor(None, self._save_token, tok, expires)
        except OSError:
            return _err(500, "could not store the token")
        self.hub.log("action", "update token set")
        self._recheck()
        return Response.json({"ok": True, "token": await loop.run_in_executor(None, lambda: self.updates_status()["token"])})

    # ---- app updates: install ----
    def _stage(self, pkg):
        """Download and check the offer's debs, then write set-<id>.list (executor thread): (set name, its files, the
        items). Raises ActionError; then nothing it wrote is left."""
        gh, cache = self._github(), self.cache
        arch = self._arch()
        inst = self.installed()
        if pkg + "-private" in inst and gh.has_token and cache.get("addons_repo") != self.addons_repo():
            raise ActionError(409, "Check for updates first.")   # the add-on releases held are from another source

        upd = _u()

        def load(release, private):     # GitHub unreachable or rate limited: said so; a missing or odd file: no sums
            try:
                return gh.sums(release, private)
            except upd.UpdateError as e:
                if e.kind in ("offline", "rate_limited"):
                    raise
                return None
        try:
            offers = upd.plan(inst, cache["public"], cache["addons"] if gh.has_token else None, arch or "",
                              load=load)
        except upd.UpdateError as e:
            raise ActionError(502, str(e))
        offer = next((o for o in offers if o["pkg"] == pkg), None)
        if offer is None:
            raise ActionError(404, "no update for %s" % pkg)
        if offer["note"] or not offer["items"]:
            raise ActionError(409, offer["note"] or "not offered")
        os.makedirs(self.upload_dir, mode=0o700, exist_ok=True)
        staged = []
        try:
            for p, ver, asset, url, sha in offer["items"]:
                if not valid_name(asset) or not url:
                    raise ActionError(502, "unexpected file name in the release")
                data = gh.fetch(url, MAX_DEB, deadline=_u().DEADLINE)
                if hashlib.sha256(data).hexdigest() != sha:
                    raise ActionError(502, "checksum mismatch")
                tmp = os.path.join(self.upload_dir, ".up-" + secrets.token_hex(8))
                staged.append(tmp)
                _write(tmp, data)
                # the helper installs with --allow-downgrades: the deb must be exactly what the offer says
                got = self.deb_fields(tmp)
                if got is None:
                    raise ActionError(502, "not a readable .deb")
                if tuple(got) != (p, ver):
                    raise ActionError(502, "%s is not %s %s" % (asset, p, ver))
                dst = os.path.join(self.upload_dir, asset)
                os.replace(tmp, dst)
                staged[-1] = dst
            name = "set-" + secrets.token_hex(8)
            tmp = os.path.join(self.upload_dir, ".up-" + secrets.token_hex(8))
            staged.append(tmp)
            _write(tmp, "".join(i[2] + "\n" for i in offer["items"]).encode())
            dst = os.path.join(self.upload_dir, name + ".list")
            os.replace(tmp, dst)
            staged[-1] = dst
            return name, staged, offer["items"]
        except _u().UpdateError as e:
            _unlink(staged)
            raise ActionError(502, str(e))
        except OSError:
            _unlink(staged)
            raise ActionError(500, "could not store the download")
        except BaseException:
            _unlink(staged)
            raise

    async def update_install(self, req):
        """{pkg}: install the offer for pkg (with its add-on) through the helper."""
        if not self.update_enabled():
            return _err(403, "App update is off. Turn it on on the Maintenance page first.")
        if not self.hub.app.is_elevated(req):
            return _err(403, "Enter the web password again first (needed within 5 minutes before an update).")
        body = req.json()
        pkg = body.get("pkg") if isinstance(body, dict) else None
        if not isinstance(pkg, str) or pkg not in (await _u_async()).APPS:
            return _err(400, "unknown app")
        if self.cache is None:
            return _err(409, "Check for updates first.")
        if self.uploading:
            return _err(409, "an update is already running")
        self.uploading = True
        loop = asyncio.get_running_loop()
        try:
            if await loop.run_in_executor(None, self._busy):
                return _err(409, "an update is already running")
            try:
                name, files, items = await loop.run_in_executor(None, self._stage, pkg)
            except ActionError as e:
                return _err(e.status, e.err)
            res = await self._start(name, files, " (%s)" % ", ".join("%s %s" % (i[0], i[1]) for i in items))
            if res.status == 200:
                self._task(self._reap(files))
            return res
        finally:
            self.uploading = False

    async def _reap(self, files):
        """The helper always deletes the list (its EXIT trap), and the debs too unless it refused the list itself. So
        once the list is gone and no update unit runs, it has finished: delete what is left of this set. At the end of
        the window, with no unit running, delete everything left (the helper never ran); with one, startup cleans."""
        loop = asyncio.get_running_loop()
        lst = [f for f in files if f.endswith(".list")]
        end = loop.time() + self.reap_window
        while True:
            await asyncio.sleep(self.reap_every)
            over, done = loop.time() >= end, not any(os.path.exists(f) for f in lst)
            if (over or done) and not await loop.run_in_executor(None, self.running_units):
                if any(os.path.exists(f) for f in files):
                    _unlink(files)
                    self.hub.log("action", "update: removed the files the helper left")
                if done:     # the helper ran: what is installed changed (or not), so the offers are checked again
                    self._recheck()
                return
            if over:
                return


def _write(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)


def _unlink(paths):
    for p in paths:
        try:
            os.unlink(p)
        except OSError:
            pass


MODULE = Maint

"""Camera photo store: <root>/YYYY-MM-DD/HHMMSS[-tag][-n].jpg, capped, with a free-space floor."""
import os
import re
import secrets
import shutil
import threading
import time

FLOOR = 256 * 1024 * 1024
DAY_RE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
NAME_RE = r"[0-9]{6}(-(snap|tl|motion))?(-[0-9]+)?\.jpg"
TMP = ".tmp-"
_PARTS = re.compile(r"([0-9]{6})(?:-(snap|tl|motion))?(?:-([0-9]+))?\.jpg")


class Photos:
    def __init__(self, root, cap_mb_fn, store, alert, clock=time.time, free_fn=None):
        self.root = root
        self._real = os.path.realpath(root)
        self._cap = cap_mb_fn
        self._store = store
        self._alert = alert
        self._clock = clock
        self._free = free_fn or (lambda p: shutil.disk_usage(p).free)
        self._lock = threading.Lock()
        self._low = False  # inside a low-space episode (already logged)
        os.makedirs(root, mode=0o700, exist_ok=True)

    def save(self, jpeg, tag, job_id):
        if tag not in ("", "snap", "tl", "motion"):
            raise ValueError("bad tag")
        with self._lock:
            if self._free(self.root) < FLOOR:
                self._prune()  # spec call 6: oldest go first (a lowered cap), then one more look
            if self._free(self.root) < FLOOR:
                if not self._low:
                    self._low = True
                    self._store.log("camera", "camera", "camera", "photo not saved: disk space low")
                self._alert("camera.disk", "Camera photo not saved: under 256 MB free")
                return None
            self._low = False
            try:
                rel = self._write(jpeg, tag)
            except OSError as e:
                self._store.log("camera", "camera", "camera", f"photo not saved: {e}")
                return None
            if job_id is not None:
                self._store.log("photo", "camera", "camera", rel, job_id)
            self._prune()
            return rel

    def _write(self, jpeg, tag):
        t = time.localtime(self._clock())
        day = time.strftime("%Y-%m-%d", t)
        ddir = os.path.join(self.root, day)
        if os.path.islink(ddir):
            raise OSError("day directory is a symlink")
        os.makedirs(ddir, mode=0o700, exist_ok=True)
        base = time.strftime("%H%M%S", t) + (f"-{tag}" if tag else "")
        name, n = base + ".jpg", 1
        while os.path.lexists(os.path.join(ddir, name)):
            n += 1
            name = f"{base}-{n}.jpg"
        tmp = os.path.join(ddir, f"{TMP}{os.getpid()}-{threading.get_ident()}-{secrets.token_hex(4)}")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(jpeg)
                f.flush()
                os.fsync(f.fileno())  # power loss must not leave a named, empty photo
            os.replace(tmp, os.path.join(ddir, name))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:
            dfd = os.open(ddir, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass  # best effort
        return f"{day}/{name}"

    def days(self):
        return sorted((d for d in os.listdir(self.root) if re.fullmatch(DAY_RE, d)), reverse=True)

    def _check_day(self, day):
        if not isinstance(day, str) or not re.fullmatch(DAY_RE, day):
            raise ValueError("bad day")

    def list(self, day):
        self._check_day(day)
        ddir = os.path.join(self.root, day)
        if os.path.realpath(ddir) != os.path.join(self._real, day):
            raise ValueError("bad day")
        out = []
        try:
            names = os.listdir(ddir)
        except FileNotFoundError:
            return []
        parts = {n: _PARTS.fullmatch(n) for n in names}
        for name in sorted((n for n in names if parts[n]), reverse=True,
                           key=lambda n: (parts[n].group(1), int(parts[n].group(3) or 1), n)):
            m = parts[name]
            try:
                st = os.lstat(os.path.join(ddir, name))
            except OSError:
                continue
            if not os.path.isfile(os.path.join(ddir, name)) or os.path.islink(os.path.join(ddir, name)):
                continue
            h = m.group(1)
            out.append({"name": name, "tag": m.group(2) or "", "time": f"{h[:2]}:{h[2:4]}:{h[4:]}",
                        "bytes": st.st_size})
        return out

    def path(self, day, name):
        self._check_day(day)
        if not isinstance(name, str) or not re.fullmatch(NAME_RE, name):
            raise ValueError("bad name")
        p = os.path.join(self.root, day, name)
        # realpath must be exactly where we expect: rejects any symlink in day or name
        if os.path.realpath(p) != os.path.join(self._real, day, name):
            raise ValueError("bad path")
        if not os.path.isfile(p):
            raise FileNotFoundError(p)
        return p

    def delete(self, day, name):
        with self._lock:
            p = self.path(day, name)
            os.unlink(p)
            self._rmdir(os.path.dirname(p))

    def prune(self):
        with self._lock:
            self._prune()

    @staticmethod
    def _rmdir(d):
        try:
            os.rmdir(d)  # only succeeds when empty
        except OSError:
            pass

    def _prune(self):
        files, total = [], 0
        for day in self.days():
            ddir = os.path.join(self.root, day)
            if os.path.islink(ddir):
                continue
            try:
                names = os.listdir(ddir)
            except OSError:
                continue
            for name in names:
                m = _PARTS.fullmatch(name)
                p = os.path.join(ddir, name)
                if name.startswith(TMP):  # crash leftover; no live temp exists under the lock
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
                    continue
                if not m or os.path.islink(p):
                    continue
                try:
                    size = os.lstat(p).st_size
                except OSError:
                    continue
                files.append((day, m.group(1), int(m.group(3) or 1), p, size))
                total += size
            self._rmdir(ddir)
        cap = int(self._cap() * 1024 * 1024)
        files.sort()
        for day, _t, _n, p, size in files:
            if total <= cap:
                break
            try:
                os.unlink(p)
            except OSError:
                continue
            total -= size
            self._rmdir(os.path.dirname(p))

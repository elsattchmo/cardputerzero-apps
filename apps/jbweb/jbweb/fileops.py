"""Path-safe file operations inside one root folder, shared by jbweb (its own read-only roots: camera photos, logs)
and the jbweb-files helper (user pi: pi's home and mounted USB drives), so both check paths with the same code.

A path is relative to its root: "/"-separated names, never absolute, never "." or "..", no NUL. After joining, the
realpath must still be the root or inside it, so a symlink that leads out (to /etc, to the SD card's root, to
another root) is refused, as are dangling links. Operations work on the joined (lexical) path, so renaming or deleting
a link inside the root acts on the link, never on what it points at.

do(root, writable, op, args) -> (reply dict, fd or None). Errors are OpError(status, text), status an HTTP code.
"""
import errno
import os
import re
import secrets
import shutil
import stat
import struct

MAX_LIST = 5000
TMP_PREFIX = ".jbw-up-"
TMP_RE = re.compile(r"\.jbw-up-[0-9a-f]{16}")
WRITES = ("mkdir", "delete", "move", "copy", "write", "commit", "abort", "utime")
_ERRNO = {errno.ENOENT: (404, "not found"), errno.ENOTDIR: (409, "not a folder"), errno.EISDIR: (409, "is a folder"),
          errno.EEXIST: (412, "already exists"), errno.ENOTEMPTY: (409, "folder not empty"),
          errno.EACCES: (403, "permission denied"), errno.EPERM: (403, "permission denied"),
          errno.EROFS: (403, "read-only"), errno.ENOSPC: (507, "no space left"), errno.EXDEV: (502, "another drive"),
          errno.ENAMETOOLONG: (400, "name too long"), errno.ELOOP: (403, "symlink"), errno.EINVAL: (400, "invalid")}


class OpError(Exception):
    def __init__(self, status, text):
        super().__init__(text)
        self.status, self.text = status, text


def _oserr(e):
    st, text = _ERRNO.get(e.errno, (500, "failed"))
    return OpError(st, "%s (%s)" % (text, e.strerror) if st == 500 else text)


def parts(rel):
    """The names of a relative path; OpError(400) for anything that could leave the root."""
    if not isinstance(rel, str) or len(rel) > 4096 or "\x00" in rel:
        raise OpError(400, "bad path")
    if rel.startswith("/"):
        raise OpError(400, "absolute paths are not allowed")
    out = [p for p in rel.split("/") if p]
    for p in out:
        if p in (".", ".."):
            raise OpError(400, "'.' and '..' are not allowed")
        if len(p.encode("utf-8", "surrogateescape")) > 255:
            raise OpError(400, "name too long")
    return out


def name_ok(name):
    """A single new file or folder name (upload, new folder, rename)."""
    return isinstance(name, str) and len(parts(name)) == 1 and "/" not in name and not TMP_RE.fullmatch(name)


def resolve(root, rel):
    """The joined path of rel under root, after checking its realpath stays inside the root."""
    real_root = os.path.realpath(root)
    if real_root == "/":
        raise OpError(403, "never the filesystem root")
    path = os.path.join(real_root, *parts(rel))
    real = os.path.realpath(path)
    if real != real_root and not real.startswith(real_root + "/"):
        raise OpError(403, "outside the root (a symlink leads out)")
    return path


def entry(path, name):
    st = os.stat(path)
    d = stat.S_ISDIR(st.st_mode)
    return {"name": name, "dir": d, "size": 0 if d else st.st_size, "mtime": int(st.st_mtime),
            "etag": "%x-%x" % (st.st_mtime_ns, st.st_size)}


def _list(root, rel):
    path = resolve(root, rel)
    real_root = os.path.realpath(root)
    out, more = [], False
    with os.scandir(path) as it:
        for e in it:
            if TMP_RE.fullmatch(e.name):
                continue   # an upload in progress
            if e.is_symlink():   # listed only when it stays inside the root
                r = os.path.realpath(e.path)
                if not (r == real_root or r.startswith(real_root + "/")) or not os.path.exists(r):
                    continue
            if len(out) >= MAX_LIST:
                more = True
                break
            try:
                out.append(entry(e.path, e.name))
            except OSError:
                continue
    out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return {"entries": out, "truncated": more, "free": free(path)}


def free(path):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def _nonroot(rel):
    if not parts(rel):
        raise OpError(403, "not the root folder itself")


def _remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)   # never follows symlinks
    else:
        os.unlink(path)


def _target(root, dst, overwrite):
    """Path for a new dst; its parent must be a folder. Returns (path, existed)."""
    _nonroot(dst)
    path = resolve(root, dst)
    if not os.path.isdir(os.path.dirname(path)):
        raise OpError(409, "the folder it goes in does not exist")
    existed = os.path.lexists(path)
    if existed and not overwrite:
        raise OpError(412, "already exists")
    return path, existed


def _move(root, src, dst, overwrite, copy=False):
    _nonroot(src)
    s = resolve(root, src)
    if not os.path.lexists(s):
        raise OpError(404, "not found")
    d, existed = _target(root, dst, overwrite)
    if d == s or d.startswith(s + "/"):
        raise OpError(403, "can't put a folder inside itself")
    if existed:
        _remove(d)
    if not copy:
        os.rename(s, d)
    elif os.path.isdir(s) and not os.path.islink(s):
        shutil.copytree(s, d, symlinks=True, copy_function=shutil.copyfile)   # copyfile: FAT has no modes to copy
    else:
        shutil.copyfile(s, d, follow_symlinks=False)
    return {"created": not existed}


def _open_read(root, rel):
    path = os.path.realpath(resolve(root, rel))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise OpError(409, "not a file")
    return {"size": st.st_size, "mtime": int(st.st_mtime), "etag": "%x-%x" % (st.st_mtime_ns, st.st_size)}, fd


def _open_write(root, rel, overwrite):
    """A new temp file beside rel, open for writing; commit() renames it into place."""
    path, existed = _target(root, rel, overwrite)
    if existed and os.path.isdir(path):
        raise OpError(409, "a folder has that name")
    tmp = os.path.join(os.path.dirname(path), TMP_PREFIX + secrets.token_hex(8))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    parent = "/".join(parts(rel)[:-1])
    return {"tmp": (parent + "/" if parent else "") + os.path.basename(tmp), "existed": existed}, fd


def _tmp(root, tmp):
    if not TMP_RE.fullmatch(parts(tmp)[-1] if parts(tmp) else ""):
        raise OpError(400, "not an upload")
    return resolve(root, tmp)


def _commit(root, tmp, rel, overwrite):
    t = _tmp(root, tmp)
    path, existed = _target(root, rel, overwrite)
    if existed and os.path.isdir(path):
        raise OpError(409, "a folder has that name")
    os.replace(t, path)
    return {"created": not existed}


def do(root, writable, op, a):
    """Run one operation; (reply, fd or None). writable False refuses every change (403)."""
    if op in WRITES and not writable:
        raise OpError(403, "read-only")
    try:
        if op == "list":
            return _list(root, a.get("path", "")), None
        if op == "stat":
            path = resolve(root, a.get("path", ""))
            return entry(path, os.path.basename(path)), None
        if op == "read":
            return _open_read(root, a.get("path", ""))
        if op == "mkdir":
            path, _ = _target(root, a.get("path", ""), False)
            os.mkdir(path, 0o755)
            return {"ok": True}, None
        if op == "delete":
            _nonroot(a.get("path", ""))
            path = resolve(root, a["path"])
            if not os.path.lexists(path):
                raise OpError(404, "not found")
            _remove(path)
            return {"ok": True}, None
        if op in ("move", "copy"):
            return _move(root, a.get("path", ""), a.get("to", ""), bool(a.get("overwrite")), op == "copy"), None
        if op == "write":
            return _open_write(root, a.get("path", ""), bool(a.get("overwrite")))
        if op == "commit":
            return _commit(root, a.get("tmp", ""), a.get("path", ""), bool(a.get("overwrite"))), None
        if op == "abort":
            try:
                os.unlink(_tmp(root, a.get("tmp", "")))
            except FileNotFoundError:
                pass
            return {"ok": True}, None
        if op == "utime":
            _nonroot(a.get("path", ""))
            t = a.get("mtime")
            if not isinstance(t, (int, float)) or isinstance(t, bool):
                raise OpError(400, "bad time")
            os.utime(resolve(root, a["path"]), (t, t))
            return {"ok": True}, None
        if op == "free":
            return {"free": free(resolve(root, ""))}, None
    except OSError as e:
        raise _oserr(e)
    except (KeyError, TypeError):
        raise OpError(400, "bad request")
    raise OpError(400, "unknown operation")


# ---- USB mounts (jbweb and the helper read the same mount table) ----
def unescape(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def mounts(mountinfo="/proc/self/mountinfo"):
    """{"/dev/sda1": (mountpoint, ro)} from a mountinfo file."""
    out = {}
    try:
        with open(mountinfo) as f:
            for line in f:
                a, _, b = line.partition(" - ")
                f1, f2 = a.split(), b.split()
                if len(f1) >= 6 and len(f2) >= 2:
                    out[unescape(f2[1])] = (unescape(f1[4]), "ro" in f1[5].split(","))
    except OSError:
        pass
    return out


def usb_mount(dev, media="/media/jbweb", mountinfo="/proc/self/mountinfo"):
    """(mountpoint, ro) of /dev/<dev> when it is mounted under media, else None."""
    m = mounts(mountinfo).get("/dev/" + dev)
    if m and os.path.dirname(m[0]) == media:
        return m
    return None


# ---- thumbnails ----
def exif_thumb(head):
    """The EXIF thumbnail (a small JPEG) inside the first bytes of a JPEG, or None. No image decoder needed."""
    if head[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 4 <= len(head) and head[i] == 0xFF:
        marker, n = head[i + 1], struct.unpack(">H", head[i + 2:i + 4])[0]
        if marker == 0xE1 and head[i + 4:i + 10] == b"Exif\x00\x00":
            return _ifd1_thumb(head[i + 10:i + 2 + n])
        if marker == 0xDA:   # image data: no more headers
            return None
        i += 2 + n
    return None


def _ifd1_thumb(t):
    e = {b"II": "<", b"MM": ">"}.get(t[:2])
    if not e:
        return None
    u16 = lambda o: struct.unpack(e + "H", t[o:o + 2])[0]
    u32 = lambda o: struct.unpack(e + "I", t[o:o + 4])[0]
    try:
        ifd0 = u32(4)
        ifd1 = u32(ifd0 + 2 + 12 * u16(ifd0))
        if not ifd1:
            return None
        start = length = None
        for k in range(u16(ifd1)):
            at = ifd1 + 2 + 12 * k
            if u16(at) == 0x201:
                start = u32(at + 8)
            elif u16(at) == 0x202:
                length = u32(at + 8)
    except struct.error:
        return None
    if start and length and start + length <= len(t) and t[start:start + 2] == b"\xff\xd8":
        return t[start:start + length]
    return None

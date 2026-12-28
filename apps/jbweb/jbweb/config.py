"""Paths and password hashing (scrypt n=2**14 r=8 p=1, 16-byte salt)."""
import hashlib
import hmac
import os
import secrets

PORT = 8780
TLS_PORT = 8443
SHORT_PORT = 80   # the same http pages on the hotspot and phone links, so http://cp0.local needs no port


class Config:
    def __init__(self, state="/var/lib/jbweb", etc="/etc/jbweb", run="/run/jbweb",
                 jumpbox_ctl="/run/jumpbox/ctl", port=PORT, tls_port=None, short_port=None):
        self.state, self.etc, self.run, self.jumpbox_ctl = state, etc, run, jumpbox_ctl
        self.short_port = short_port   # None: not bound (tests); the CLI passes SHORT_PORT
        self.port, self.tls_port = port, tls_port  # tls_port None: no https (tests); the CLI passes TLS_PORT

    @property
    def db_path(self):
        return os.path.join(self.state, "jbweb.db")

    @property
    def password_path(self):
        return os.path.join(self.etc, "password")


MAX_PASSWORD = 128


def hash_password(pw):
    if len(pw) > MAX_PASSWORD:
        raise ValueError("password too long")
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$%s$%s" % (salt.hex(), h.hex())


def check_password(pw, stored):
    try:
        _, salt, h = stored.strip().split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(got, bytes.fromhex(h))
    except ValueError:
        return False


def write_password(path, stored):
    """Atomically replace path with `stored` (0600), never following a symlink at path."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, ".password.%s.tmp" % secrets.token_hex(6))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            if os.geteuid() == 0:  # the jbweb service user must be able to read it
                st = os.stat(d)
                os.fchown(f.fileno(), st.st_uid, st.st_gid)
            f.write(stored + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

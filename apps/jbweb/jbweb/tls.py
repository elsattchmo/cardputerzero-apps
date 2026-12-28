"""The hotspot's https certificate: self-signed and a CA (so a phone can trust it), made with the device's openssl."""
import json
import os
import secrets
import socket
import subprocess
import time

OPENSSL = "/usr/bin/openssl"
DAYS = 825              # iOS rejects server certificates valid for longer
RENEW = 30 * 86400      # make a new one when less than this is left
DEFAULT_GATEWAY = "10.77.0.1"
VERSION = 2             # bump when the certificate's contents change: older ones are made anew (2: name constraints)


def san_for(gateway, host):
    return "IP:%s,IP:127.0.0.1,DNS:%s,DNS:%s.local" % (gateway, host, host)


def constraints_for(gateway, host):
    """The CA may vouch only for this JumpBox's own names, on phones that honour name constraints."""
    return ("critical,permitted;IP:%s/255.255.255.255,permitted;IP:127.0.0.1/255.255.255.255,"
            "permitted;DNS:%s,permitted;DNS:%s.local" % (gateway, host, host))


def _files(etc):
    return tuple(os.path.join(etc, n) for n in ("tls.crt", "tls.key", "tls.json"))


def _meta(etc):
    """What the current certificate was made for ({san, gateway, expires}), or None if any file is missing or bad."""
    crt, key, meta = _files(etc)
    try:
        with open(crt) as f:
            ok = "-----BEGIN CERTIFICATE-----" in f.read()
        with open(key) as f:
            ok = ok and "PRIVATE KEY-----" in f.read()
        with open(meta) as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    return m if ok and isinstance(m, dict) and isinstance(m.get("expires"), (int, float)) else None


def ensure(etc, gateway=None, host=None, openssl=OPENSSL, now=time.time):
    """(crt, key) paths of a certificate for this gateway, made anew when missing or unreadable, under 30 days
    from expiry, or naming another gateway/host. gateway None (hotspot down) keeps the current one's.
    Raises OSError or subprocess.SubprocessError."""
    crt, key, meta = _files(etc)
    m = _meta(etc)
    host = host or (m and m.get("host")) or socket.gethostname()   # None (jumpboxd not up yet): the certificate stays
    gw = gateway or (m and m.get("gateway")) or DEFAULT_GATEWAY
    san = san_for(gw, host)
    if m and m.get("v") == VERSION and m.get("san") == san and m["expires"] - now() > RENEW:
        return crt, key
    tag = secrets.token_hex(6)
    tk, tc = os.path.join(etc, ".tls.key.%s.tmp" % tag), os.path.join(etc, ".tls.crt.%s.tmp" % tag)
    try:
        subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc",
                        "-keyout", tk, "-out", tc, "-days", str(DAYS), "-subj", "/CN=JumpBox " + host,
                        "-addext", "basicConstraints=critical,CA:TRUE",
                        "-addext", "keyUsage=critical,digitalSignature,keyCertSign",
                        "-addext", "extendedKeyUsage=serverAuth",
                        "-addext", "subjectAltName=" + san,
                        "-addext", "nameConstraints=" + constraints_for(gw, host)],
                       check=True, capture_output=True, timeout=60, umask=0o077)  # umask: the key is born 0600
        os.chmod(tc, 0o644)
        try:
            os.unlink(meta)  # a crash between the replaces below then means "make a new one", never a mismatched pair
        except FileNotFoundError:
            pass
        os.replace(tk, key)
        os.replace(tc, crt)
        tm = os.path.join(etc, ".tls.json.%s.tmp" % tag)
        with open(tm, "w") as f:
            json.dump({"v": VERSION, "san": san, "gateway": gw, "host": host, "expires": now() + DAYS * 86400}, f)
        os.replace(tm, meta)
    finally:
        for t in (tk, tc):
            try:
                os.unlink(t)
            except FileNotFoundError:
                pass
    return crt, key

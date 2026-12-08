"""Client for the cydscreen service's app socket: one JSON object per line each way, replies in order.

One short connection per request (the contract allows many; nothing here needs a session). Blocking: call it from an
executor thread, never on the event loop.
"""
import json
import socket

PATH = "/run/cydscreen/app.sock"
DOWN = "CYD Screen isn't running (or isn't installed)"
MAX_REQ, MAX_REPLY = 4096, 1 << 20   # a capture-read reply: 64 KiB as base64 plus a little


class CydDown(Exception):
    """No socket, refused, or no answer: cydscreen isn't there."""


class CydError(Exception):
    """cydscreen answered ok:false (its err) or something that isn't a reply."""


def request(obj, timeout=2.0, path=PATH):
    """obj -> the reply dict (ok true). CydDown if the service isn't there, CydError if it said no."""
    line = json.dumps(obj, separators=(",", ":")).encode() + b"\n"
    if len(line) > MAX_REQ:
        raise CydError("request too long")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        try:
            s.connect(path)
        except OSError:   # missing, refused, no permission: all mean "not running" to the page
            raise CydDown(DOWN)
        buf = b""
        try:
            s.sendall(line)
            while b"\n" not in buf:
                got = s.recv(65536)
                if not got:
                    raise CydDown(DOWN)
                buf += got
                if len(buf) > MAX_REPLY:
                    raise CydError("reply too long")
        except socket.timeout:
            raise CydDown("CYD Screen didn't answer in time")
        except OSError:
            raise CydDown(DOWN)
    finally:
        s.close()
    try:
        rep = json.loads(buf.split(b"\n", 1)[0])
    except ValueError:
        raise CydError("bad reply from CYD Screen")
    if not isinstance(rep, dict) or "ok" not in rep:
        raise CydError("bad reply from CYD Screen")
    if rep["ok"] is not True:
        raise CydError(str(rep.get("err") or "CYD Screen said no")[:200])
    return rep

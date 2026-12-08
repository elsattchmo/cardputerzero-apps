"""Reach module: ping/traceroute run by jumpboxd, bound to an interface; this only starts and reads."""
import base64
import re

from . import BadReply, Module
from .jumpbox import NAME, _ip


class Reach(Module):
    id, title = "reach", "Reach"
    quiet = ("get",)

    def __init__(self):
        super().__init__()
        self.last = {"id": None, "state": None}

    def status(self):
        return dict(self.last)

    def actions(self):
        def run(b):
            kind, via = b.get("kind"), b.get("via") or "uplink"
            if kind not in ("ping", "trace"):
                raise ValueError("kind must be ping or trace")
            if via != "uplink" and not (isinstance(via, str) and NAME.fullmatch(via) and via != "via"):
                raise ValueError("bad interface")
            line = "reach %s %s" % (kind, _ip(b.get("addr"), "address"))
            if via != "uplink":
                line += " via " + via
            try:
                text = self.ctl(line)
            except Exception as e:
                if getattr(e, "err", "") == "no uplink":
                    e.extra["hint"] = "Turn JumpBox on first"
                raise
            m = re.fullmatch(r"id=(\d+)", text)
            if not m:
                raise BadReply(text)
            self.last = {"id": int(m.group(1)), "state": "running"}
            return {"id": self.last["id"]}

        def get(b):
            rid = b.get("id")
            if isinstance(rid, bool) or not isinstance(rid, int) or rid < 0:
                raise ValueError("bad id")
            kv = dict(t.partition("=")[::2] for t in self.ctl("reach get %d" % rid).split(" "))
            try:
                out = base64.b64decode(kv.get("out", ""), validate=True).decode("utf-8", "replace")
            except ValueError:
                raise BadReply("out")
            if kv.get("state") not in ("running", "done", "failed"):
                raise BadReply("state")
            if rid == self.last["id"]:
                self.last["state"] = kv["state"]
            return {"state": kv["state"], "out": out}

        return {"run": run, "get": get}


MODULE = Reach

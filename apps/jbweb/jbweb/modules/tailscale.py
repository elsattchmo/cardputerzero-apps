"""Tailscale module: tailscaled's state, login, switches, exit node and peers, through jumpboxd's `ts` ctl verbs.

GET state is `ts` + `ts info` + `status` (the "VLANs over Tailscale" setting and the routes it advertises). Logout, down,
an exit node (not off) and serve off asked through serve itself need {"confirm": true}: without it, 409 {"err",
"confirm": <the question>}."""
import asyncio
import ipaddress
import re

from ..auth import via_serve
from ..ctl import CtlDown, parse_status
from ..http import Response
from . import DOWN, ActionError, BadReply, Module
from .jumpbox import ctl_words

SET_S = 11.0   # jumpboxd answers a set verb when tailscale exits, up to 10 s
PING_S = 6.0   # ts ping answers within 5 s
PEER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")   # a name or a 100.x address (ctl.h <peer>)
ASK = {"logout": "Log out of Tailscale? This JumpBox leaves your tailnet until someone logs in again.",
       "down": "Turn Tailscale off? Remote access over Tailscale stops.",
       "serve": "Turn off Serve jbweb? You're on this page through it, so it stops loading."}
ASK_EXIT = "Send this JumpBox's internet traffic through %s? The LAN and hotspot stay reachable."
SWITCH = {"offer_exit": "offer-exit", "accept_routes": "accept-routes", "accept_dns": "accept-dns", "serve": "serve"}


def _s(v):
    return None if v in ("", "-") else v


def _flag(v):
    return None if v == "-" else v == "1"


def _on(b):
    if not isinstance(b.get("on"), bool):
        raise ValueError("on must be true or false")
    return b["on"]


def _peer(b):
    p = b.get("peer")
    if not isinstance(p, str) or not PEER.fullmatch(p) or p == "off":
        raise ValueError("bad peer: a name or 100.x address")
    return p


def _ask(b, verb):
    if b.get("confirm") is not True:
        raise ActionError(409, ASK[verb], confirm=ASK[verb])


def routes_of(profiles):
    """The static profiles' networks, as jumpboxd advertises them, with full masks."""
    out = []
    for p in profiles:
        try:
            n = ipaddress.IPv4Network(p["addr"], strict=False)
        except ValueError:   # dhcp
            continue
        out.append({"profile": p["name"], "net": str(n.network_address), "mask": str(n.netmask)})
    return out


class Tailscale(Module):
    id, title = "tailscale", "Tailscale"

    def routes(self):
        return [("GET", "state", self._state_route)]

    async def _state_route(self, req):
        try:
            return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.state))
        except ActionError as e:
            return Response.json(dict(e.extra, err=e.err), e.status)
        except CtlDown:
            return Response.json({"err": DOWN}, 503)
        except BadReply:
            return Response.json({"err": "bad reply from jumpboxd"}, 502)

    def state(self):
        w, i = ctl_words(self.ctl("ts")), ctl_words(self.ctl("ts info"))
        if len(w) < 5 or len(i) < 8:
            raise BadReply("ts")
        st = parse_status(self.ctl("status"))
        vlans = st.get("tailscale", "off") != "off"
        url = _s(w[3])
        https = bool(url) and url.startswith("https://")   # tailscaled copies it from the control server: never a javascript: link
        return {"installed": w[0] != "missing", "state": w[0], "addr": _s(w[1]), "tailnet": _s(w[2]),
                "login_url": url if https else None,
                "err": _s(w[4]) or _s(i[6]) or (None if https or not url else "the login URL isn't https, so it isn't shown"),
                "hostname": _s(i[0]), "exit_node": _s(i[1]), "offer_exit": _flag(i[2]), "accept_routes": _flag(i[3]),
                "accept_dns": _flag(i[4]), "serve": i[5] == "1", "dns_name": _s(i[7]),
                "peers": [{"name": i[k], "addr": i[k + 1], "online": i[k + 2] == "1", "exit_capable": i[k + 3] == "1"}
                          for k in range(8, len(i) - 3, 4)],
                "vlans_over_ts": vlans, "routes": routes_of(st["profiles"]) if vlans else []}

    def _verb(self, line, timeout=SET_S, bad=409):
        ok, text = self.hub.ctl.cmd(line, timeout=timeout)
        if not ok:   # a refused peer is the request's fault (400); busy and tailscale's own failures are 409
            raise ActionError(409 if text.startswith("busy") else bad, text)
        return text

    def actions(self):
        def plain(verb, ask=False):
            def act(b):
                if ask:
                    _ask(b, verb)
                self._verb("ts " + verb)
                return {"ok": True}
            return act

        def switch(name):
            def act(b, req=None):
                on = _on(b)
                if name == "serve" and not on and req is not None and via_serve(req):
                    _ask(b, "serve")
                self._verb("ts %s %d" % (SWITCH[name], on))
                return {"ok": True}
            act.takes_req = True
            return act

        def exit_node(b):
            peer = "off" if b.get("peer") == "off" else _peer(b)
            if peer != "off" and b.get("confirm") is not True:   # asked by the peer's name when ts info lists it
                i = ctl_words(self.ctl("ts info"))
                name = next((i[k] for k in range(8, len(i) - 3, 4) if peer in (i[k], i[k + 1])), peer)
                q = ASK_EXIT % name
                raise ActionError(409, q, confirm=q)
            self._verb("ts exit " + peer, bad=400)
            return {"ok": True}

        def ping(b):
            w = ctl_words(self._verb("ts ping " + _peer(b), timeout=PING_S, bad=400))
            if len(w) < 3:
                raise BadReply("ts ping")
            return {"ms": int(w[0]) if w[0].isdigit() else None, "path": w[1], "via": w[2]}

        def vlans(b):
            on = _on(b)
            jb = getattr(getattr(self.hub.app, "mods", None), "live", {}).get("jumpbox")
            if jb:   # the JumpBox module's own setter: the same ctl set, then its cached status refreshed
                jb[0].put_setting("tailscale", on)
            else:
                self.ctl("set tailscale %d" % on)
            return {"ok": True}

        out = {"login": plain("login"), "up": plain("up"), "down": plain("down", True), "logout": plain("logout", True),
               "exit": exit_node, "ping": ping, "vlans": vlans}
        out.update({k: switch(k) for k in SWITCH})
        return out


MODULE = Tailscale

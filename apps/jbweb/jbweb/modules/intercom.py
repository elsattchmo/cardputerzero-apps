"""Intercom: two-way audio between the web page and the CardputerZero (release 5b).

Either end calls. The page talks over a WebSocket (binary messages: b"\\x00"+JSON control, b"\\x01"+audio,
and from the page every 100 ms b"\\x04"+u32 BE heartbeat: the audio frames it has received this call); the jbweb-audio helper (user pi) carries the device's mic and speaker. While the line is open the site
always knows: the helper plays a chime when it opens and a beep every 30 s, and a failed tone ends the call.
All call state lives on the event loop; the screen app's `call ...` socket commands hop onto it.
A listen (the Camera page's Listen: {"listen": true}) is a call that opens the helper's mic only: same chime, beep,
red AUDIO LINE OPEN bar (the screen sees "connected") and log; it and a call refuse each other ("Line busy").
The same helper picks cp0's audio output (sinks, sink: PipeWire's default, which calls, tones and clips play to) and
plays the soundboard (clips, play: short files in pi's ~/soundboard), never while the line is open; each play is logged.
"""
import asyncio
import collections
import json
import logging
import os
import pwd
import re
import secrets
import struct

from . import ActionError, Module, Setting
from .. import ulaw, ws
from ..alerts import click_ok
from ..auth import client_ip
from ..http import Response
from ..intercom.link import HelperLink, HelperGone

log = logging.getLogger("jbweb.intercom")
IDLE, RINGING_SITE, RINGING_USER, CONNECTED = "idle", "ringing_site", "ringing_user", "connected"
CTRL, AUDIO, LINK, ECHO, HEART = b"\x00", b"\x01", b"\x02", b"\x03", b"\x04"
SINK = re.compile(r"[A-Za-z0-9_.:-]{1,128}")                                  # the helper checks both again
CLIP = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(wav|ogg|oga|flac|mp3)")
LINK_PAD = bytes(400)   # a link test frame: 409 bytes, between a 16 kHz (641) and an 8 kHz (161) audio frame


def link_stats(sent, rtt, echo_ms, end_ms):
    """The link test summary: rtt {seq: ms}, echo_ms arrival times (ms from the start), end_ms the last send."""
    r = sorted(rtt.values())
    pts = sorted([0, end_ms] + list(echo_ms))
    gaps = [b - a for a, b in zip(pts, pts[1:])]
    return {"sent": sent, "echoed": len(r), "rtt_avg": round(sum(r) / len(r)) if r else 0,
            "rtt_p95": r[int(0.95 * (len(r) - 1))] if r else 0, "rtt_max": r[-1] if r else 0,
            "longest_silence_ms": max(gaps), "gaps_200": sum(g > 200 for g in gaps),
            "gaps_1000": sum(g > 1000 for g in gaps)}


class Intercom(Module):
    id, title, heavy = "intercom", "Intercom", False   # costs nothing while idle: the saver never cuts a call
    settings = {
        "quality": Setting("choice", "16000", choices=["8000", "16000"], label="Audio quality (Hz)"),
        "volume": Setting("int", 70, 0, 100, label="Speaker volume"),
        "gain": Setting("int", 70, 0, 100, label="Mic gain"),
        "ring_timeout_s": Setting("int", 60, 30, 300, label="Ring timeout (s)"),
        "max_call_min": Setting("int", 30, 5, 60, label="Max call length (min)"),
        "open_line": Setting("bool", True, label="Open line allowed"),
        "site_mic_start": Setting("choice", "open", choices=["open", "muted"], label="Cardputer mic at call start"),
    }
    quiet = ("status", "sinks", "clips", "play")   # play logs itself, with the clip's name
    helper_wait, grace, beep_every = 10.0, 10.0, 30.0   # seconds; tests shorten them
    ping_every, dead_after = 5.0, 15.0                  # WebSocket liveness: a silent page is gone after 15 s
    linktest_seconds, linktest_period = 60.0, 0.02
    link_every = 1.0                                    # link figures to the page and `call status`

    def __init__(self, link_factory=HelperLink, pi_uid=None):
        super().__init__()
        self.link_factory, self.pi_uid = link_factory, pi_uid
        self.link = self.loop = None
        self.state, self.since, self.token, self.sock = IDLE, 0.0, None, None
        self.result, self.result_at = None, 0.0
        self.who = None              # the listener's address, for the log
        self.direction, self.rate, self.aec, self.vol = None, 8000, False, None   # vol None: the setting
        self.muted = False           # the Cardputer's mic, muted from its call screen (Enter) or the setting
        self.gen = 0                 # +1 per call start and per end: work begun for an older call stops
        self.n = {"mic": 0, "to_page": 0, "from_page": 0}   # audio frames this call: logged when it ends
        self.drops, self.page_stats = [], {}   # page connection ends and its last playback stats, for the same log
        self.down = self.mon = None  # the call's device-mic task and its link monitor
        self.hb, self.seen = (0, 0), 0.0   # the page's last heartbeat (its rx, our to_page then); last frame time
        self.linkinfo, self.worst = None, [None, 0]   # the last second's {got, heard, age}; min got, max age
        self.timers, self.tasks = {}, set()
        self.lt = None               # True while a link test runs: no call meanwhile, and only one test

    # ---- lifecycle ----
    def start(self, hub):
        super().start(hub)
        app = hub.app
        self.loop = app.loop
        uid = self.pi_uid
        if uid is None:
            try:
                uid = pwd.getpwnam("pi").pw_uid
            except KeyError:
                uid = -1   # no pi user: no helper can ever connect
        self.link = self.link_factory(os.path.join(app.cfg.run, "audio"), uid)
        self._spawn(self.link.start())
        if getattr(app, "auth", None):
            app.auth.call_handler = self.handle_call

    def stop(self):
        auth = getattr(self.hub.app, "auth", None) if self.hub else None
        if auth and auth.call_handler == self.handle_call:
            auth.call_handler = None
        if self.loop and self.state != IDLE:
            self._spawn(self.end("intercom turned off"))
        for t in self.timers.values():
            t.cancel()
        if self.link:
            self.link.close()

    def _spawn(self, coro):
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            t = self.loop.create_task(coro)
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)
            return t
        asyncio.run_coroutine_threadsafe(coro, self.loop)

    def routes(self):
        return [("GET", "ws", self.ws_route), ("GET", "linktest", self.linktest_route)]

    def actions(self):
        return {"link": self.set_link, "sinks": self.sinks, "sink": self.set_sink, "clips": self.clips, "play": self.play}

    # ---- audio output and soundboard: helper commands outside a call ----
    async def _helper(self, line):
        """The reply of one helper command, "ok <json>" parsed; 503 while the helper is not connected."""
        try:
            r = await self.link.cmd(line)
        except HelperGone:
            raise ActionError(503, "Site audio helper not running")
        if not r.startswith("ok"):
            raise ActionError(409, r[4:] if r.startswith("err ") else r)
        return json.loads(r[3:]) if len(r) > 3 else {}

    async def sinks(self, body):
        return await self._helper("sinks")

    async def set_sink(self, body):
        name = body.get("name")
        if not isinstance(name, str) or not SINK.fullmatch(name):
            raise ValueError("bad output name")
        await self._helper("sink " + name)
        self.hub.log("action", "audio output set to %s" % name)
        return {"default": name}

    async def clips(self, body):
        return {"clips": await self._helper("clips")}

    async def play(self, body):
        name = body.get("name")
        if not isinstance(name, str) or not CLIP.fullmatch(name):
            raise ValueError("bad clip name")
        if self.state != IDLE or self.lt:
            raise ActionError(409, "Line busy: a call, a listen or a link test is on")
        await self._helper("play %s %d" % (name, self.get_settings()["volume"]))
        self.hub.log("action", "soundboard: played %s" % name)
        return {"played": name}

    def call_vol(self):
        return self.get_settings()["volume"] if self.vol is None else self.vol

    def status(self):
        st = {"state": self.state, "seconds": int(self.loop.time() - self.since) if self.state != IDLE else 0,
              "helper": bool(self.link and self.link.connected), "aec": self.aec,
              "rate": self.rate if self.state in (CONNECTED, RINGING_SITE) else int(self.get_settings()["quality"]),
              "link": self.click_url() or "", "site_muted": self.muted,
              "listen": self.state != IDLE and self.direction == "listen"}
        if self.state == IDLE and self.result and self.loop.time() - self.result_at < 30:
            st["result"] = self.result
        return st

    # ---- settings outside the generic framework ----
    def set_link(self, body):
        url = (body or {}).get("url", "")
        if url and not click_ok(url):
            raise ValueError("the intercom link must be an https:// address")
        self.hub.store.set("intercom.link", url)
        return {"ok": True}

    def click_url(self):
        s = self.hub.store
        return s.get("intercom.link") or s.get("intercom.auto_link") or None

    def note_host(self, req):
        """Remember how the user reaches us over Tailscale serve, for the ring alert's tap-to-open link."""
        host = req.headers.get("host", "").split(":")[0].lower()
        if (req.peer and req.peer[0] == "127.0.0.1" and host.endswith(".ts.net")
                and req.headers.get("x-forwarded-proto") == "https"):
            url = "https://%s/#m/intercom" % host
            if click_ok(url) and self.hub.store.get("intercom.auto_link") != url:
                self.hub.store.set("intercom.auto_link", url)

    # ---- the screen app (password socket, executor thread) ----
    def handle_call(self, cmd):
        try:
            return asyncio.run_coroutine_threadsafe(self.call_cmd(cmd), self.loop).result(3)
        except Exception:
            return "ERR"

    async def call_cmd(self, cmd):
        words = cmd.split()
        if words == ["ring"]:
            if self.state != IDLE or self.lt:
                return "ERR busy"
            self._set(RINGING_USER, "in")
            self._timer("ring", self.get_settings()["ring_timeout_s"], "no answer")
            ssid = await self.loop.run_in_executor(None, self._ssid)
            self.hub.alert("call", "%s is calling: open the intercom" % ssid, every=30, click=self.click_url())
            self.hub.log("call", "site rang")
            return "OK ringing"
        if words == ["hangup"]:   # end() goes idle at once; the helper's close (seconds) finishes behind
            self._spawn(self.end("hung up at the site"))
            return "OK"
        if words == ["status"]:
            st = self.status()
            li = self.linkinfo if self.state == CONNECTED else None
            return "OK %s %d %d %d %s%s" % (st["state"], st["seconds"], self.call_vol(), self.muted,
                                         "%d,%d,%d" % (li["age"], li["got"], li["heard"]) if li else "-",
                                         (" " + st["result"].replace(" ", "_")) if st.get("result") else "")
        if len(words) == 2 and words[0] == "volume" and words[1].isdigit() and int(words[1]) <= 100:
            self.vol = int(words[1])
            if self.state == CONNECTED:
                try:
                    await self.link.cmd("volume %d" % self.vol)
                except HelperGone:
                    pass
            return "OK"
        if len(words) == 2 and words[0] == "mute" and words[1] in ("0", "1"):
            if self.state != CONNECTED:
                return "ERR"
            gen = self.gen
            try:
                if await self.link.cmd("mute " + words[1]) != "ok" or self.gen != gen:   # ended meanwhile
                    return "ERR"
            except HelperGone:
                return "ERR"
            self.muted = words[1] == "1"
            self.hub.publish("intercom", {"state": self.state, "site_muted": self.muted})
            return "OK"
        return "ERR"

    def _ssid(self):
        try:
            ok, text = self.hub.ctl.cmd("get ssid")
            return text.split()[-1] if ok and text else "JumpBox"
        except Exception:
            return "JumpBox"

    # ---- state ----
    def _set(self, state, direction=None):
        self.state, self.since = state, self.loop.time()
        if direction:
            self.direction = direction
        self.hub.publish("intercom", {"state": state})

    def _timer(self, name, seconds, reason):
        """End the call with `reason` after `seconds` unless cancelled first."""
        old = self.timers.pop(name, None)
        if old:
            old.cancel()
        self.timers[name] = self.loop.call_later(seconds, lambda: self._spawn(self.end(reason)))

    def _cancel(self, name):
        t = self.timers.pop(name, None)
        if t:
            t.cancel()

    async def end(self, reason):
        if self.state == IDLE:
            return
        was, secs = self.state, self.loop.time() - self.since
        for name in list(self.timers):
            self.timers.pop(name).cancel()
        self.gen += 1
        for t in (self.down, self.mon):
            if t and t is not asyncio.current_task():
                t.cancel()   # they wait on audio or a timer; _beeps is never cancelled mid-command, it checks gen
        self.down = self.mon = None
        worst = self.worst
        sock, self.sock = self.sock, None   # before any await: a call started meanwhile keeps its own socket
        self.state, self.token, self.vol, self.muted = IDLE, None, None, False
        self.result, self.result_at = reason, self.loop.time()
        if was in (CONNECTED, RINGING_SITE) and self.link and self.link.connected:
            try:
                await self.link.cmd("close")
            except HelperGone:
                pass
        if sock:
            await self._ctrl(sock, {"state": "ended", "reason": reason})
            await sock.close()
        n = self.n
        what = "listen by %s" % self.who if self.direction == "listen" else "%s call" % (self.direction or "?")
        self.hub.log("call", "%s ended after %ds: %s (audio frames: device mic %d, to page %d, from page %d)"
                     % (what, int(secs), reason, n["mic"], n["to_page"], n["from_page"]))
        log.info("call ended after %ds: %s; frames mic=%d to_page=%d from_page=%d; page drops %s; page stats %s; "
                 "link worst: got %s, age %d s", int(secs), reason, n["mic"], n["to_page"], n["from_page"],
                 self.drops or "none", self.page_stats, "-" if worst[0] is None else "%d%%" % worst[0], worst[1])
        self.drops, self.page_stats = [], {}
        self.n = {"mic": 0, "to_page": 0, "from_page": 0}
        self.hub.publish("intercom", {"state": IDLE, "result": reason})

    # ---- the page ----
    _proto = staticmethod(ws.csrf_protocol)

    async def ws_route(self, req):
        proto = self._proto(req)
        if not proto:
            return Response.error(403)
        self.note_host(req)
        sock = await ws.accept(req, proto)
        if isinstance(sock, Response):
            return sock
        alive = self.loop.create_task(sock.keepalive(self.ping_every, self.dead_after))
        try:
            await self._session(sock, client_ip(req))
        finally:
            alive.cancel()
        return None

    async def linktest_route(self, req):
        """The phone<->Cardputer Wi-Fi path alone, no audio: 0x02 frames every 20 ms that the page echoes."""
        proto = self._proto(req)
        if not proto:
            return Response.error(403)
        if self.lt or self.state != IDLE:
            return Response.error(409, "a call or another link test is running")
        self.lt = True   # before any await: a call or a second test started meanwhile is refused
        try:
            sock = await ws.accept(req, proto)
            if isinstance(sock, Response):
                return sock
            alive = self.loop.create_task(sock.keepalive(self.ping_every, self.dead_after))
            try:
                await self._linktest(sock)
            finally:
                alive.cancel()
        finally:
            self.lt = None
        return None

    async def _linktest(self, sock):
        t0 = self.loop.time()
        ms = lambda: int((self.loop.time() - t0) * 1000)
        sent, rtt, echoes, report = {}, {}, [], {}

        async def reader():
            while True:
                m = await sock.recv()
                if m is None:
                    return
                if m[:1] == ECHO and len(m) >= 5:
                    seq = struct.unpack(">I", m[1:5])[0]
                    if seq in sent and seq not in rtt:
                        now = ms()
                        rtt[seq] = now - sent[seq]
                        echoes.append(now)
                elif m[:1] == CTRL:
                    try:
                        c = json.loads(m[1:])
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(c, dict) and isinstance(c.get("report"), dict):   # the page's own figures
                        report.update({k: v for k, v in c["report"].items() if isinstance(v, (int, float))
                                       or (isinstance(v, list) and all(isinstance(x, (int, float)) for x in v))})

        rd = self.loop.create_task(reader())
        try:
            n, end = 0, t0 + self.linktest_seconds
            # absolute schedule: after a stall the missed frames go at once, so a stall never stretches the test
            while not sock.closed and not rd.done() and t0 + n * self.linktest_period < end:
                await asyncio.sleep(max(0.0, t0 + n * self.linktest_period - self.loop.time()))
                sent[n] = ms()
                await sock.send(LINK + struct.pack(">II", n, sent[n] & 0xFFFFFFFF) + LINK_PAD)
                n += 1
            last = ms()
            for _ in range(50):   # up to 1 s for the last echoes
                if len(rtt) == n or rd.done():
                    break
                await asyncio.sleep(0.02)
            s = link_stats(n, rtt, echoes, last)
            if not sock.closed:
                await self._ctrl(sock, {"summary": s})
                try:   # the page sends its report, then closes
                    await asyncio.wait_for(asyncio.shield(rd), 5)
                except asyncio.TimeoutError:
                    pass
        finally:
            rd.cancel()
            await sock.close()
        log.info("link test: sent %d echoed %d rtt avg/p95/max %d/%d/%d ms longest silence %d ms gaps>200ms %d "
                 "gaps>1s %d; page report %s", s["sent"], s["echoed"], s["rtt_avg"], s["rtt_p95"], s["rtt_max"],
                 s["longest_silence_ms"], s["gaps_200"], s["gaps_1000"], json.dumps(report)[:500] if report else "none")

    async def _session(self, sock, who="?"):
        try:
            first = await asyncio.wait_for(sock.recv(), 10)
            msg = json.loads(first[1:]) if first and first[:1] == CTRL else {}
        except (asyncio.TimeoutError, ValueError, RecursionError):
            msg = {}
        if not isinstance(msg, dict):
            msg = {}
        if "resume" in msg and self.state == CONNECTED and msg["resume"] == self.token:
            self._cancel("grace")
            old, self.sock = self.sock, sock
            if old:   # the page came back before its old connection was found dead: drop that one, quietly
                old.abort()
            await self._ctrl(sock, self._hello())
        elif "resume" in msg:   # that call is over: the page must stop retrying (and free its mic)
            await self._ctrl(sock, {"state": "ended", "reason": self.result or "Call ended"})
        elif msg.get("call") == "start" or msg.get("answer"):
            if not self.lt and (self.state == RINGING_USER or (self.state == IDLE and msg.get("call") == "start")):
                self._begin(sock, "in" if self.state == RINGING_USER else "out", talk=msg.get("talk") is True)
            else:
                await self._ctrl(sock, {"err": "Line busy" if self.state != IDLE or self.lt else "Nothing to answer"})
        elif msg.get("listen") is True:
            if self.state == IDLE and not self.lt:
                self.who = who
                self._begin(sock, "listen", talk=False)
            else:
                await self._ctrl(sock, {"err": "Line busy"})
        else:
            await self._ctrl(sock, {"err": "Line busy" if self.state != IDLE else "Bad request"})
        if self.sock is sock:
            await self._pump(sock)
        else:
            await sock.close()

    def _hello(self):
        return {"state": self.state, "token": self.token, "aec": self.aec, "rate": self.rate, "site_muted": self.muted}

    async def _ctrl(self, sock, obj):
        await sock.send(CTRL + json.dumps(obj).encode())

    def _begin(self, sock, direction, talk):
        """Busy (ringing_site) at once with this page attached, so a second page gets "Line busy" and the
        page's Hang up works while the helper opens; then connect in the background."""
        self.gen += 1
        self.vol = self.call_vol()
        self.muted = False
        self.sock = sock
        self.hb, self.linkinfo, self.worst = (0, 0), None, [None, 0]   # the page counts afresh each call
        self.rate = int(self.get_settings()["quality"])   # the page sizes its audio for this
        self._set(RINGING_SITE, direction)
        self._spawn(self._connect(direction, self.gen, talk))

    async def _connect(self, direction, gen, talk):
        """After every await: if the call ended meanwhile (gen moved on), stop; end() has cleaned up."""
        s = self.get_settings()
        listen = direction == "listen"
        end = self.loop.time() + self.helper_wait
        while not self.link.connected and self.loop.time() < end:
            await asyncio.sleep(0.1)
            if self.gen != gen:
                return
        if not self.link.connected:
            return await self.end("Site audio helper not running")
        try:
            self.aec = s["open_line"] and talk and not listen   # echo cancel only helps a page that can talk
            r = await self.link.cmd("open %d %d %d %d%s" % (self.rate, self.aec, self.vol, s["gain"],
                                                            " mic" if listen else ""))
            if self.gen != gen:
                return
            if self.aec and r != "ok":   # no echo cancel: push-to-talk only for this call
                self.aec = False
                r = await self.link.cmd("open %d 0 %d %d" % (self.rate, self.vol, s["gain"]))
                if self.gen != gen:
                    return
            if r != "ok":
                return await self.end("site audio failed: " + r)
            if s["site_mic_start"] == "muted":   # before the chime starts the mic: not one frame gets out
                r = await self.link.cmd("mute 1")
                if self.gen != gen:
                    return
                if r != "ok":
                    return await self.end("site audio failed: " + r)
                self.muted = True
            r = await self.link.cmd("chime open")
            if self.gen != gen:
                return
            if r != "ok":
                return await self.end("indicator failed: call refused")
            # the chime has played: only audio from now on may reach the page (a previous call's tail,
            # recorded after its red bar cleared, may still sit in the queue)
            self.link.discard_audio()
        except HelperGone:
            if self.gen == gen:
                await self.end("Site audio helper not running")
            return
        self.token = secrets.token_urlsafe(16)
        self._set(CONNECTED, direction)
        self._cancel("ring")
        self._timer("max", s["max_call_min"] * 60, "max call length reached")
        self._spawn(self._beeps(gen))
        self.down = self._spawn(self._down(gen))
        self.seen, self.lheard = self.loop.time(), self.n["from_page"]
        self.lwin = collections.deque([(*self.hb, self.n["to_page"])], maxlen=5)   # (rx, to, sent) at each tick
        self.linkinfo = {"got": -1, "heard": 0, "age": 0}
        self.mon = self._spawn(self._linkmon(gen))
        self.hub.log("call", "listen started by %s" % self.who if listen
                     else "%s call connected" % ("site" if direction == "in" else "user"))
        if self.sock:   # else the page dropped meanwhile: the grace timer runs and it can resume
            await self._ctrl(self.sock, self._hello())

    async def _beeps(self, gen):
        while True:
            await asyncio.sleep(self.beep_every)
            if self.gen != gen:
                return
            try:
                ok = await self.link.cmd("beep") == "ok"
            except HelperGone:
                ok = None
            if self.gen != gen:
                return
            if ok is None:
                return await self.end("Call ended (site audio stopped)")
            if not ok:
                return await self.end("indicator failed: call ended")

    def _link_tick(self):
        """got = % of the audio sent to the page that it says it received, over the last 5 s (-1: nothing sent);
        heard = audio frames from the page this second; age = whole seconds since any frame from the page.
        Over one second the few frames still in the air when a heartbeat left read as lost (seen: 88%)."""
        rx0, to0, sent0 = self.lwin[0]
        sent, heard = self.n["to_page"], self.n["from_page"]
        rx, to = self.hb
        if to > to0:   # measured against what had been sent when that heartbeat came
            got = min(100, round(100 * (rx - rx0) / (to - to0)))
        else:          # no heartbeat confirmed anything new
            got = 0 if sent > sent0 else -1
        self.lwin.append((rx, to, sent))
        age = int(self.loop.time() - self.seen)
        self.linkinfo = {"got": got, "heard": heard - self.lheard, "age": age}
        self.lheard = heard
        if got >= 0:
            self.worst[0] = got if self.worst[0] is None else min(self.worst[0], got)
        self.worst[1] = max(self.worst[1], age)
        return self.linkinfo

    async def _linkmon(self, gen):
        """Once a second while connected: the link figures to the page (and `call status` reads them)."""
        while self.gen == gen:
            await asyncio.sleep(self.link_every)
            if self.gen != gen:
                return
            info = self._link_tick()
            if self.sock:
                await self._ctrl(self.sock, {"link": info})

    async def _down(self, gen):
        """Device mic -> the page (dropped while no page is attached, e.g. during a reconnect)."""
        while self.gen == gen:
            try:
                pcm = await self.link.recv_audio()
                self.n["mic"] += 1
            except HelperGone:
                if self.gen == gen:
                    await self.end("Call ended (site audio stopped)")
                return
            sock = self.sock
            if sock and self.gen == gen:
                await sock.send(AUDIO + (ulaw.encode(pcm) if self.rate == 8000 else pcm))
                self.n["to_page"] += 1

    async def _pump(self, sock):
        """The page -> device speaker, plus control messages, until this socket goes."""
        while True:
            m = await sock.recv()
            if m is None:
                break
            self.seen = self.loop.time()
            if m[:1] == HEART and len(m) == 5:
                self.hb = (struct.unpack(">I", m[1:])[0], self.n["to_page"])
            elif m[:1] == AUDIO and self.state == CONNECTED and self.direction != "listen":
                pcm = ulaw.decode(m[1:]) if self.rate == 8000 else m[1:]
                if len(pcm) % 2 == 0:
                    try:
                        await self.link.send_audio(pcm)
                        self.n["from_page"] += 1
                    except HelperGone:
                        await self.end("Call ended (site audio stopped)")
                        break
            elif m[:1] == CTRL:
                try:
                    c = json.loads(m[1:])
                except (ValueError, RecursionError):
                    continue
                if isinstance(c, dict) and isinstance(c.get("log"), str):   # what the phone's browser saw
                    log.info("intercom page: %s", " ".join(c["log"][:200].split()))
                    continue
                if isinstance(c, dict) and c.get("hangup"):
                    await self.end("hung up")
                    break
                if isinstance(c, dict) and isinstance(c.get("stats"), dict):   # the page's playback, for the log
                    self.page_stats = {k: v for k, v in c["stats"].items() if isinstance(v, (int, float))}
        if sock.why or self.state == CONNECTED:
            self.drops.append(sock.why or "socket ended")
            log.info("intercom page connection ended: %s", sock.why or "socket ended")
        if self.sock is sock:   # the page went away: give it a few seconds to come back with the token
            self.sock = None
            if self.state == CONNECTED:
                self._timer("grace", self.grace, "connection lost")
            elif self.state == RINGING_SITE:
                await self.end("hung up")


MODULE = Intercom

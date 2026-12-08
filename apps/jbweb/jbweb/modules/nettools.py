"""Net tools (heavy): recon and diagnostics from the Kali toolbox, run as the jbweb user (no root, no new privileges):
Find devices (nmap -sn), Port scan (nmap -sT, optional -sV), TLS / certificate (nmap ssl-cert, ssl-enum-ciphers),
Web check (curl -I + nmap http-*), DNS (dig), Whois, Path (mtr), Ping sweep (fping), NetBIOS names (nbtscan).
Wi-Fi is the CYD page's scan and monitor (the CYD's radio), not repeated here.

Not included, on purpose: password attacks (hydra), WPS attacks (reaver/wash), MITM or ARP spoofing
(ettercap/bettercap), deauth or any transmit attack, and packet capture that needs root.

One run at a time (409 otherwise), a Stop that kills the run's process group, a timeout per tool, progress lines as
SSE event "nettools" (at most 5 a second), the last 20 runs kept with their parsed result, every run logged with who.
Field checks, argv and parsers: jbweb/nettools.py.
"""
import asyncio
import itertools
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs

from . import ActionError, Module
from .. import nettools as nt
from ..auth import client_ip
from ..http import Response

KEEP = 20
RAW_MAX = 200_000          # raw output kept while running
RAW_KEEP = 32_000          # and in history
EMIT_GAP = 0.2             # 5 progress events a second at most
PREFIXES = "/usr/share/nmap/nmap-mac-prefixes"
TOOLS = ("find", "ports", "tls", "web", "dns", "whois", "mtr", "sweep", "netbios")


class NetTools(Module):
    id, title, heavy = "nettools", "Net tools", True

    def __init__(self, which=shutil.which, popen=subprocess.Popen, run=subprocess.run, prefixes=PREFIXES, clock=time.time):
        super().__init__()
        self.which, self.popen, self.run, self.prefixes, self.clock = which, popen, run, prefixes, clock
        self.lock = threading.Lock()
        self.cur = self.proc = None
        self.ids = itertools.count(int(clock()))
        self.runs = []

    def start(self, hub):
        super().start(hub)
        self.runs = hub.store.get("mod.nettools.runs", [])[-KEEP:]

    def stop(self):
        self.kill("stopped")

    def status(self):
        c = self.cur
        return {"running": c["tool"] if c else None}

    def routes(self):
        return [("GET", "data", self._data), ("GET", "run", self._get_run),
                ("POST", "run", self._post(self.do_run)), ("POST", "stop", self._post(self.do_stop))]

    def _post(self, fn):
        async def handler(req):
            body = req.json() if req.body else {}
            if not isinstance(body, dict):
                return Response.error(400)
            who = client_ip(req)
            try:
                res, st = await asyncio.get_running_loop().run_in_executor(None, fn, body, who), 200
            except ActionError as e:
                res, st = dict(e.extra, err=e.err), e.status
            except ValueError as e:
                res, st = {"err": str(e)}, 400
            self.hub.store.log("action", "web", who, "nettools/%s: %s" % (fn.__name__[3:], "ok" if st == 200 else res["err"]))
            return Response.json(res, st)
        return handler

    # ---- reads ----
    def tools(self):
        return {t: {"installed": bool(self.which(b)), "binary": b, "package": p} for t, (b, p) in nt.BINARIES.items()}

    def subnets(self):
        try:
            r = self.run(["ip", "-j", "addr"], capture_output=True, text=True, timeout=5)
            return nt.addr_subnets(r.stdout)
        except (OSError, subprocess.SubprocessError):
            return []

    def snapshot(self):
        c = self.cur
        return {"tools": self.tools(), "subnets": self.subnets(), "current": self._pub(c) if c else None,
                "history": [{k: r.get(k) for k in ("id", "tool", "args", "who", "start", "dur", "state")} for r in reversed(self.runs)]}

    @staticmethod
    def _pub(r, raw=True):
        d = {k: r.get(k) for k in ("id", "tool", "args", "who", "start", "dur", "state", "err", "result")}
        if raw:
            d["raw"] = r.get("raw", "")
        return d

    async def _data(self, req):
        return Response.json(await asyncio.get_running_loop().run_in_executor(None, self.snapshot))

    async def _get_run(self, req):
        try:
            rid = int((parse_qs(req.query).get("id") or [""])[0])
        except ValueError:
            return Response.json({"err": "bad id"}, 400)
        c = self.cur
        r = c if c and c["id"] == rid else next((x for x in self.runs if x["id"] == rid), None)
        return Response.json(self._pub(r)) if r else Response.json({"err": "no such run"}, 404)

    # ---- runs ----
    def do_run(self, b, who):
        tool = b.get("tool")
        if tool not in TOOLS:
            raise ValueError("unknown tool")
        binary, pkg = nt.BINARIES[tool]
        if not self.which(binary):
            raise ActionError(409, "%s not installed (sudo apt install %s)" % (binary, pkg))
        tmp = tempfile.mkdtemp(prefix="jbweb-nettools-")
        xml = os.path.join(tmp, "out.xml")
        try:
            args, steps = nt.plan(tool, b, xml)
        except ValueError:
            os.rmdir(tmp)
            raise
        with self.lock:
            if self.cur:
                os.rmdir(tmp)
                raise ActionError(409, "a tool is running")
            run = {"id": next(self.ids), "tool": tool, "args": args, "who": who, "start": self.clock(), "dur": None,
                   "state": "running", "err": None, "result": None, "raw": ""}
            self.cur, self.stopping = run, None
        self.hub.log("nettools", "%s by %s: %s" % (tool, who, " ".join("%s=%s" % kv for kv in args.items())))
        threading.Thread(target=self._go, args=(run, steps, tmp, xml), name="nettools", daemon=True).start()
        return {"id": run["id"]}

    def do_stop(self, b, who):
        if not self.cur:
            raise ActionError(409, "nothing is running")
        self.kill("stopped")
        self.hub.log("nettools", "%s stopped by %s" % (self.cur["tool"] if self.cur else "run", who))
        return {"ok": True}

    def kill(self, why):
        p = self.proc
        if not self.cur:
            return
        self.stopping = why
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                return
            threading.Timer(3, self._hard_kill, args=(p,)).start()

    @staticmethod
    def _hard_kill(p):
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def _emit(self, run, lines, force=False):
        now = time.monotonic()
        if lines and (force or now - self._last >= EMIT_GAP):
            self.hub.publish("nettools", {"id": run["id"], "state": run["state"], "lines": lines[:]})
            lines.clear()
            self._last = now

    def _go(self, run, steps, tmp, xml):
        outs, pend, self._last = [], [], 0.0
        timer = threading.Timer(nt.timeout(run["tool"], run["args"]), self.kill, args=("timeout",))
        timer.start()
        env = dict(os.environ, LC_ALL="C")
        try:
            for argv in steps:
                if self.stopping:
                    break
                try:
                    p = self.proc = self.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                               start_new_session=True, cwd=tmp, env=env, text=True, errors="replace")
                except OSError as e:
                    run["err"] = "%s: %s" % (argv[0], e.strerror or e)
                    break
                buf = []
                for line in p.stdout:
                    if len(run["raw"]) < RAW_MAX:
                        run["raw"] += line
                    buf.append(line)
                    pend.append(line.rstrip("\n"))
                    self._emit(run, pend)
                p.wait()
                p.stdout.close()
                outs.append(("".join(buf), p.returncode))
            self._emit(run, pend, force=True)
            if self.stopping:
                run["state"] = self.stopping
                run["err"] = "Stopped." if self.stopping == "stopped" else "Took too long: stopped after %d s." % nt.timeout(run["tool"], run["args"])
            elif run["err"] is None:
                try:
                    run["result"] = self._parse(run, outs, xml)
                    run["state"] = "done"
                except Exception as e:   # the raw output is still there to read
                    run["state"], run["err"] = "failed", "Couldn't read the output (%s). The raw output is below." % type(e).__name__
                    rc = outs[-1][1] if outs else None
                    if rc:
                        run["err"] = "%s exited with %s. The raw output is below." % (steps[len(outs) - 1][0], rc)
            else:
                run["state"] = "failed"
        finally:
            timer.cancel()
            shutil.rmtree(tmp, ignore_errors=True)
            run["dur"] = round(self.clock() - run["start"], 1)
            if run["state"] == "running":
                run["state"] = "failed"
            keep = dict(run, raw=run["raw"][-RAW_KEEP:])
            with self.lock:
                self.runs = (self.runs + [keep])[-KEEP:]
                self.proc, self.cur = None, None
            self.hub.store.set("mod.nettools.runs", self.runs)
            self.hub.log("nettools", "%s %s in %.0f s" % (run["tool"], run["state"], run["dur"]))
            self.hub.publish("nettools", {"id": run["id"], "state": run["state"], "lines": [], "end": True})

    def _parse(self, run, outs, xml):
        tool, text = run["tool"], outs[-1][0] if outs else ""

        def read_xml():
            with open(xml, encoding="utf-8", errors="replace") as f:
                return f.read()
        if tool == "find":
            try:
                ng = self.run(["ip", "-j", "neigh"], capture_output=True, text=True, timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                ng = ""
            return nt.find_result(read_xml(), ng, self.prefixes)
        if tool == "ports":
            return nt.ports_result(read_xml())
        if tool == "tls":
            return nt.tls_result(read_xml())
        if tool == "web":
            return nt.web_result(outs[0][0], read_xml() if os.path.exists(xml) else None)
        if tool == "dns":
            return nt.dig_result(text)
        if tool == "whois":
            return nt.whois_result(text)
        if tool == "mtr":
            return nt.mtr_result(text)
        if tool == "sweep":
            return nt.fping_result(text, nt.subnet({"subnet": run["args"]["subnet"]}))
        if tool == "netbios":
            return nt.nbtscan_result(text)
        raise ValueError(tool)


MODULE = NetTools

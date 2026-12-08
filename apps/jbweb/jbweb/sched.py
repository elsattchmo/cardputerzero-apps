"""Scheduler (core): timed jumpbox/module/report actions in local time. No polling: one timer to the next run."""
import asyncio
import datetime
import logging
import re
import time

from .ctl import CtlDown
from .http import Response
from .modules import DOWN, ActionError, BadReply

log = logging.getLogger("jbweb")

MISSED = 120      # a run woken more than this late (suspend, clock jump) is skipped
MAX_WAIT = 3600   # re-plan at least hourly so clock changes are absorbed
RETRY = 60        # a plan that failed (db error) is retried this much later
# the only way an action becomes ctl lines: a fixed table, never user text; lines run in order, stop at the first ERR
CTL = {"jumpbox on": ("on",), "jumpbox off": ("off",), "jumpbox ap on": ("ap on",), "jumpbox ap off": ("ap off",),
       "jumpbox routing on": ("routing on",), "jumpbox routing off": ("routing off",),
       "jumpbox hotspot-only": ("ap on", "routing off")}  # as the JumpBox module's hotspot-only button
_WHEN = re.compile(r"(daily|weekdays) ([01][0-9]|2[0-3]):([0-5][0-9])|every ([1-9][0-9]{0,3}) min", re.ASCII)
_MODULE = re.compile(r"module ([a-z0-9_-]{1,24}) check", re.ASCII)
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]", re.ASCII)


def parse_when(s):
    """'daily HH:MM' | 'weekdays HH:MM' | 'every N min' -> (kind, spec), ValueError if anything else."""
    m = _WHEN.fullmatch(s) if isinstance(s, str) else None
    if not m:
        raise ValueError("when must be 'daily HH:MM', 'weekdays HH:MM' or 'every N min'")
    if m[4]:
        if int(m[4]) > 1440:
            raise ValueError("every N min: N is 1-1440")
        return "every", {"min": int(m[4])}
    return m[1], {"at": "%s:%s" % (m[2], m[3])}


def parse_action(s, known):
    if isinstance(s, str) and (s in CTL or s == "report export"):
        return s
    m = _MODULE.fullmatch(s) if isinstance(s, str) else None
    if m and m[1] in known:
        return s
    raise ValueError("unknown action")


def when_text(kind, spec):
    return "every %d min" % spec["min"] if kind == "every" else "%s %s" % (kind, spec["at"])


def next_run(kind, spec, now):
    """Next run strictly after now (unix s), in the system's local time."""
    if kind == "every":
        return now + spec["min"] * 60
    h, m = map(int, spec["at"].split(":"))
    day = datetime.datetime.fromtimestamp(now).date()  # naive local; DST is resolved by timestamp()
    for i in range(9):
        d = day + datetime.timedelta(days=i)
        t = datetime.datetime.combine(d, datetime.time(h, m)).timestamp()
        if t > now and (kind == "daily" or d.weekday() < 5):
            return t
    raise ValueError("no next run")


class Sched:
    def __init__(self, app, mods, export=None, now=time.time):
        self.app, self.mods, self.export, self.now = app, mods, export, now
        self.store = app.store
        self.due, self.sig = {}, {}  # id -> next run; id -> (kind, spec) it was computed for
        self.timer, self.delay, self.base, self.busy = None, None, None, False  # base: now at the last plan
        self.closed, self.retry = False, RETRY
        app.route("GET", "/api/sched", self._list)
        for name, fn in (("", self._add), ("/update", self._update), ("/delete", self._delete), ("/quiet", self._quiet)):
            app.route("POST", "/api/sched" + name, self._post(fn))

    # ---- planning ----
    def plan(self, now=None):
        if self.busy or self.closed:  # the running tick re-plans when it finishes; never after close()
            return
        now = self.now() if now is None else now
        if self.base is not None and now < self.base - MISSED:  # clock stepped back: old due times are wrong
            self.due.clear()
        self.base = now
        rows = {r["id"]: r for r in self.store.schedules().list() if r["enabled"]}
        for sid in list(self.due):
            if sid not in rows:
                del self.due[sid]
        for sid, r in rows.items():
            sig = (r["kind"], r["spec"])
            if sid not in self.due or self.sig.get(sid) != sig:  # an unchanged every-N keeps its place
                self.due[sid], self.sig[sid] = next_run(r["kind"], r["spec"], now), sig
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.due and self.app.loop:
            self.delay = min(MAX_WAIT, max(0.0, min(self.due.values()) - now))
            loop = self.app.loop
            self.timer = loop.call_later(self.delay, lambda: loop.create_task(self.tick()))

    def _safe_plan(self, now=None):
        """plan() that cannot leave every schedule dead: on error, log and try again in RETRY s."""
        try:
            self.plan(now)
        except Exception:
            log.exception("schedule plan failed; retrying in %d s", self.retry)
            if self.app.loop and not self.closed:
                if self.timer:
                    self.timer.cancel()
                self.timer = self.app.loop.call_later(self.retry, self._safe_plan)

    def close(self):
        self.closed = True
        if self.timer:
            self.timer.cancel()
            self.timer = None

    async def tick(self, now=None):
        if self.busy:
            return
        self.busy = True
        now = self.now() if now is None else now
        try:
            rows = {r["id"]: r for r in self.store.schedules().list()}
            for sid, due in sorted(self.due.items(), key=lambda kv: kv[1]):
                r = rows.get(sid)
                if due > now or not r or not r["enabled"]:
                    continue
                self.due.pop(sid, None)
                try:
                    what = "%s %s" % (when_text(r["kind"], r["spec"]), r["spec"]["action"])
                    if now - due > MISSED:
                        res = "skipped (missed)"
                    else:
                        res = await asyncio.get_running_loop().run_in_executor(None, self._run, r["spec"]["action"])
                    self.store.log("action", "schedule", "sched", "%s: %s" % (what, res))
                except Exception:  # e.g. the db is full: the other rows and the next plan must still happen
                    log.exception("schedule %s failed", sid)
        finally:
            self.busy = False
            self._safe_plan(now)

    # ---- running (executor thread) ----
    def _run(self, action):
        try:
            if action == "report export":
                return self.export() if self.export else "no job log"
            if action in CTL:
                if "jumpbox" not in self.mods.live:  # module off: its actions stop with it
                    return "jumpbox module is off"
                mod = self.mods.live["jumpbox"][0]
                for line in CTL[action]:  # same ctl lines and refresh as the user's button
                    mod.ctl(line)
                mod.refresh()
                return "ok"
            mod = self.mods.live.get(action.split()[1])
            if not mod:
                return "module is off"
            fn = mod[0].actions().get("check")
            fn({}) if fn else mod[0].status()
            return "ok"
        except ActionError as e:
            return e.err
        except CtlDown:
            return DOWN
        except BadReply:
            return "bad reply from jumpboxd"
        except Exception as e:
            log.exception("schedule action failed")
            return "%s: %s" % (type(e).__name__, e)

    # ---- HTTP ----
    def _row(self, r):
        return {"id": r["id"], "when": when_text(r["kind"], r["spec"]), "action": r["spec"]["action"],
                "enabled": r["enabled"], "next": self.due.get(r["id"])}

    async def _list(self, req):
        return Response.json([self._row(r) for r in self.store.schedules().list()])

    def _post(self, fn):
        async def handler(req):
            body = req.json()
            if not isinstance(body, dict):
                return Response.error(400)
            try:
                res = fn(body)
            except ValueError as e:
                return Response.json({"err": str(e)}, 400)
            except LookupError:
                return Response.json({"err": "no such schedule"}, 404)
            self.plan()
            self.store.log("action", "web", req.peer[0] if req.peer else "?", "schedule %s" % req.path.rsplit("/", 1)[1])
            return Response.json(res)
        return handler

    def _checked(self, b, old=None):
        """(kind, spec) with the action folded in, from body fields over the old row's."""
        kind, spec = parse_when(b["when"]) if "when" in b else (old["kind"], dict(old["spec"]))
        spec["action"] = parse_action(b["action"], self.mods.known) if "action" in b else old["spec"]["action"]
        return kind, spec

    def _add(self, b):
        if "when" not in b or "action" not in b:
            raise ValueError("when and action are required")
        kind, spec = self._checked(b)
        enabled = b.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false")
        return {"id": self.store.schedules().add(kind, spec, enabled)}

    def _update(self, b):
        old = next((r for r in self.store.schedules().list() if r["id"] == b.get("id")), None)
        if not old:
            raise LookupError
        kind, spec = self._checked(b, old)
        enabled = b.get("enabled")
        if enabled is not None and not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false")
        self.store.schedules().update(old["id"], kind, spec, enabled)
        return {"ok": True}

    def _delete(self, b):
        self.store.schedules().delete(b.get("id"))
        return {"ok": True}

    def _quiet(self, b):
        """Quiet hours: off at start, on at end, every day."""
        if not all(isinstance(b.get(k), str) and _TIME.fullmatch(b[k]) for k in ("start", "end")):
            raise ValueError("start and end are HH:MM")
        sc = self.store.schedules()
        return {"ids": [sc.add("daily", {"at": b["start"], "action": "jumpbox off"}),
                        sc.add("daily", {"at": b["end"], "action": "jumpbox on"})]}

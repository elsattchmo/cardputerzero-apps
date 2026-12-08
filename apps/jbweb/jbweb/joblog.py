"""Job log (core): start/end a job, notes, the log, and the self-contained HTML report."""
import html
import os
import re
import time
from urllib.parse import parse_qsl, quote

from .http import Response

REPORT_ROWS = 5000   # newest rows only, so one long job can't exhaust memory
KEEP_EXPORTS = 10
STYLE = ("body{font:15px/1.4 system-ui,sans-serif;margin:2em auto;max-width:60em;padding:0 1em}"
         "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:top}"
         "tr.alert td{background:#fde8e8}tr.note td{background:#eef6ff}")


def _t(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "running"


def _tag(rel):
    """snap/tl/motion from 'day/HHMMSS-tag[-n].jpg'; '' for a deliberate untagged save."""
    m = re.search(r"/[0-9]{6}-(snap|tl|motion)", rel)
    return m.group(1) if m else ""


def report(store, job):
    """One self-contained page: inline CSS, no script. Photos are links (they work when opened from the page; a download shows the path). Every string goes through html.escape."""
    e = lambda v: html.escape(str(v), quote=True)
    items = store.log_get(job_id=job["id"], limit=REPORT_ROWS + 1)  # newest first
    cut = len(items) > REPORT_ROWS
    items = sorted(items[:REPORT_ROWS], key=lambda r: (r["ts"], r["id"]))
    rows = "".join("<tr class=\"%s\"><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
        re.sub(r"[^a-z]", "", str(r["kind"])), e(_t(r["ts"])), e(r["kind"]), e(r["who"]), e(r["text"])) for r in items)
    photos = "".join("<li>%s %s <a href=\"/api/m/camera/photo?day=%s&amp;name=%s\">%s</a></li>" % (
        e(_t(r["ts"])), e(_tag(r["text"])), e(quote(r["text"].partition("/")[0])),
        e(quote(r["text"].partition("/")[2])), e(r["text"])) for r in items if r["kind"] == "photo")
    photos = "<h2>Photos</h2><ul>%s</ul>" % photos if photos else ""
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Job %s: %s</title><style>%s</style></head><body>"
            "<h1>Job %s: %s</h1><p>Started %s. Ended %s.</p>%s%s"
            "<table><tr><th>Time</th><th>Kind</th><th>Who</th><th>Entry</th></tr>%s</table></body></html>") % (
        e(job["id"]), e(job["name"]), STYLE, e(job["id"]), e(job["name"]), e(_t(job["started"])), e(_t(job["ended"])),
        "<p>Report truncated: only the newest %d entries are shown.</p>" % REPORT_ROWS if cut else "", photos, rows)


class JobLog:
    def __init__(self, app):
        self.app, self.store = app, app.store
        app.route("GET", "/api/jobs", self._jobs)
        app.route("POST", "/api/jobs/start", self._start)
        app.route("POST", "/api/jobs/end", self._end)
        app.route("POST", "/api/jobs/note", self._note)
        app.route("GET", "/api/jobs/*/report", self._report)
        app.route("GET", "/api/log", self._log)

    def export(self):
        """The 'report export' schedule action: the running job, else the latest, to <state>/report-<id>.html."""
        job = self.store.job_current() or next(iter(self.store.jobs(1)), None)
        if not job:
            return "no job"
        path = os.path.join(os.path.dirname(os.path.abspath(self.store.path)), "report-%d.html" % job["id"])
        with open(path, "w", encoding="utf-8") as f:
            f.write(report(self.store, job))
        d = os.path.dirname(path)
        old = sorted((n for n in os.listdir(d) if re.fullmatch(r"report-[0-9]+\.html", n)),
                     key=lambda n: int(n[7:-5]))[:-KEEP_EXPORTS]
        for n in old:
            try:
                os.remove(os.path.join(d, n))
            except OSError:
                pass
        return "ok"

    def _who(self, req):
        return req.peer[0] if req.peer else "?"

    async def _jobs(self, req):
        return Response.json({"current": self.store.job_current(), "jobs": self.store.jobs(50)})

    @staticmethod
    def _text(req, key, cap):
        body = req.json()
        v = body.get(key) if isinstance(body, dict) else None
        if not isinstance(v, str) or not v.strip() or len(v) > cap:
            raise ValueError("%s: 1-%d characters" % (key, cap))
        return v.strip()

    async def _start(self, req):
        try:
            name = self._text(req, "name", 80)
        except ValueError as e:
            return Response.json({"err": str(e)}, 400)
        if self.store.job_current():
            return Response.json({"err": "a job is already running"}, 409)
        jid = self.store.job_start(name)
        self.store.log("job", "web", self._who(req), "started: " + name)
        return Response.json({"id": jid})

    async def _end(self, req):
        cur = self.store.job_current()
        if not cur:
            return Response.json({"err": "no job is running"}, 400)
        self.store.log("job", "web", self._who(req), "ended: " + cur["name"])
        self.store.job_end(cur["id"])
        return Response.json({"ok": True})

    async def _note(self, req):
        try:
            text = self._text(req, "text", 2000)
        except ValueError as e:
            return Response.json({"err": str(e)}, 400)
        self.store.log("note", "web", self._who(req), text)
        return Response.json({"ok": True})

    async def _log(self, req):
        q = dict(parse_qsl(req.query))
        try:
            job = int(q["job"]) if "job" in q else None
            limit = max(1, min(int(q.get("limit", 200)), 1000))
        except ValueError:
            return Response.json({"err": "bad job or limit"}, 400)
        return Response.json(self.store.log_get(job_id=job, limit=limit, kind=q.get("kind")))

    async def _report(self, req):
        jid = req.path.split("/")[3]
        job = self.store.job(int(jid)) if re.fullmatch(r"[0-9]{1,9}", jid) else None
        if not job:
            return Response.error(404)
        return Response(200, report(self.store, job).encode(), "text/html; charset=utf-8",
                        [("Content-Disposition", 'attachment; filename="job-%d.html"' % job["id"])])

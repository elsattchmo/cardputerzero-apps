import asyncio
import http.server
import os
import threading
import unittest

from jbweb.alerts import Alerts
from jbweb.joblog import JobLog
from jbweb.modules import Module
from tests.test_ctl import STATUS
from tests.test_modules import Base, call, jcall


class Rules(Module):
    id, title = "rules", "Rules"
    on = False

    def alert_rules(self):
        return [("hot", lambda: "too hot" if self.on else None)]


class AlertBase(Base):
    known = {"rules": ("Rules", False)}
    status = STATUS

    def loader(self, mid):
        return Rules()

    def reply(self, line):
        return (self.status if line == "status" else "OK").encode() + b"\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bat = os.path.join(self.d.name, "bat")
        os.makedirs(self.bat)
        self.mods.load()
        self.alerts = Alerts(self.app, self.mods, battery_path=self.bat, schemes=("https://", "http://127.0.0.1"))

    def bat_set(self, **kw):
        for k, v in kw.items():
            with open(os.path.join(self.bat, k), "w") as f:
                f.write(str(v))

    def fired(self):
        return [r["src"] for r in self.store.log_get(kind="alert") if r["src"] != "ntfy"]


class AlertTest(AlertBase):
    async def test_rate_limit_per_rule(self):
        a = self.alerts
        self.assertTrue(a.fire("battery", "low", now=1000))
        self.assertFalse(a.fire("battery", "low", now=1599))
        self.assertTrue(a.fire("uplink", "none", now=1599))  # another rule
        self.assertTrue(a.fire("battery", "low", now=1601))
        self.assertEqual(self.fired(), ["battery", "uplink", "battery"])
        self.assertEqual(len(a.recent), 3)

    async def test_battery_rule(self):
        self.bat_set(capacity=50, status="Discharging", current_now=-100000)
        self.alerts.evaluate(now=0)
        self.assertEqual(self.fired(), [])
        self.bat_set(capacity=10, status="Charging")
        self.alerts.evaluate(now=0)
        self.assertEqual(self.fired(), [])  # charging: no alert
        self.bat_set(status="Discharging")
        self.alerts.evaluate(now=0)
        self.assertEqual(self.fired(), ["battery"])
        self.store.set("alerts.battery_pct", 5)  # threshold is a setting
        self.alerts.last.clear()
        self.alerts.evaluate(now=1)
        self.assertEqual(self.fired(), ["battery"])

    async def test_uplink_none_for_n_minutes(self):
        self.status = STATUS.replace("uplink=wifi", "uplink=none")
        self.alerts.evaluate(now=1000)
        self.alerts.evaluate(now=1000 + 9 * 60)
        self.assertEqual(self.fired(), [])
        self.alerts.evaluate(now=1000 + 10 * 60 + 1)
        self.assertEqual(self.fired(), ["uplink"])
        self.status = STATUS  # back: the clock resets
        self.alerts.evaluate(now=5000)
        self.status = STATUS.replace("uplink=wifi", "uplink=none")
        self.alerts.evaluate(now=5001)
        self.alerts.evaluate(now=5001 + 11 * 60)
        self.assertEqual(self.fired(), ["uplink", "uplink"])

    async def test_off_by_idle(self):
        self.status = STATUS.replace("ap=1", "ap=0", 1).replace("err=wifi lost, retrying", "err=no clients for 30 min: everything off")
        self.alerts.evaluate(now=0)
        self.alerts.evaluate(now=60)
        self.assertEqual(self.fired(), ["idle_off"])
        self.status = STATUS
        self.alerts.evaluate(now=120)
        self.assertEqual(self.fired(), ["idle_off"])  # other err texts do not alert

    async def test_idle_off_pending_until_window_opens(self):
        off = STATUS.replace("ap=1", "ap=0", 1).replace("err=wifi lost, retrying", "err=no clients for 30 min: everything off")
        self.status = off
        self.alerts.evaluate(now=0)
        self.status = STATUS
        self.alerts.evaluate(now=60)
        self.status = off  # a second idle-off inside the 10 min window
        self.alerts.evaluate(now=120)
        self.assertEqual(self.fired(), ["idle_off"])
        self.alerts.evaluate(now=700)  # window open: the pending one goes out
        self.assertEqual(self.fired(), ["idle_off", "idle_off"])
        self.alerts.evaluate(now=1400)
        self.assertEqual(len(self.fired()), 2)  # once per event

    async def test_idle_off_pending_dropped_when_on_again(self):
        off = STATUS.replace("ap=1", "ap=0", 1).replace("err=wifi lost, retrying", "err=no clients for 30 min: everything off")
        self.status = off
        self.alerts.evaluate(now=0)
        self.status = STATUS
        self.alerts.evaluate(now=60)
        self.status = off
        self.alerts.evaluate(now=120)
        self.status = off.replace("ap=0", "ap=1", 1)  # on again, old err text still shown
        self.alerts.evaluate(now=700)
        self.assertEqual(self.fired(), ["idle_off"])

    async def test_restart_does_not_refire(self):
        self.status = STATUS.replace("ap=1", "ap=0", 1).replace("err=wifi lost, retrying", "err=no clients for 30 min: everything off")
        self.alerts.evaluate(now=0)
        self.assertEqual(self.fired(), ["idle_off"])
        b = Alerts(self.app, self.mods, battery_path=self.bat)  # new process, same db
        b.evaluate(now=5000)
        self.assertEqual(self.fired(), ["idle_off"])
        self.assertFalse(b.fire("idle_off", "x", now=100))  # last-fired time survived too

    async def test_module_rules_and_hub_alert(self):
        mod = self.mods.live["rules"][0]
        mod.on = True
        self.alerts.evaluate(now=0)
        self.assertEqual(self.fired(), ["rules.hot"])
        mod.hub.alert("x", "a")
        mod.hub.alert("x", "a again")  # through alerts.py: rate limited
        self.assertEqual(self.fired(), ["rules.x", "rules.hot"])
        self.alerts.last.clear()
        self.mods.disable("rules")  # module off: its rules stop at once
        self.alerts.evaluate(now=10)
        self.assertEqual(self.fired(), ["rules.x", "rules.hot"])

    async def test_ntfy_settings_api(self):
        p = self.port
        st, b = await jcall(p, "GET", "/api/alerts")
        self.assertEqual((st, b["ntfy_enabled"], b["token_set"], b["battery_pct"], b["uplink_min"]), (200, False, False, 15, 10))
        for bad in ({"ntfy_url": "http://ntfy.sh/x"}, {"ntfy_url": "ftp://x"}, {"ntfy_url": "https://a b"},
                    {"ntfy_token": "a\r\nX: y"}, {"battery_pct": 0}, {"uplink_min": "x"}, {"ntfy_enabled": "yes"}, {"nope": 1}):
            self.assertEqual((await jcall(p, "POST", "/api/alerts", bad))[0], 400, bad)
        self.assertFalse(self.store.get("alerts.ntfy_url"))
        st, _ = await jcall(p, "POST", "/api/alerts", {"ntfy_url": "https://ntfy.sh/jb", "ntfy_token": "sekret", "ntfy_enabled": True, "battery_pct": 20})
        self.assertEqual(st, 200)
        st, b = await jcall(p, "GET", "/api/alerts")
        self.assertEqual((b["ntfy_url"], b["ntfy_enabled"], b["token_set"], b["battery_pct"]), ("https://ntfy.sh/jb", True, True, 20))
        self.assertNotIn("sekret", str(b))
        await jcall(p, "POST", "/api/alerts", {"ntfy_token": ""})
        self.assertFalse((await jcall(p, "GET", "/api/alerts"))[1]["token_set"])


class Fake(http.server.BaseHTTPRequestHandler):
    got = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        Fake.got.append((self.path, dict(self.headers), self.rfile.read(n)))
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d/second" % self.server.server_address[1])
        else:
            self.send_response(200)
        self.end_headers()

    do_GET = do_PUT = do_POST

    def log_message(self, *a):
        pass


class EveryTest(AlertBase):
    async def test_fire_custom_every(self):
        self.assertTrue(self.alerts.fire("r", "t", now=0, every=60))
        self.assertFalse(self.alerts.fire("r", "t", now=59, every=60))
        self.assertTrue(self.alerts.fire("r", "t", now=61, every=60))


class NtfyTest(AlertBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        Fake.got = []
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/topic" % self.srv.server_address[1]

    async def asyncTearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        await super().asyncTearDown()

    async def wait(self, n):
        for _ in range(60):
            if len(Fake.got) >= n:
                return
            await asyncio.sleep(0.05)

    async def test_off_by_default(self):
        self.alerts.fire("battery", "low", now=0)
        await asyncio.sleep(0.2)
        self.assertEqual(Fake.got, [])

    async def test_request_built(self):
        st, _ = await jcall(self.port, "POST", "/api/alerts", {"ntfy_url": self.url, "ntfy_token": "tok", "ntfy_enabled": True})
        self.assertEqual(st, 200)
        self.alerts.fire("battery", "Battery 10%", now=0)
        await self.wait(1)
        path, hdr, body = Fake.got[0]
        self.assertEqual((path, body), ("/topic", b"Battery 10%"))
        self.assertEqual(hdr["Authorization"], "Bearer tok")
        self.assertEqual(hdr["Title"], "JumpBox: battery")

    async def test_ntfy_attachment(self):
        self.store.set("alerts.ntfy_url", self.url)
        self.store.set("alerts.ntfy_enabled", True)
        self.alerts.fire("cam.motion", "Motion", now=0, attach=("a.jpg", b"JPGimg"))
        await self.wait(1)
        await asyncio.sleep(0.2)
        self.assertEqual(len(Fake.got), 1)  # one request, not two
        path, hdr, body = Fake.got[0]
        self.assertEqual((path, body, hdr["Filename"], hdr["Message"]), ("/topic", b"JPGimg", "a.jpg", "Motion"))

    async def test_redirect_refused(self):
        self.store.set("alerts.ntfy_url", self.url.replace("/topic", "/redir"))
        self.store.set("alerts.ntfy_token", "tok")
        self.alerts._send("t", "text")
        self.assertEqual([g[0] for g in Fake.got], ["/redir"])  # the token never followed it
        self.assertIn("failed", self.store.log_get(kind="alert")[0]["text"])

    async def test_failure_logged_not_raised(self):
        self.store.set("alerts.ntfy_url", "http://127.0.0.1:1/x")
        self.store.set("alerts.ntfy_enabled", True)
        self.alerts._send("t", "text")  # nothing listens: must not raise
        self.assertIn("failed", self.store.log_get(kind="alert")[0]["text"])


class JobLogTest(Base):
    known = {}

    def loader(self, mid):
        raise AssertionError

    def reply(self, line):
        return b"OK\n"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.jl = JobLog(self.app)

    async def test_job_flow_and_report(self):
        p = self.port
        st, b = await jcall(p, "POST", "/api/jobs/start", {"name": "Site <b>A</b>"})
        self.assertEqual(st, 200)
        jid = b["id"]
        self.assertEqual((await jcall(p, "POST", "/api/jobs/start", {"name": "again"}))[0], 409)
        await jcall(p, "POST", "/api/jobs/note", {"text": "first <script>alert(1)</script>"})
        self.store.log("action", "web", "203.0.113.4", "jumpbox/on: ok")
        self.store.log("alert", "jbweb", "battery", "battery: low")
        await jcall(p, "POST", "/api/jobs/note", {"text": "last note"})
        self.assertEqual((await jcall(p, "POST", "/api/jobs/note", {"text": "x" * 2001}))[0], 400)
        self.assertEqual((await jcall(p, "POST", "/api/jobs/note", {"text": " "}))[0], 400)
        self.assertEqual((await jcall(p, "POST", "/api/jobs/end", {}))[0], 200)
        self.assertEqual((await jcall(p, "POST", "/api/jobs/end", {}))[0], 400)
        st, b = await jcall(p, "GET", "/api/jobs")
        self.assertEqual((b["current"], b["jobs"][0]["id"], b["jobs"][0]["name"]), (None, jid, "Site <b>A</b>"))
        st, rows = await jcall(p, "GET", "/api/log?kind=alert")
        self.assertEqual([r["src"] for r in rows], ["battery"])
        self.assertEqual(len((await jcall(p, "GET", "/api/log?job=%d" % jid))[1]), 6)
        for lim, n in (("-1", 1), ("0", 1), ("2", 2)):  # clamped to 1..1000; LIMIT -1 would be the whole log
            self.assertEqual(len((await jcall(p, "GET", "/api/log?job=%d&limit=%s" % (jid, lim)))[1]), n, lim)

        st, h, body = await call(p, "GET", "/api/jobs/%d/report" % jid)
        self.assertEqual(st, 200)
        self.assertEqual(h["content-disposition"], 'attachment; filename="job-%d.html"' % jid)
        self.assertTrue(h["content-type"].startswith("text/html"))
        html = body.decode()
        self.assertNotIn("<script", html)
        self.assertNotIn("<b>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        order = [html.index(x) for x in ("first &lt;script", "jumpbox/on: ok", "battery: low", "last note")]
        self.assertEqual(order, sorted(order))
        self.assertIn("<style>", html)
        self.assertEqual((await call(p, "GET", "/api/jobs/999/report"))[0], 404)

    async def test_report_lists_photos(self):
        jid = self.store.job_start("J")
        self.store.log("photo", "camera", "camera", "2026-11-27/101500-motion.jpg", jid)
        self.store.log("photo", "camera", "camera", "2026-11-27/<b>x</b>.jpg", jid)
        html = (await call(self.port, "GET", "/api/jobs/%d/report" % jid))[2].decode()
        self.assertIn("Photos", html)
        self.assertIn("/api/m/camera/photo?day=2026-11-27&amp;name=101500-motion.jpg", html)
        self.assertIn("motion", html)
        self.assertIn("2026-11-27/101500-motion.jpg", html)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertNotIn("<b>x", html)
        self.assertNotIn("data:", html)

    async def test_bad_job_ids_are_404(self):
        for i in ("99999999999999999999", "abc", "0"):
            self.assertEqual((await call(self.port, "GET", "/api/jobs/%s/report" % i))[0], 404, i)

    async def test_report_row_cap(self):
        import jbweb.joblog as jl
        jid = self.store.job_start("J")
        for i in range(5):
            self.store.log("note", "web", "x", "note-%d" % i)
        old, jl.REPORT_ROWS = jl.REPORT_ROWS, 3
        try:
            html = (await call(self.port, "GET", "/api/jobs/%d/report" % jid))[2].decode()
        finally:
            jl.REPORT_ROWS = old
        self.assertIn("truncated", html)
        self.assertTrue("note-4" in html and "note-3" in html and "note-0" not in html)
        self.assertNotIn("truncated", (await call(self.port, "GET", "/api/jobs/%d/report" % jid))[2].decode())

    async def test_export_keeps_ten_newest(self):
        for i in range(12):
            jid = self.store.job_start("J%d" % i)
            self.assertEqual(self.jl.export(), "ok")
            self.store.job_end(jid)
        names = sorted(n for n in os.listdir(self.d.name) if n.startswith("report-"))
        self.assertEqual(len(names), 10)
        self.assertIn("report-12.html", names)
        self.assertNotIn("report-2.html", names)

    async def test_export_writes_report(self):
        self.assertEqual(self.jl.export(), "no job")
        jid = self.store.job_start("J")
        self.store.log("note", "web", "x", "n")
        self.assertEqual(self.jl.export(), "ok")
        path = os.path.join(self.d.name, "report-%d.html" % jid)
        self.assertIn("n", open(path).read())


if __name__ == "__main__":
    unittest.main()

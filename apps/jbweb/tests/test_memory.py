import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIT = os.path.join(ROOT, "packaging", "jbwebd.service")

# 6 parallel bad logins against a real App + Auth, VmRSS before/after (kB) as JSON
LOGINS = r"""
import asyncio, json, os, sys, tempfile
from jbweb.auth import Auth, hash_pw
from jbweb.config import Config, write_password
from jbweb.ctl import Ctl
from jbweb.server import App
from jbweb.store import Store
from tests.test_server import STATIC, raw

def rss():
    with open("/proc/self/status") as f:
        return next(int(l.split()[1]) for l in f if l.startswith("VmRSS:"))

async def main():
    d = tempfile.mkdtemp()
    cfg = Config(d, d, d, os.path.join(d, "jb"), port=0)
    store = Store(cfg.db_path)
    app = App(store, Ctl(cfg.jumpbox_ctl), None, STATIC, cfg)
    Auth(app, store, cfg)
    write_password(cfg.password_path, hash_pw("correct horse"))
    await app.start()

    async def bad(i):
        body = b'{"password":"nope"}'
        req = (b"POST /api/login HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
               b"X-Forwarded-For: 9.9.9.%d\r\nContent-Length: %d\r\n\r\n" % (i, len(body))) + body
        return (await raw(app.port, req, timeout=60))[0]
    await bad(100)  # warm up: first scrypt, lazy imports
    before = rss()
    sts = await asyncio.gather(*(bad(i) for i in range(6)))
    print(json.dumps({"before": before, "after": rss(), "sts": sorted(sts)}))

asyncio.run(main())
"""


def unit_env():
    """Environment= lines of the shipped unit, as a dict."""
    env = {}
    with open(UNIT) as f:
        for line in f:
            if line.startswith("Environment="):
                k, _, v = line.strip()[len("Environment="):].partition("=")
                env[k] = v
    return env


class MemoryTest(unittest.TestCase):
    def test_unit_sets_malloc_env(self):
        self.assertEqual(unit_env(), {"MALLOC_ARENA_MAX": "2", "MALLOC_MMAP_THRESHOLD_": "131072"})

    @unittest.skipUnless(sys.platform.startswith("linux"), "VmRSS and glibc malloc tunables are Linux-only")
    def test_parallel_bad_logins_rss_bounded(self):
        out = subprocess.run([sys.executable, "-c", LOGINS], cwd=ROOT, env=dict(os.environ, **unit_env()),
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(r["sts"], [401] * 5 + [429])  # one scrypt runs, 4 wait, the 6th is turned away
        self.assertLess(r["after"] - r["before"], 4096, r)  # without the unit's malloc env: about +80 MB

    def test_urllib_request_not_loaded_at_startup(self):
        code = ("import sys, jbweb.server, jbweb.auth, jbweb.alerts, jbweb.sched, jbweb.joblog, jbweb.power, "
                "jbweb.modules, jbweb.modules.jumpbox, jbweb.modules.health, jbweb.modules.reach, "
                "jbweb.modules.location, jbweb.modules.maint; print('urllib.request' in sys.modules)")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "False", out.stderr)


if __name__ == "__main__":
    unittest.main()

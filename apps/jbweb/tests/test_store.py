import os
import tempfile
import unittest

from jbweb.store import Store


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "jbweb.db")
        self.s = Store(self.path)

    def tearDown(self):
        self.d.cleanup()

    def test_settings_roundtrip(self):
        self.assertIsNone(self.s.get("a"))
        self.assertEqual(self.s.get("a", 7), 7)
        for v in (1, "x", [1, 2], {"k": True}, None, 1.5):
            self.s.set("a", v)
            self.assertEqual(self.s.get("a"), v)
        self.s.set("a", 2)
        self.assertEqual(Store(self.path).get("a"), 2)  # persisted

    def test_wal(self):
        mode = self.s._db.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode, "wal")

    def test_hist_downsample(self):
        for i in range(1000):
            self.s.hist_add("cpu", 1000.0 + i, float(i))
        self.s.hist_add("other", 1000.0, 99.0)
        pts = self.s.hist_get("cpu", 0)
        self.assertLessEqual(len(pts), 300)
        self.assertGreater(len(pts), 100)
        self.assertEqual(pts, sorted(pts))
        self.assertAlmostEqual(sum(v for _, v in pts) / len(pts), 499.5, delta=5)
        self.assertEqual(len(self.s.hist_get("cpu", 1990.0)), 10)  # small: raw
        self.assertEqual(len(self.s.hist_get("cpu", 0, max_points=10)), 10)
        self.assertEqual(self.s.hist_get("none", 0), [])

    def test_prune_retention(self):
        for i in range(10):
            self.s.hist_add("a", float(i), 1.0)
            self.s.hist_add("b", float(i), 1.0)
        # retention is seconds back from now
        self.s.hist_prune({"a": 3.0}, max_bytes=10**9, now=9.0)
        self.assertEqual([t for t, _ in self.s.hist_get("a", 0)], [6.0, 7.0, 8.0, 9.0])
        self.assertEqual(len(self.s.hist_get("b", 0)), 10)

    def test_hist_add_many(self):
        self.s.hist_add_many([("a", 1.0, 1.0), ("b", 2.0, 2.0)])
        self.assertEqual((self.s.hist_get("a", 0), self.s.hist_get("b", 0)), ([(1.0, 1.0)], [(2.0, 2.0)]))
        with self.assertRaises(Exception):
            self.s.hist_add_many([("a", 3.0, 3.0), ("a", 4.0, None)])
        self.assertEqual(self.s.hist_get("a", 0), [(1.0, 1.0)])  # all or nothing

    def test_prune_size(self):
        for i in range(20000):
            self.s.hist_add("s%d" % (i % 3), float(i), float(i))
        self.s.hist_prune({}, max_bytes=300_000)
        self.assertLessEqual(os.path.getsize(self.path), 300_000)
        left = self.s.hist_get("s0", 0, max_points=10**6)
        self.assertGreater(len(left), 0)
        self.assertGreater(left[0][0], 0)  # oldest were dropped
        self.assertEqual(left[-1][0], 19998.0)  # newest kept

    def test_hist_bad_max_points(self):
        with self.assertRaises(ValueError):
            self.s.hist_get("a", 0, max_points=0)

    def test_prune_size_counts_log(self):
        for i in range(3000):
            self.s.log("info", "me", "web", "y" * 200)
        self.s.hist_prune({}, max_bytes=300_000)
        self.assertLessEqual(os.path.getsize(self.path), 300_000)
        self.assertGreater(len(self.s.log_get()), 0)
        self.assertLess(len(self.s.log_get(limit=10**6)), 3000)

    def test_open_closes_stale_job(self):
        j = self.s.job_start("crashed")
        s2 = Store(self.path)
        self.assertIsNone(s2.job_current())
        self.assertIsNotNone(s2._db.execute("SELECT ended FROM jobs WHERE id=?", (j,)).fetchone()[0])

    def test_creates_dir_and_private_files(self):
        p = os.path.join(self.d.name, "a", "b", "x.db")
        s = Store(p)
        s.set("k", 1)
        for f in (p, p + "-wal", p + "-shm"):
            if os.path.exists(f):
                self.assertEqual(os.stat(f).st_mode & 0o077, 0, f)

    def test_jobs_and_log(self):
        self.assertIsNone(self.s.job_current())
        lid = self.s.log("info", "me", "web", "no job")
        self.assertIsNone(self.s.log_get()[0]["job_id"])
        j = self.s.job_start("scan")
        self.assertEqual(self.s.job_current()["id"], j)
        self.assertEqual(self.s.job_current()["name"], "scan")
        self.s.log("info", "me", "web", "in job")
        self.s.log("info", "me", "web", "explicit", job_id=999)
        self.s.job_end(j)
        self.assertIsNone(self.s.job_current())
        self.assertEqual([r["text"] for r in self.s.log_get(job_id=j)], ["in job"])
        self.assertEqual(len(self.s.log_get()), 3)
        self.assertEqual(len(self.s.log_get(limit=2)), 2)
        self.assertGreater(self.s.log_get()[0]["id"], lid)  # newest first

    def test_sessions(self):
        ss = self.s.sessions()
        ss.put("tok", "csrf1", expires=2000.0)
        self.assertEqual(ss.get("tok", now=1000.0)["csrf"], "csrf1")
        self.assertIsNone(ss.get("other", now=1000.0))
        self.assertIsNone(ss.get("tok", now=2000.0))  # expired
        raw = self.s._db.execute("SELECT * FROM sessions").fetchall()
        self.assertNotIn("tok", repr([tuple(r) for r in raw]))  # hashed at rest
        ss.put("t2", "c", expires=5000.0)
        self.assertEqual(ss.expire(now=3000.0), 1)
        self.assertIsNotNone(ss.get("t2", now=3000.0))
        ss.delete("t2")
        self.assertIsNone(ss.get("t2", now=3000.0))

    def test_schedules(self):
        sc = self.s.schedules()
        self.assertEqual(sc.list(), [])
        i = sc.add("reboot", {"at": "03:00"})
        j = sc.add("ping", {"every": 60}, enabled=False)
        rows = sc.list()
        self.assertEqual([r["id"] for r in rows], [i, j])
        self.assertEqual(rows[0]["spec"], {"at": "03:00"})
        self.assertTrue(rows[0]["enabled"])
        self.assertFalse(rows[1]["enabled"])
        sc.update(j, enabled=True, spec={"every": 30})
        self.assertEqual(sc.list()[1]["spec"], {"every": 30})
        self.assertTrue(sc.list()[1]["enabled"])
        sc.delete(i)
        self.assertEqual([r["id"] for r in sc.list()], [j])

    def test_schedule_update_is_atomic(self):
        sc = self.s.schedules()
        i = sc.add("daily", {"at": "03:00"})
        with self.assertRaises(TypeError):  # spec can't be serialised: kind must not change either
            sc.update(i, kind="every", spec=object())
        self.assertEqual(sc.list()[0]["kind"], "daily")
        self.assertEqual(sc.update(i, kind="every", spec={"min": 5}), 1)
        self.assertEqual(sc.update(999, enabled=False), 0)

    def test_log_get_kind(self):
        self.s.log("note", "web", "x", "a")
        self.s.log("alert", "jbweb", "x", "b")
        self.assertEqual([r["text"] for r in self.s.log_get(kind="alert")], ["b"])

    def test_prune_trims_log_with_hist(self):
        for i in range(500):
            self.s.hist_add("s", float(i), 1.0)
        for i in range(2000):
            self.s.log("note", "web", "x", "x" * 1000)
        self.s.hist_prune({}, max_bytes=1_200_000, now=1000.0)
        self.assertGreater(len(self.s.hist_get("s", 0, 10000)), 0)  # a huge log must not wipe history
        self.assertGreater(self.s._q("SELECT MIN(id) FROM log")[0][0], 1)  # oldest log rows went


if __name__ == "__main__":
    unittest.main()

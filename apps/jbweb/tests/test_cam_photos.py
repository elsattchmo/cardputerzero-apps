import os
import tempfile
import time
import unittest
from unittest import mock

from jbweb.cam.photos import Photos
from jbweb.store import Store

MB = 1024 * 1024
T0 = time.mktime((2026, 11, 27, 12, 0, 0, 0, 0, -1))


class PhotosTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.d.name, "photos")
        self.store = Store(os.path.join(self.d.name, "jbweb.db"))
        self.alerts = []
        self.now = T0
        self.free = 10 * 1024 * MB
        self.cap = 100
        self.p = Photos(self.root, lambda: self.cap, self.store,
                        lambda k, t: self.alerts.append(k),
                        clock=lambda: self.now, free_fn=lambda _p: self.free)

    def tearDown(self):
        self.d.cleanup()

    def test_save_names_and_mode(self):
        a = self.p.save(b"x", "snap", None)
        b = self.p.save(b"x", "snap", None)
        c = self.p.save(b"x", "", None)
        self.assertEqual(a, "2026-11-27/120000-snap.jpg")
        self.assertEqual(b, "2026-11-27/120000-snap-2.jpg")
        self.assertEqual(c, "2026-11-27/120000.jpg")
        day, name = a.split("/")
        self.assertEqual(os.stat(self.p.path(day, name)).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.join(self.root, day)).st_mode & 0o777, 0o700)
        self.assertEqual(os.listdir(os.path.join(self.root, day)).__len__(), 3)  # no temp left

    def test_name_rules(self):
        self.p.save(b"x", "snap", None)
        os.symlink("/etc/passwd", os.path.join(self.root, "2026-11-27", "120001.jpg"))
        os.symlink(os.path.join(self.root, "2026-11-27", "120000-snap.jpg"),
                   os.path.join(self.root, "2026-11-27", "120002.jpg"))
        for day, name in (("2026-11-27", "../x"), ("2026-11-27", "/etc/passwd"),
                          ("2026-11-27/../..", "x.jpg"), ("2026-1-1", "120000.jpg"),
                          ("2026-11-27", "120001.jpg"), ("2026-11-27", "120002.jpg"),
                          ("2026-11-27\n", "120000-snap.jpg"), ("2026-11-27", "120000-snap.jpg\n")):
            with self.assertRaises(ValueError, msg=(day, name)):
                self.p.path(day, name)
        self.assertTrue(self.p.path("2026-11-27", "120000-snap.jpg").endswith("120000-snap.jpg"))
        with self.assertRaises(FileNotFoundError):
            self.p.path("2026-11-27", "999999.jpg")

    def test_cap_prunes_oldest(self):
        self.cap = 1
        names = []
        for i in range(5):
            self.now = T0 + i
            names.append(self.p.save(b"x" * (400 * 1024), "tl", None))
        left = [f"{d}/{n}" for d in self.p.days() for n in (x["name"] for x in self.p.list(d))]
        self.assertEqual(sorted(left), sorted(names[-2:]))  # 2 x 400 KB fit under 1 MB

    def test_prune_removes_empty_days(self):
        self.p.save(b"x" * MB, "tl", None)
        self.now += 86400
        self.cap = 1
        self.p.save(b"x", "tl", None)
        self.assertEqual(self.p.days(), ["2026-11-28"])

    def test_free_space_floor(self):
        self.free = 100 * MB
        self.assertIsNone(self.p.save(b"x", "snap", None))
        self.assertIsNone(self.p.save(b"x", "snap", None))
        self.assertEqual(self.alerts, ["camera.disk", "camera.disk"])
        n = lambda: len(self.store._q("SELECT 1 FROM log WHERE kind='camera'"))
        self.assertEqual(n(), 1)  # once per episode
        self.assertEqual(self.p.days(), [])
        self.free = 10 * 1024 * MB
        self.assertIsNotNone(self.p.save(b"x", "snap", None))
        self.free = 100 * MB
        self.assertIsNone(self.p.save(b"x", "snap", None))
        self.assertEqual(n(), 2)

    def test_floor_prunes_to_cap_then_saves(self):
        old = [self.p.save(b"x" * (400 * 1024), "tl", None) for _ in range(3)]
        oldest = self.p.path(*old[0].split("/"))
        self.p._free = lambda _p: 100 * MB if os.path.exists(oldest) else 10 * 1024 * MB
        self.cap = 1  # the cap was lowered: pruning to it frees the space
        self.assertIsNotNone(self.p.save(b"x", "snap", None))
        self.assertFalse(os.path.exists(oldest))
        self.assertEqual(self.alerts, [])
        self.p._free = lambda _p: 100 * MB  # pruning can't help: still refused and alerted
        self.assertIsNone(self.p.save(b"x", "snap", None))
        self.assertEqual(self.alerts, ["camera.disk"])

    def test_failed_save_leaves_nothing(self):
        class Boom:
            pass
        with self.assertRaises(TypeError):
            self.p.save(Boom(), "snap", None)
        self.assertEqual([f for _, _, fs in os.walk(self.root) for f in fs], [])

    def test_job_link_row(self):
        job = self.store.job_start("timelapse")
        n = self.p.save(b"x", "tl", job)
        self.p.save(b"x", "tl", None)
        rows = self.store._q("SELECT kind,who,src,text,job_id FROM log WHERE kind='photo'")
        self.assertEqual([tuple(r) for r in rows], [("photo", "camera", "camera", n, job)])

    def test_days_and_list_order(self):
        for dt, tag in ((0, "snap"), (5, "motion"), (86400, "tl")):
            self.now = T0 + dt
            self.p.save(b"abc", tag, None)
        self.assertEqual(self.p.days(), ["2026-11-28", "2026-11-27"])
        got = self.p.list("2026-11-27")
        self.assertEqual([g["name"] for g in got], ["120005-motion.jpg", "120000-snap.jpg"])
        self.assertEqual(got[0]["tag"], "motion")
        self.assertEqual(got[0]["bytes"], 3)
        self.assertEqual(got[0]["time"], "12:00:05")
        self.assertEqual(self.p.list("2030-01-01"), [])
        with self.assertRaises(ValueError):
            self.p.list("../x")

    def test_delete(self):
        n = self.p.save(b"x", "snap", None)
        d, f = n.split("/")
        self.p.delete(d, f)
        with self.assertRaises(FileNotFoundError):
            self.p.path(d, f)
        with self.assertRaises(ValueError):
            self.p.delete("..", f)

    def test_leftover_temp_pruned_and_not_blocking(self):
        ddir = os.path.join(self.root, "2026-11-20")
        os.makedirs(ddir)
        open(os.path.join(ddir, ".tmp-1-1-ab"), "wb").write(b"x")
        self.p.prune()
        self.assertFalse(os.path.exists(ddir))
        today = os.path.join(self.root, "2026-11-27")
        os.makedirs(today)
        for old in (f".tmp-{os.getpid()}-{__import__('threading').get_ident()}", ".tmp-1-1"):
            open(os.path.join(today, old), "wb").write(b"x")
        self.assertIsNotNone(self.p.save(b"x", "snap", None))

    def test_fsync_before_replace(self):
        calls = []
        rfs, rrep = os.fsync, os.replace
        with mock.patch("os.fsync", side_effect=lambda fd: (calls.append("fsync"), rfs(fd))[1]),                 mock.patch("os.replace", side_effect=lambda a, b: (calls.append("replace"), rrep(a, b))[1]):
            self.p.save(b"x", "snap", None)
        self.assertEqual(calls[:2], ["fsync", "replace"])

    def test_bad_tag(self):
        with self.assertRaises(ValueError):
            self.p.save(b"x", "../x", None)

    def test_unicode_digits_refused(self):
        with self.assertRaises(ValueError):
            self.p.path("٢026-11-27", "120000.jpg")
        with self.assertRaises(ValueError):
            self.p.path("2026-11-27", "١٢٠٠٠٠.jpg")

    def test_symlinked_day_refused(self):
        os.symlink(self.d.name, os.path.join(self.root, "2026-11-27"))
        self.assertIsNone(self.p.save(b"x", "snap", None))
        self.assertEqual(os.listdir(self.d.name).count("120000-snap.jpg"), 0)

    def test_oserror_returns_none_and_logs(self):
        with mock.patch("os.replace", side_effect=OSError(28, "full")):
            self.assertIsNone(self.p.save(b"x", "snap", None))
        self.assertEqual([f for _, _, fs in os.walk(self.root) for f in fs], [])
        self.assertEqual(len(self.store._q("SELECT 1 FROM log WHERE kind='camera'")), 1)

    def test_list_same_second_newest_first(self):
        self.p.save(b"x", "snap", None)
        self.p.save(b"x", "snap", None)
        self.p.save(b"x", "snap", None)
        self.assertEqual([g["name"] for g in self.p.list("2026-11-27")],
                         ["120000-snap-3.jpg", "120000-snap-2.jpg", "120000-snap.jpg"])


if __name__ == "__main__":
    unittest.main()

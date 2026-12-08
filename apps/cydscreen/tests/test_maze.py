"""The maze easter egg."""
import os
import sys
import time
import unittest
from collections import deque

try:
    import numpy as np
except ImportError:  # cydmaze needs it too: a bare machine skips this module
    raise unittest.SkipTest("needs numpy")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
import cydmaze as m  # noqa: E402


class Maze(unittest.TestCase):
    def test_maze_reachable(self):
        g = m.gen_maze(8, 6, 1)
        self.assertEqual((len(g), len(g[0])), (13, 17))
        self.assertTrue(all(g[0]) and all(g[-1]) and all(r[0] and r[-1] for r in g))
        seen, q = {(1, 1)}, deque([(1, 1)])
        while q:
            x, y = q.popleft()
            for dx, dy in m.DIRS:
                n = (x + dx, y + dy)
                if g[n[1]][n[0]] == 0 and n not in seen:
                    seen.add(n)
                    q.append(n)
        self.assertEqual(len(seen), sum(r.count(0) for r in g))

    def test_maze_seeded(self):
        self.assertEqual(m.gen_maze(8, 6, 1), m.gen_maze(8, 6, 1))
        self.assertNotEqual(m.gen_maze(8, 6, 1), m.gen_maze(8, 6, 2))

    def test_frame_size(self):
        self.assertEqual(len(m.Maze(1).frame()), 2 * 320 * 240)

    def test_raycast_wall_ahead(self):
        g = [[1] * 8, [1, 0, 0, 0, 0, 0, 0, 1], [1] * 8]
        c = m.RW // 2
        near = m.cast(g, 6.0, 1.5, 0.0)[0]
        far = m.cast(g, 4.0, 1.5, 0.0)[0]
        self.assertGreater(m.wall_h(near[c]), m.wall_h(far[c]))

    def test_cast_wall_x(self):
        g = [[1] * 8, [1, 0, 0, 0, 0, 0, 0, 1], [1] * 8]
        dist, side, wx = m.cast(g, 4.0, 1.5, 0.0)
        self.assertAlmostEqual(wx[m.RW // 2], 0.5, delta=0.05)   # straight at the end wall's centre
        self.assertTrue(((wx >= 0) & (wx < 1)).all())
        dist, side, wx = m.cast(g, 4.3, 1.5, 1.0)   # at a side wall, at an angle
        self.assertTrue(((wx >= 0) & (wx < 1)).all())

    def test_textures_ours_and_shaped(self):
        t = m.make_textures()
        self.assertEqual(sorted(t), ["ceiling", "floor", "wall"])
        for a in t.values():
            self.assertEqual((a.shape, a.dtype), ((m.TEX, m.TEX, 3), np.uint8))
            self.assertGreater(len(np.unique(a.reshape(-1, 3), axis=0)), 8)   # patterned and noisy, not flat
        u = m.make_textures(0)
        self.assertTrue(all((t[k] == u[k]).all() for k in t))
        self.assertFalse((m.make_textures(1)["wall"] == t["wall"]).all())

    def test_frame_textured(self):
        mz = m.Maze(1)
        mz.grid = [[1] * 8, [1, 0, 0, 0, 0, 0, 0, 1], [1] * 8]
        mz.x, mz.y, mz.ang = 5.5, 1.5, 0.0   # the end wall 1.5 ahead
        f = mz.frame()
        self.assertEqual(len(f), 320 * 240 * 2)
        a = np.frombuffer(f, "<u2").reshape(240, 320)
        mid = a[120, 100:220]   # across the wall: the texture, not one flat colour
        self.assertGreater(len(set(mid.tolist())), 3)
        self.assertTrue((mid[:-2:2] != mid[2::2]).any())   # neighbouring columns (at 160 wide) differ
        self.assertGreater(len(set(a[100:140, 160].tolist())), 2)   # and down a column (mortar)
        self.assertGreater(len(set(a[230, :].tolist())), 3)   # the floor is textured too

    def test_frame_pixels_doubled(self):
        """0.18.3: each 160x120 pixel is a 2x2 block (the uint32 atlas and the row repeat)."""
        mz = m.Maze(2)
        mz.step(0.7)
        a = np.frombuffer(mz.frame(), "<u2").reshape(240, 320)
        self.assertTrue((a[0::2] == a[1::2]).all() and (a[:, 0::2] == a[:, 1::2]).all())

    def test_walk_reaches_end_and_regenerates(self):
        mz = m.Maze(3)
        first = mz.grid
        for _ in range(20000):
            mz.step(0.05)
            if mz.grid is not first:
                break
        self.assertIsNot(mz.grid, first)

    def test_tapcounter(self):
        t = m.TapCounter()
        self.assertEqual([t.tap(x) for x in (0, .5, 1, 1.5, 2.0)], [False] * 4 + [True])
        t = m.TapCounter()
        self.assertFalse(any(t.tap(4 * i) for i in range(10)))

    def test_frame_speed(self):
        mz = m.Maze(1)
        t0 = time.perf_counter()
        for _ in range(10):
            mz.step(0.1)
            mz.frame()
        self.assertLess(time.perf_counter() - t0, 1.0)


if __name__ == "__main__":
    unittest.main()

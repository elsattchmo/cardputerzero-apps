"""The easter egg: a raycast maze that walks itself along the right-hand wall, in the spirit of the old 3D maze
screensavers but our own look: slate-blue brick walls, stone floor tiles and a dark panelled ceiling, all drawn
procedurally here (make_textures), floor-cast, with fog; raycast at 160x120 and doubled to 320x240 RGB565 LE."""
import math
import random

import numpy as np

RW, RH = 160, 120
COLS, ROWS = 8, 6
SPEED, TURN = 1.6, 3.2   # cells/s, rad/s
MAXD = 24                # DDA steps; further walls are lost in the fog
FOV = 0.66
DIRS = ((1, 0), (0, 1), (-1, 0), (0, -1))   # E S W N: y grows downwards, so +1 is a right turn


def gen_maze(cols, rows, seed):
    """(2*rows+1) x (2*cols+1) grid, 1 = wall, 0 = open; a perfect maze (iterative recursive backtracker)."""
    rng = random.Random(seed)
    g = [[1] * (2 * cols + 1) for _ in range(2 * rows + 1)]
    g[1][1] = 0
    stack = [(1, 1)]
    while stack:
        x, y = stack[-1]
        nb = [(x + dx * 2, y + dy * 2, dx, dy) for dx, dy in DIRS
              if 0 < x + dx * 2 < 2 * cols and 0 < y + dy * 2 < 2 * rows and g[y + dy * 2][x + dx * 2]]
        if not nb:
            stack.pop()
            continue
        nx, ny, dx, dy = rng.choice(nb)
        g[y + dy][x + dx] = g[ny][nx] = 0
        stack.append((nx, ny))
    return g


def _rays(ang, n):
    """Each column's ray direction, its forward component 1 (so distance along it is the perpendicular distance)."""
    dx, dy = math.cos(ang), math.sin(ang)
    cam = np.linspace(-1, 1, n, endpoint=False) + 1 / n
    return dx - dy * FOV * cam, dy + dx * FOV * cam


def cast(grid, px, py, ang, n=RW):
    """One ray per column, left to right: (perpendicular distance, side, wall_x) arrays; side 0 = hit an E/W face,
    1 = N/S; wall_x in [0, 1) = where along the face."""
    g = np.asarray(grid, np.int8)
    gw, flat = g.shape[1], g.ravel()
    rx, ry = _rays(ang, n)
    rx = np.where(np.abs(rx) < 1e-9, 1e-9, rx)
    ry = np.where(np.abs(ry) < 1e-9, 1e-9, ry)
    mx, my = int(px), int(py)
    ddx, ddy = np.abs(1 / rx), np.abs(1 / ry)
    sx, sy = np.where(rx < 0, -1, 1), np.where(ry < 0, -gw, gw)   # steps in the flat grid
    tx = np.where(rx < 0, px - mx, mx + 1 - px) * ddx
    ty = np.where(ry < 0, py - my, my + 1 - py) * ddy
    cell = np.full(n, my * gw + mx)
    dist, side, live = np.full(n, float(MAXD)), np.zeros(n, bool), np.ones(n, bool)
    for _ in range(MAXD):   # 0.18.3: in place, a ray stops where it hits (fewer, cheaper steps than before)
        stepx = tx < ty
        d = np.minimum(tx, ty)
        cell += np.where(stepx, sx, sy) * live
        np.add(tx, ddx, out=tx, where=stepx)
        np.add(ty, ddy, out=ty, where=~stepx)
        hit = live & (flat.take(cell, mode="clip") == 1)
        np.copyto(dist, d, where=hit)
        np.copyto(side, ~stepx, where=hit)
        live &= ~hit
        if not live.any():
            break
    wx = np.where(side, px + dist * rx, py + dist * ry)
    return dist, side.astype(int), wx - np.floor(wx)


def wall_h(dist):
    return RH / np.maximum(dist, 0.05)


def _rgb565(a):
    a = a.astype(np.uint16)
    return ((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)


TEX = 64
SHADES = 32   # fog/shading levels baked into the RGB565 atlas
WALL_H = 2.2   # walls lower than the view, so the ceiling and floor show even up close


def make_textures(seed=0):
    """Our own procedural textures, uint8 (TEX, TEX, 3): "wall" slate-blue bricks (4 x 4 a tile, every other row
    offset half a brick, each brick its own tint, a lit top edge, a shadowed foot, mortar), "floor" 2 x 2 grey-green
    stone slabs, "ceiling" dark navy panels with lit seams; all with a little noise."""
    r = np.random.default_rng(seed)
    y, x = np.mgrid[0:TEX, 0:TEX]
    noise = r.normal(0, 1, (3, TEX, TEX, 1))

    row = y // 16
    bx = (x + (row % 2) * 8) % TEX // 16
    tint = r.uniform(0.82, 1.12, (4, 4, 1))[row, bx]
    by, bxx = y % 16, (x + (row % 2) * 8) % 16
    wall = np.array((74, 104, 140)) * tint + noise[0] * 7
    wall = np.where((by == 1)[..., None], wall * 1.18, wall)
    wall = np.where((by == 14)[..., None], wall * 0.78, wall)
    wall = np.where(((by == 15) | (bxx == 0))[..., None], np.array((40, 42, 48)) + noise[0] * 4, wall)

    slab = r.uniform(0.85, 1.1, (2, 2, 1))[y // 32, x // 32]
    floor = np.array((70, 84, 74)) * slab + noise[1] * 6 + r.uniform(-8, 8, (8, 8, 1)).repeat(8, 0).repeat(8, 1)
    floor = np.where(((y % 32 == 0) | (x % 32 == 0))[..., None], np.array((30, 34, 32)), floor)

    ceil = np.array((30, 36, 66)) + noise[2] * 4
    ceil = np.where(((y % 16 == 0) | (x % 16 == 0))[..., None], np.array((58, 66, 104)), ceil)
    ceil = np.where(((y % 16 == 8) & (x % 16 == 8))[..., None], np.array((150, 160, 190)), ceil)   # a lamp a panel
    return {k: np.clip(v, 0, 255).astype(np.uint8) for k, v in (("wall", wall), ("floor", floor), ("ceiling", ceil))}


def _fog(d):
    return np.clip(1.1 - d / 7, 0.12, 1)


_T = make_textures()
# flat atlas: [texture (wall, floor, ceiling), shade, v, u] -> RGB565, so a frame is one gather
_ATLAS = _rgb565(np.stack([_T[k] for k in ("wall", "floor", "ceiling")])[:, None].astype(float)
                 * np.linspace(0, 1, SHADES)[None, :, None, None, None]).ravel()
_off = np.arange(RH)[:, None] - RH / 2 + 0.5   # rows from the horizon
_DROW = np.minimum(RH / (2 * WALL_H * np.abs(_off)), MAXD)   # the floor/ceiling distance of each row, (RH, 1)
_FC = np.where(_off > 0, 1, 2) * SHADES + np.rint(_fog(_DROW) * (SHADES - 1)).astype(int)   # texture * SHADES + shade
# 0.18.3: Maze.frame's precomputed parts. The ceiling mirrors the floor (the same row distances), so the floor-cast
# runs on the bottom half only; an atlas entry is the pixel twice (uint32), so a gather doubles the width.
_FCB = (_FC * TEX * TEX).astype(np.int32)
_ABSOFF, _OFF32 = np.abs(_off), _off.astype(np.float32)
_DROWT = _DROW[RH // 2:]   # the floor rows' distances
_ATLAS2 = _ATLAS.astype("<u4") * 0x10001


class Maze:
    def __init__(self, seed=None):
        self.rng = random.Random(seed)
        self._new()

    def _new(self):
        self.grid = gen_maze(COLS, ROWS, self.rng.getrandbits(32))
        self.cell, self.d = (1, 1), 0
        self.x, self.y, self.ang = 1.5, 1.5, 0.0
        self.todo = None   # ("turn", target angle) or ("move", target x, y)
        self.goal = (2 * COLS - 1, 2 * ROWS - 1)

    def _open(self, c, d):
        return self.grid[c[1] + DIRS[d][1]][c[0] + DIRS[d][0]] == 0

    def step(self, dt):
        while dt > 1e-9:
            if self.todo is None:
                if self.cell == self.goal:
                    self._new()
                    return
                for turn in (1, 0, -1, 2):   # right-hand rule: right, straight, left, back
                    nd = (self.d + turn) % 4
                    if self._open(self.cell, nd):
                        break
                if nd != self.d:
                    self.d = nd
                self.todo = ("turn", nd * math.pi / 2)
            if self.todo[0] == "turn":
                delta = (self.todo[1] - self.ang + math.pi) % (2 * math.pi) - math.pi
                t = abs(delta) / TURN
                if t <= dt:
                    self.ang, dt = self.ang + delta, dt - t
                    self.cell = (self.cell[0] + DIRS[self.d][0] * 2, self.cell[1] + DIRS[self.d][1] * 2)
                    self.todo = ("move", self.cell[0] + .5, self.cell[1] + .5)
                else:
                    self.ang += math.copysign(TURN * dt, delta)
                    return
            else:
                dx, dy = self.todo[1] - self.x, self.todo[2] - self.y
                dist = math.hypot(dx, dy)
                if dist / SPEED <= dt:
                    self.x, self.y, dt, self.todo = self.todo[1], self.todo[2], dt - dist / SPEED, None
                else:
                    self.x, self.y = self.x + dx / dist * SPEED * dt, self.y + dy / dist * SPEED * dt
                    return

    def frame(self):
        dist, side, wx = cast(self.grid, self.x, self.y, self.ang)
        h = wall_h(dist * WALL_H)
        shade = np.rint(_fog(dist) * np.where(side, 0.7, 1) * (SHADES - 1)).astype(np.int32)   # N/S faces shaded
        wv = np.clip((_OFF32 * (TEX / h).astype(np.float32) + TEX / 2).astype(np.int32), 0, TEX - 1)   # (RH, RW)
        wall = wv * TEX + (shade * TEX * TEX + (wx * TEX).astype(np.int32))
        rx, ry = _rays(self.ang, RW)
        fu = ((self.x + _DROWT * rx) * TEX).astype(np.int32) & (TEX - 1)   # floor-cast: the floor rows' world spots
        fv = ((self.y + _DROWT * ry) * TEX).astype(np.int32) & (TEX - 1)
        uv = fv * TEX + fu
        idx = np.where(_ABSOFF < h / 2, wall, np.concatenate((uv[::-1], uv)) + _FCB)
        return np.repeat(_ATLAS2[idx], 2, axis=0).tobytes()


class TapCounter:
    def __init__(self, n=5, window=3.0):
        self.n, self.window, self.taps = n, window, []

    def tap(self, t):
        self.taps = [x for x in self.taps if t - x <= self.window] + [t]
        if len(self.taps) >= self.n:
            self.taps = []
            return True
        return False

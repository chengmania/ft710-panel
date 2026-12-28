"""Scope pictures (3DSS and waterfall) made with numpy. No Qt in here.

SPDX-License-Identifier: GPL-3.0-or-later
"""
from collections import deque

import numpy as np

LO, HI = 60.0, 215.0       # radio levels shown at the bottom and top of the scope
EDGE = 30                  # points outside the nominal span on each side
# The radio sends about 11 sweeps a second at every SPEED setting; its own display thins them out.
# Sweeps per picture row for SLOW1, SLOW2, FAST1, FAST2, FAST3; 0 = STOP.
PACE = (10, 6, 4, 2, 1, 0)
DEPTH = 44                 # sweeps kept in the 3DSS picture


def _lut(stops):
    x = [s[0] for s in stops]
    out = np.zeros((256, 4), np.uint8)
    for c in range(3):
        out[:, 2 - c] = np.interp(np.arange(256) / 255, x, [s[1][c] for s in stops])   # BGRA
    out[:, 3] = 255
    return out


DSS_LUT = _lut([(0, (105, 105, 255)), (.35, (110, 80, 225)), (.6, (170, 40, 140)), (.8, (235, 15, 40)), (1, (255, 40, 40))])
WF_LUT = _lut([(0, (0, 0, 0)), (.12, (0, 0, 60)), (.35, (30, 40, 190)), (.55, (150, 30, 170)), (.75, (235, 30, 40)),
               (.9, (255, 170, 40)), (1, (255, 255, 255))])

# three brightness steps of the 3DSS colours; entry 0 is transparent black
DSS_SHADED = np.zeros((1024, 4), np.uint8)
for _k, _f in enumerate((0.4, 0.75, 1.0), 1):
    DSS_SHADED[_k * 256:_k * 256 + 256, :3] = DSS_LUT[:, :3] * _f
    DSS_SHADED[_k * 256:_k * 256 + 256, 3] = 255
SHADE = np.random.default_rng(710).choice(np.array([256, 512, 768, 768], np.uint16), (7, 4096))


class ScopeImage:
    """Keeps the sweep history and draws it."""

    def __init__(self):
        self.rows = deque(maxlen=400)
        self.live = None                 # newest sweep, for the spectrum line
        self.part = []                   # sweeps waiting to become one row

    def add(self, wf: bytes, speed: int = 4) -> bool:
        """Take a sweep; True when it completed a new row of the picture."""
        a = np.frombuffer(wf, np.uint8)[EDGE:-EDGE].astype(np.float32)
        self.live = np.clip((a - LO) / (HI - LO), 0, 1)
        every = PACE[speed] if speed < len(PACE) else 1
        if not every:
            self.part.clear()
            return False
        self.part.append(self.live)
        if len(self.part) < every:
            return False
        # between average and peak: short signals stay visible, the noise floor hardly rises
        self.rows.appendleft(self.live if every == 1 else (np.mean(self.part, 0) + np.max(self.part, 0)) / 2)
        self.part.clear()
        return True

    def clear(self):
        self.rows.clear()
        self.part.clear()
        self.live = None

    @staticmethod
    def _fit(row, w):
        """Resize a sweep to w columns, keeping peaks when shrinking."""
        n = len(row)
        if w >= n:
            return np.interp(np.linspace(0, n - 1, w), np.arange(n), row)
        idx = np.linspace(0, n, w + 1).astype(int)[:-1]
        return np.maximum.reduceat(row, idx)

    def dss(self, w: int, h: int) -> np.ndarray:
        """3-D view: newest sweep in front, older ones recede. BGRA, h x w."""
        img = np.zeros((h, w), np.uint16)            # index into DSS_SHADED, 0 = empty
        ys = np.arange(h, dtype=np.float32)
        rows = list(self.rows)[:DEPTH]
        back_y, top = h * 0.42, h * 0.40             # base line of the last row, max peak height
        for i in range(len(rows) - 1, -1, -1):
            z = i / (DEPTH - 1)
            z = 1 - (1 - z) ** 1.3                   # rows get closer together with distance
            rw = int(w * (1 - 0.36 * z))
            x0 = (w - rw) // 2
            base = h - 1 - z * (h - back_y)
            peak = np.maximum(self._fit(rows[i], rw) * top * (1.45 - 0.45 * z), 1).astype(np.float32)
            y0, y1 = max(int(base - peak.max()), 0), min(int(base) + 1, h)
            up = base - ys[y0:y1]                    # height above this row's base line
            lev = (np.clip(up / (top * 0.8) + z * 0.35, 0, 1) * 255).astype(np.uint16)
            px = lev[:, None] + SHADE[i % 7, :rw]    # uneven columns give the needle look
            np.copyto(img[y0:y1, x0:x0 + rw], px, where=up[:, None] <= peak)
        return DSS_SHADED[img]

    def waterfall(self, w: int, h: int) -> np.ndarray:
        """Newest sweep on top. BGRA, h x w."""
        img = np.zeros((h, w), np.uint8)
        for y, row in enumerate(list(self.rows)[:h]):
            img[y] = self._fit(row, w) * 255
        return WF_LUT[img]

    def trace(self, w: int):
        return self._fit(self.live, w) if self.live is not None else np.zeros(w)

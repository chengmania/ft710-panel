"""CW, RTTY and PSK31 decoders. Audio in, text out; numpy only.

SPDX-License-Identifier: GPL-3.0-or-later
Each decoder takes 8 kHz audio through feed() in pieces of any size and calls emit(text).
"""
import math
from collections import deque

import numpy as np

from .codes import FIGS, LTRS, MORSE, TO_FIGS, TO_LTRS, VARICODE_IN

RATE = 8000


class Mixer:
    """Shifts a tone to 0 Hz with continuous phase, also while the tone is being adjusted."""

    def __init__(self):
        self.phase = 0.0

    def __call__(self, x, tone):
        w = 2 * math.pi * tone / RATE
        ph = self.phase + w * np.arange(len(x))
        self.phase = (self.phase + w * len(x)) % (2 * math.pi)
        return x * np.exp(-1j * ph)


class Cw:
    HOP = 40                                     # one envelope value every 5 ms
    SPAN = 800                                   # longest filter, 100 ms
    PULL = 70                                    # Hz the automatic tuning may move from the chosen tone
    LEARN = 100
    WIDTH = 0.8                                  # filter length in dots

    def __init__(self, emit, tone=600.0):
        self.emit = emit
        self.mix, self.buf = Mixer(), np.zeros(0, complex)
        self.recent = np.zeros(4096)
        self.count = self.began = 0              # envelope values so far, and at the start of this letter
        self.set_tone(tone)
        self.dit = 12.0                          # 20 WPM, in hops
        self.reset()

    def set_tone(self, tone):
        self.user = self.tone = float(tone)

    def reset(self):
        """Forget levels and timing; the next signal may be quite different."""
        self.hist = deque(maxlen=800)
        self.peak = self.floor = 0.0
        self.on, self.run = False, 0
        self.last_mark = 0
        self.marks, self.gaps = deque(maxlen=24), deque(maxlen=24)
        self.wait = []                           # (mark, following gap) until the speed is known
        self.locked = False
        self.code, self.spaced = [], True
        self.since_afc = 0

    def resume(self):
        """After one's own transmission: perhaps another station, but the noise is still the same."""
        hist, floor = self.hist, self.floor
        self.reset()
        self.hist, self.floor = hist, floor
        self.buf = np.zeros(0, complex)

    @property
    def wpm(self):
        return 1.2 / (self.unit * self.HOP / RATE)

    def label(self):
        return f"{self.wpm:.0f} WPM" if self.locked else ""

    def feed(self, x):
        self.recent = np.concatenate((self.recent, x))[-4096:]
        self.since_afc += len(x)
        if self.since_afc >= 2000:
            self.since_afc = 0
            self.afc()
        self.buf = np.concatenate((self.buf, self.mix(x, self.tone)))
        dit = self.dit if self.locked else min(self.dit, 9)              # speed unknown: allow for a fast sender
        n = int(min(max(dit * self.HOP * self.WIDTH, 100), self.SPAN))          # filter length follows the speed
        w = np.hanning(n + 2)[1:-1]
        k = (len(self.buf) - self.SPAN) // self.HOP
        if k <= 0:
            return
        idx = np.arange(k) * self.HOP + (self.SPAN - n) // 2
        env = np.abs(np.lib.stride_tricks.sliding_window_view(self.buf, n)[idx] @ w) / w.sum()
        self.buf = self.buf[k * self.HOP:]
        self.hist.extend(env)
        self.floor = self.noise(n)
        if len(self.hist) > self.LEARN:                           # half a second to learn the noise level first
            for e in env:
                self.step(float(e))

    def noise(self, n):
        """The 20th percentile: in the gaps while someone sends, in the noise otherwise."""
        return float(np.percentile(self.hist, 20))

    def afc(self):
        if not self.peak or self.peak < self.floor * 8:
            return
        p = np.abs(np.fft.rfft(self.recent * np.hanning(4096), 16384))
        f = np.fft.rfftfreq(16384, 1 / RATE)
        m = np.abs(f - self.user) <= self.PULL
        if p[m].max() < 6 * np.median(p[np.abs(f - self.user) <= 400]):
            return                                           # a pause: only noise to tune to
        best = float(f[m][np.argmax(p[m])])
        self.tone += 0.4 * (best - self.tone)

    DEPTH = 0.35                                 # a mark is at least this part of the recent peak
    FALL = 0.995                                 # the peak level halves in about 0.7 s, to follow fading

    def step(self, e):
        self.count += 1
        self.peak = max(e, self.peak * self.FALL)
        # follow a fading signal deeper, but not where it would stretch very short dots
        depth = self.DEPTH if self.locked and self.dit >= 6.5 else 0.5
        thr = max(self.peak * depth, self.floor * 6)
        on = e > thr
        if on == self.on:
            self.run += 1
            if not on:
                self.gap_grows()
            return
        d, self.run = self.run, 1
        short = max(2, self.dit * 0.35 if self.locked else 2)
        if d < short:                                        # a click or a dropout: undo the change
            if self.on:                                      # false mark inside a gap
                self.on, self.run = False, self.before + d + 1
                return
            if self.last_mark:                               # short hole inside a mark
                self.on, self.run = True, self.last_mark + d + 1
                if self.locked and self.code:
                    self.code.pop()
                    self.marks.pop()
                self.last_mark = 0
                return
        if self.on:
            self.end_mark(d)
        else:
            self.end_gap(d)
        self.on = on

    def end_mark(self, d):
        self.last_mark = d
        if self.locked:
            if not self.code:
                self.began = self.count - d
            self.marks.append(d)
            self.code.append(d)

    def end_gap(self, d):
        self.before = d
        if self.last_mark and not self.locked:
            self.wait.append((self.last_mark, d))
            if len(self.wait) >= 8:
                self.lock()
        elif self.locked:
            if d < self.dit * 2:
                self.gaps.append(d)
            self.learn()
        self.last_mark = 0

    before = 0

    def gap_grows(self):
        g = self.run
        if not self.locked:
            if g == 200 and self.last_mark and len(self.wait) >= 2:    # a second of silence after a few marks
                self.wait.append((self.last_mark, g))
                self.last_mark = 0
                self.lock()
            elif g == 800:
                self.wait.clear()
            return
        u = self.unit
        if self.code and g > u * 2:
            self.flush()
        if not self.spaced and g > u * 5:
            self.spaced = True
            self.emit(" ")
        if g == 500:                                         # 2.5 s of silence: maybe another station next
            self.locked, self.last_mark = False, 0
            self.marks.clear()
            self.gaps.clear()
            self.wait.clear()

    def lock(self):
        """Speed known: decode what was held back."""
        seq, before = self.wait, self.dit
        self.marks.clear()
        self.gaps.clear()
        self.marks.extend(m for m, _ in seq)
        self.gaps.extend(g for _, g in seq if g < 60)
        self.dit = 0
        self.learn()
        if self.unit < 3.5 or self.misfit(seq) > self.FIT:                      # not Morse at this speed: bits of noise or other stations
            self.dit = before
            if len(seq) >= 8:
                del seq[0]
            else:
                seq.clear()
            return
        self.wait = []
        self.locked = True
        for m, g in seq:
            self.code.append(m)
            if g > self.unit * 2:
                self.flush()
            if g > self.unit * 5:
                self.spaced = True
                self.emit(" ")

    FIT = 0.16                                   # tried on contest recordings and uneven hand sending

    def misfit(self, seq):
        """How far marks are from 1 or 3 units and gaps from 1, 3 or 7, on average."""
        def off(x, sizes):
            return min(abs(math.log(x / self.unit / s)) for s in sizes)
        e = [off(m, (1, 3)) for m, _ in seq] + [off(g, (1, 3, 7)) for _, g in seq if g < self.unit * 9]
        return sum(e) / len(e)

    unit = 12.0

    def learn(self):
        a = np.sort(np.array(self.marks, float))
        lo, hi = np.percentile(a, 15), np.percentile(a, 90)
        if hi > lo * 1.9:
            thr = math.sqrt(lo * hi)
            for _ in range(4):
                s, l = a[a < thr], a[a >= thr]
                if not len(s) or not len(l):
                    break
                thr = math.sqrt(s.mean() * l.mean())
            dit, self.cut = float(np.median(s)), thr
            self.unit = (dit + float(np.median(l)) / 3) / 2
        else:                                                # only dots or only dashes so far
            m = float(np.median(a))
            ref = self.dit or (float(np.percentile(self.gaps, 25)) if self.gaps else m)
            dit = m / 3 if m > ref * 2 else m
            self.cut, self.unit = dit * 1.8, dit
        self.dit = min(max(dit, 4.0), 60.0)

    cut = 22.0

    def flush(self):
        sym = "".join("-" if d > self.cut else "." for d in self.code)
        self.code.clear()
        self.spaced = False
        self.emit(MORSE.get(sym, "*" if len(sym) < 8 else ""))


class Keyer(Cw):
    """The operator's own sending: tone and speed are known from the radio's keyer, so nothing is guessed.

    The radio mutes the band when it transmits, and its sidetone can be 35 dB weaker than the band was. The noise
    beside the tone tells the two apart: the band is cut out before the filter and counts as silence.
    """
    LEARN, FALL, WIDTH, DEPTH = 0, 0.992, 1.1, 0.5
    WAIT = 7                                     # hops
    QUIET = 40                                   # hops without the band that show the radio is transmitting

    def __init__(self, emit, tone=600.0, wpm=20):
        self.speed = wpm
        super().__init__(emit, tone)

    def set_speed(self, wpm):
        self.speed = wpm
        self.dit = self.unit = 1.2 / wpm * RATE / self.HOP
        self.cut = self.unit * 2

    def reset(self):
        super().reset()
        self.locked = True
        self.letter_gaps = deque(maxlen=12)
        self.raw, self.look, self.side = np.zeros(0), np.zeros(200, complex), Mixer()
        self.past = deque(maxlen=600)            # samples and noise beside the tone, for each hop
        self.fresh = 0                           # how many of them were not decoded yet
        self.band = 0.0                          # the band's noise level, once a transmission has shown it
        self.quiet = deque(maxlen=400)           # noise beside the tone without the band
        self.set_speed(self.speed)

    def feed(self, x):
        self.raw = np.concatenate((self.raw, x))
        k = len(self.raw) // self.HOP
        if not k:
            return
        x, self.raw = self.raw[:k * self.HOP], self.raw[k * self.HOP:]
        z = np.concatenate((self.look, self.side(x, self.tone)))           # 200 samples from before, then x
        self.look = z[-200:]
        w = np.hanning(202)[1:-1] / np.hanning(202).sum()
        z = np.lib.stride_tricks.sliding_window_view(z, 200)[self.HOP::self.HOP]
        tone = np.abs(z @ w)
        beside = np.sqrt(np.maximum(np.abs(z) ** 2 @ w - 2 * tone ** 2, 0))    # all power without the tone's
        noisy = np.where(beside > tone * 2, beside, 0.0)                   # not the edges of a strong tone
        self.past.extend(zip(x.reshape(k, self.HOP), beside, noisy, tone))
        self.fresh += k
        if not self.band and len(self.past) >= 200 + self.QUIET:
            b = np.array([p[2] for p in self.past])
            level = float(np.percentile(b[:-self.QUIET], 40))              # 0 if a tone was there most of the time
            now = np.array([p[1] for p in self.past])[-self.QUIET:]
            if level > 1e-5 and now.max() < level * 0.3:                   # less is digital silence, not a band
                self.band = level
                self.quiet.clear()
                self.quiet.extend(now)
                since = int(np.flatnonzero(b > level * 0.3)[-1]) + 1
                self.count -= len(b) - since - self.fresh                  # hear the beginning again
                self.fresh = len(b) - since
                self.buf = np.zeros(self.SPAN, complex)
                self.hist.clear()
                self.peak, self.on, self.run, self.last_mark = 0.0, False, 0, 0
                self.code.clear()
        # the last few wait: whether it is the band shows only in what surrounds it
        n = min(self.fresh, len(self.past)) - self.WAIT
        if n <= 0:
            return
        self.fresh = self.WAIT
        part = list(self.past)[-n - 2 * self.WAIT:]
        old = len(part) - n - self.WAIT                                    # from before, already heard
        cut = self.is_band(part) if self.band else np.zeros(len(part), bool)
        heard = slice(old, old + n)
        self.quiet.extend(p[1] for p, c in zip(part[heard], cut[heard]) if not c)
        super().feed(np.concatenate([p[0] * (not c) for p, c in zip(part[heard], cut[heard])]))

    def is_band(self, part):
        """Which hops belong to the band. A strong tone's edges are noisy too, but have a clean tone around them."""
        beside, noisy, tone = np.array([p[1:] for p in part]).T
        clean = np.where(noisy == 0, tone, 0.0)
        around = np.lib.stride_tricks.sliding_window_view(np.pad(clean, 5), 11)
        tone = np.sort(around, axis=1)[:, -4]
        limit = min(self.band * 0.3, 3 * float(np.median(self.quiet)))
        return np.convolve((beside > limit) & (beside > tone), np.ones(5), "same") > 0

    def noise(self, n):
        """What the noise beside the tone gives behind a filter of n samples: right even during a first long dash."""
        return 0.5 * float(np.median(self.quiet)) * math.sqrt(1.5 / n) if self.quiet else 0.0

    def end_gap(self, d):
        follows = self.last_mark
        super().end_gap(d)
        if follows and self.unit * 2 < d < self.unit * 6:
            self.letter_gaps.append(d)

    def word_gap(self):
        """By hand the letters are often further apart than the ideal 3 units, so follow the operator."""
        if len(self.letter_gaps) < 2:
            return self.unit * 5
        return min(max(1.6 * float(np.median(self.letter_gaps)), self.unit * 5), self.unit * 7.5)

    def afc(self):
        pass

    def learn(self):
        pass

    def gap_grows(self):
        u, g = self.unit, self.run
        if self.code and g > u * 2:
            self.flush()
        if not self.spaced and g > self.word_gap():
            self.spaced = True
            self.emit(" ")


class Rtty:
    """45.45 baud, 170 Hz shift, 5 bits."""
    HOP, PULL, SHIFT = 8, 40, 170.0

    def __init__(self, emit, tone=2210.0, mark_high=False):
        self.emit, self.mark_high = emit, mark_high
        self.n = round(RATE / 45.45)                         # samples per bit
        self.spb = RATE / 45.45 / self.HOP
        self.recent = np.zeros(8192)
        self.set_tone(tone)
        self.reset()

    def set_tone(self, tone):
        self.user = self.tone = float(tone)

    def reset(self):
        self.mm, self.ms = Mixer(), Mixer()
        self.bm = self.bs = np.zeros(0, complex)
        self.em = self.es = 0.0
        self.prev, self.t, self.next, self.vals = 1.0, 0.0, None, []
        self.figs, self.good, self.held = False, 0.0, ""
        self.since_afc = 0

    def label(self):
        return "45 BAUD" if self.good > 0.6 else ""

    def feed(self, x):
        self.recent = np.concatenate((self.recent, x))[-8192:]
        self.since_afc += len(x)
        if self.since_afc >= 4000:
            self.since_afc = 0
            self.afc()
        half = self.SHIFT / 2 * (1 if self.mark_high else -1)
        self.bm = np.concatenate((self.bm, self.mm(x, self.tone + half)))
        self.bs = np.concatenate((self.bs, self.ms(x, self.tone - half)))
        k = (len(self.bm) - self.n) // self.HOP
        if k <= 0:
            return
        i = np.arange(k) * self.HOP

        def tone(b):                                         # energy over exactly one bit
            c = np.concatenate(([0], np.cumsum(b)))
            return np.abs(c[i + self.n] - c[i]) / self.n
        m, s = tone(self.bm), tone(self.bs)
        self.bm, self.bs = self.bm[k * self.HOP:], self.bs[k * self.HOP:]
        for a, b in zip(m, s):
            self.step(float(a), float(b))

    def afc(self):
        """Two peaks, one shift apart."""
        p = np.abs(np.fft.rfft(self.recent * np.hanning(8192)))
        p = np.convolve(p, np.ones(15) / 15, "same")
        df = RATE / 8192
        c = np.arange(self.user - self.PULL, self.user + self.PULL + 1, 2)
        lo, hi = p[((c - 85) / df).round().astype(int)], p[((c + 85) / df).round().astype(int)]
        score = lo * hi
        b = int(np.argmax(score))
        if score[b] > np.median(p) ** 2 * 16 and min(lo[b], hi[b]) > 0.15 * max(lo[b], hi[b]):
            self.tone += 0.3 * (float(c[b]) - self.tone)

    def step(self, m, s):
        # each tone gets its own threshold, so selective fading of one tone does no harm
        self.em += (m - self.em) * (0.12 if m > self.em else 0.004)
        self.es += (s - self.es) * (0.12 if s > self.es else 0.004)
        v = min(m, self.em) * self.em - min(s, self.es) * self.es - 0.5 * (self.em ** 2 - self.es ** 2)
        self.t += 1
        if self.next is None:
            if self.prev > 0 >= v:                           # start bit: the crossing is half a bit after its edge
                self.next, self.vals = self.t + self.spb / 2, []
        elif self.t >= self.next:
            self.vals.append((v, abs(m - s) / (m + s + 1e-12)))
            self.next += self.spb
            if len(self.vals) == 1 and v > 0:                # not a start bit after all
                self.next = None
            elif len(self.vals) == 7:
                self.next = None
                self.char()
        self.prev = v

    def char(self):
        ok = self.vals[6][0] > 0 and sum(q for _, q in self.vals) / 7 > (0.48 if self.good > 0.7 else 0.6)
        self.good += ((1.0 if ok else 0.0) - self.good) * 0.25
        if self.good < 0.3:
            self.held = ""
        if not ok:
            return
        code = sum((v > 0) << i for i, (v, _) in enumerate(self.vals[1:6]))
        if code in (TO_FIGS, TO_LTRS):
            self.figs = code == TO_FIGS
            return
        ch = (FIGS if self.figs else LTRS)[code]
        if ch == " ":
            self.figs = False
        if ch in "\0\a\r":
            return
        self.held += ch
        if self.good > 0.6:
            self.emit(self.held)
            self.held = ""


class Psk:
    """BPSK31."""
    HOP, PULL = 16, 40                                       # 500 values a second, 16 per symbol

    def __init__(self, emit, tone=1500.0):
        self.emit = emit
        self.recent = np.zeros(RATE * 2)
        w = np.hanning(514)[1:-1]                            # matches the transmitted pulse
        self.w = w / w.sum()
        self.set_tone(tone)
        self.reset()

    def set_tone(self, tone):
        self.user = self.tone = float(tone)
        self.q = 0.0

    def reset(self):
        self.mix, self.buf = Mixer(), np.zeros(0, complex)
        self.n, self.next, self.clock = 0, 16.0, 0j
        self.last, self.q, self.bits, self.sure = 0j, 0.0, "", []
        self.since = 0

    def label(self):
        return "BPSK31" if self.q > 0.5 else ""

    def feed(self, x):
        self.recent = np.concatenate((self.recent, x))[-RATE * 2:]
        self.since += len(x)
        if self.since >= 4000 and self.q < 0.45:
            self.since = 0
            self.acquire()
        self.buf = np.concatenate((self.buf, self.mix(x, self.tone)))
        k = (len(self.buf) - 512) // self.HOP
        if k <= 0:
            return
        y = np.lib.stride_tricks.sliding_window_view(self.buf, 512)[np.arange(k) * self.HOP] @ self.w
        self.buf = self.buf[k * self.HOP:]
        for v in y:
            self.step(complex(v))

    def acquire(self):
        """Squaring removes the phase reversals and leaves a line at twice the frequency error."""
        t = np.arange(len(self.recent)) / RATE
        z = self.recent * np.exp(-2j * np.pi * self.user * t)
        w = np.hanning(130)[1:-1]
        z = np.convolve(z, w / w.sum(), "same")[::self.HOP]
        p = np.abs(np.fft.fft(z ** 2 * np.hanning(len(z)), 8192))
        f = np.fft.fftfreq(8192, self.HOP / RATE)
        m = np.abs(f) <= 2 * self.PULL
        if p[m].max() > 5 * np.median(p[m]):
            self.tone = self.user + float(f[m][np.argmax(p[m])]) / 2

    def step(self, y):
        self.n += 1
        e = abs(y) ** 2
        self.clock += (e * complex(math.cos(self.n * math.pi / 8), -math.sin(self.n * math.pi / 8)) - self.clock) / 160
        if self.n < self.next:
            return
        # the envelope peaks in the middle of each symbol
        best = -math.atan2(self.clock.imag, self.clock.real) * 8 / math.pi % 16
        err = (best - self.next + 8) % 16 - 8
        self.next += 16 + max(-1.0, min(1.0, err * 0.2))
        d, self.last = y * self.last.conjugate(), y
        a = abs(d)
        if not a:
            return
        d /= a
        d2 = d * d
        self.q += (d2.real - self.q) / 24
        if self.q > 0.3:                                     # fine tuning
            self.tone += math.atan2(d2.imag, d2.real) / 2 / (2 * math.pi) * 31.25 * 0.05
        self.bits += "1" if d.real > 0 else "0"
        self.sure.append(d2.real)
        if self.bits.endswith("00"):
            c, self.bits = self.bits[:-2].lstrip("0"), ""
            sure, self.sure = sum(self.sure) / len(self.sure), []
            if c and self.q > 0.5 and sure > 0.35:           # the second test ends the text with the signal
                self.emit(VARICODE_IN.get(c, ""))
        elif len(self.bits) > 14:
            self.bits = self.bits[-1:]


KINDS = {"CW": Cw, "RTTY": Rtty, "PSK31": Psk}

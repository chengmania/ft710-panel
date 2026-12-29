"""A simulated FT-710 (CAT port and scope stream) for demo mode and tests.

SPDX-License-Identifier: GPL-3.0-or-later
"""
import math
import random
import time

import numpy as np

from . import frame, signals
from .cat import ALLOWED

DEFAULTS = {
    "ID": "0800", "FA": "007060000", "FB": "007015000", "SM0": "090", "TX": "0", "MD0": "1", "MD1": "3",
    "VS": "0", "RI0": "0000000", "SS05": "70000", "SS06": "40000", "SS00": "20000", "SS04": "+00.0",
    "SS07": "01210", "PA0": "1", "RA0": "0", "BC0": "0", "GT0": "6", "SH0": "019", "IS0": "0+0000",
    "NB0": "0", "NR0": "0", "BP00": "000", "BP01": "150", "CO00": "0000", "CO01": "1000", "PR0": "0",
    "KR": "0", "ML0": "000", "BI": "0", "AC": "000", "CT0": "0", "OS0": "0", "ST": "0", "FT": "0",
    "LK": "0", "MS": "00", "AG0": "043", "RG0": "255", "SQ0": "000", "CF000": "00000", "CF001": "+0000",
    "IF": "000007060000+000000100000", "OI": "000007015000+000000300000",
    "FN": "0", "NA0": "0", "RL0": "05", "SF0": "1", "SF1": "1", "SS01": "20000", "SS03": "00000", "DA": "00101510",
    "KP": "40", "CO02": "0000", "CO03": "0025", "RM3": "060000", "RM4": "070000", "RM5": "205000", "RM6": "026000",
    "RM7": "000000", "RM8": "192000", "CS": "0",
    "SS02": "10000", "MG": "050", "PR1": "0", "PL": "000", "AO": "100", "VG": "050", "VD": "08", "AV": "050",
    "PC": "100", "ML1": "050", "KS": "020", "SD": "04", "AS1": "050", "AS2": "001", "TS": "0", "LM1": "0", "PB0": "0",
    "MC": "001", "KM1": "CQ CQ CQ DE FT710 K}", "KM2": "5NN TU", "KM3": "", "KM4": "DE FT-710 K", "KM5": "R 5NN K",
    "EX010419": "1", "EX010515": "1", "EX020206": "0", "EX020207": "0", "EX020208": "0", "EX020209": "0", "EX020210": "1"}
BANDS = (1840000, 3700000, 5357000, 7060000, 10120000, 14200000, 18120000, 21250000, 24940000,
         28400000, 50150000, 70200000)


class SimRadio:
    def __init__(self):
        self.r = dict(DEFAULTS)
        self.log = []
        self.fixed = 7000000
        self.mems = [("014200000", "2"), ("007074000", "C"), ("010110000", "3")]
        self.qmb, self.ch, self.qi, self.kind, self.vfo = [], 0, -1, "0", None

    def show(self, freq, mode, kind):
        """Put a memory, a quick memory or the VFO on the main display."""
        r, b = self.r, self.r["VS"] == "1"
        r["FB" if b else "FA"], r["MD0"], self.kind = freq, mode, kind
        chan = f"{self.ch + 1:03d}" if kind == "1" else "000"
        r["OI" if b else "IF"] = f"{chan}{freq}+000000{mode}{kind}0000"

    def memory(self, c):
        r = self.r
        now = (r["FB" if r["VS"] == "1" else "FA"], r["MD0"])
        if c == "QI":
            self.qmb.append(now)
        elif c == "QR" and self.qmb:
            if self.kind == "0":
                self.vfo = now
            self.qi = (self.qi + 1) % len(self.qmb)
            self.show(*self.qmb[self.qi], "3")
        elif c == "VM" and self.kind != "0":
            self.show(*self.vfo, "0")
        elif c == "VM":
            self.vfo = now
            self.show(*self.mems[self.ch], "1")
        elif c[:2] == "CH" and self.kind == "1":
            self.ch = (self.ch + (1 if c == "CH0" else -1)) % len(self.mems)
            self.show(*self.mems[self.ch], "1")
        elif c in ("MA", "MB"):
            r["F" + c[1]] = self.mems[self.ch][0]
            r["MD0" if (c == "MB") == (r["VS"] == "1") else "MD1"] = self.mems[self.ch][1]


class SimPort:
    """Looks like a serial port."""

    def __init__(self, radio):
        self.radio, self.out, self.inp = radio, b"", b""

    def reset_input_buffer(self):
        self.out = b""

    def write(self, data):
        self.inp += data
        while b";" in self.inp:
            c, self.inp = self.inp.split(b";", 1)
            self._do(c.decode())

    def _do(self, c):
        r = self.radio.r
        self.radio.log.append(c)
        if c == "SV":                   # as measured: VS flips, modes follow main/sub
            r["VS"] = "1" if r["VS"] == "0" else "0"
            r["MD0"], r["MD1"] = r["MD1"], r["MD0"]
        elif c in ("AB", "BA"):
            src, dst = ("FA", "FB") if c == "AB" else ("FB", "FA")
            r[dst] = r[src]
            r["MD0"] = r["MD1"] = r["MD0"] if (c == "AB") == (r["VS"] == "0") else r["MD1"]
        elif c in ("QI", "QR", "VM", "MA", "MB", "CH0", "CH1"):
            self.radio.memory(c)
        elif c in ("TX0", "TX1"):
            r["TX"] = c[2]
        elif c[:2] in ("KY", "PB") and ALLOWED.fullmatch(c):
            r["TX"] = "2" if c[-1] != "0" and r["BI"] == "1" else "0"
            if c[:2] == "PB":
                r["PB0"] = c[-1]
        elif c in ("PR00", "PR01"):     # as measured: the manual's 1 = off, 2 = on is wrong
            r["PR0"], r["PL"] = c[-1], "050" if c == "PR01" else "000"
        elif c[:2] == "PL" and ALLOWED.fullmatch(c):
            r["PR0"], r["PL"] = "1", c[2:]
        elif c in r:
            if c == "SM0":
                r[c] = f"{int(100 + 40 * math.sin(time.time())):03d}"
            self.out += f"{c}{r[c]};".encode()
        elif c.startswith("BS") and ALLOWED.fullmatch(c):
            r["FB" if r["VS"] == "1" else "FA"] = f"{BANDS[int(c[2:])]:09d}"
        elif ALLOWED.fullmatch(c):
            for k in sorted(r, key=len, reverse=True):
                if c.startswith(k):
                    r[k] = c[len(k):]
                    if k == "GT0" and r[k] == "4":
                        r[k] = "6"
                    break
        else:
            self.out += b"?;"

    def read_until(self, _):
        i = self.out.find(b";") + 1
        a, self.out = self.out[:i], self.out[i:]
        return a

    def close(self):
        pass


class SimScope:
    """Looks like an FT4222; yields one frame per two reads."""

    def __init__(self, radio, fps=11):
        self.radio, self.fps, self.pending = radio, fps, b""
        rng = random.Random(710)
        self.stations = [(f0 + rng.randrange(-250000, 250000), rng.uniform(50, 130), rng.uniform(0, 6))
                         for f0 in BANDS for _ in range(45)]
        self.rng = np.random.default_rng(710)

    def frame(self) -> bytes:
        r, t = self.radio.r, time.time()
        fa, span = int(r["FB" if r["VS"] == "1" else "FA"]), frame.SPANS[int(r["SS05"][0])]
        mode = int(r["SS06"][0], 16)
        start = self.radio.fixed if mode in (2, 9, 10) else fa - span // 4
        mid = fa if mode in (0, 3, 4) else start + span // 2
        freqs = mid + (np.arange(850) - 425) * span / 790
        lv = 62 + self.rng.normal(0, 9, 850)
        for f, a, ph in self.stations:
            if abs(f - mid) < span:
                w = max(span / 790, 1100)
                talk = 0.55 + 0.45 * math.sin(t * 2.3 + ph)
                lv += a * talk * np.exp(-((freqs - f) / w) ** 2) * self.rng.uniform(0.5, 1, 850)
        lv += float(r["SS04"])
        raw = bytearray(frame.SIZE)
        raw[:850] = bytes((255 - np.clip(lv, 0, 255)).astype(np.uint8))
        k = np.arange(200)
        fft = np.where((k > 8) & (k < 145), 150, 25) + self.rng.normal(0, 14, 200)
        raw[1700:1900] = bytes((255 - np.clip(fft, 0, 255)).astype(np.uint8))
        osc = 128 + 35 * np.sin(np.arange(400) / 9 + t * 7) * np.sin(np.arange(400) / 61 + t) \
            + self.rng.normal(0, 8, 400)
        raw[1900:2300] = bytes(np.clip(osc, 0, 255).astype(np.uint8))
        b = 2900
        raw[b + 17], raw[b + 32] = mode, int(r["SS05"][0])
        raw[b + 33] = int(r["SS00"][0]) << 4 | 5
        raw[b + 60] = frame.MODES.index(r["MD0"])
        raw[b + 64:b + 69] = bytes.fromhex(f"{fa:010d}")
        raw[b + 89:b + 94] = bytes.fromhex(r["FB"].zfill(10))
        raw[b + 144:b + 148] = int(start).to_bytes(4, "big")
        raw[-16:] = frame.SYNC * 4
        return bytes(raw)

    def read(self, n=2048):
        if not self.pending:
            time.sleep(1 / self.fps if self.fps else 0)
            self.pending = self.frame()
        out, self.pending = self.pending[:n], self.pending[n:]
        return out

    def close(self):
        pass


class SimAudio:
    """Received audio that suits the simulated radio's mode, in real time unless pace is False."""

    def __init__(self, radio, pace=True):
        self.radio, self.pace, self.mode = radio, pace, None
        self.rng, self.t = np.random.default_rng(710), time.time()

    def read(self, n):
        mode = self.radio.r["MD0"]
        if mode != self.mode:
            self.mode, self.i = mode, 0
            if mode in "69":
                x = signals.rtty("CQ CQ DE FT710 FT710 TEST 599 K\n", mark_high=mode == "9")
            elif mode == "E":
                x = signals.psk31("CQ CQ de FT710 FT710 pse K\n")
            else:
                x = signals.cw("CQ CQ DE FT710 FT710 K", 22, 300 + 10 * int(self.radio.r["KP"]))
            self.x = np.concatenate((np.zeros(8000), x, np.zeros(8000))) * 0.3
        out = self.x[np.arange(self.i, self.i + n) % len(self.x)] + self.rng.normal(0, 0.03, n)
        self.i += n
        self.t = max(self.t + n / signals.RATE, time.time() - 0.5)
        if self.pace:
            time.sleep(max(0, self.t - time.time()))
        return out

    def close(self):
        pass

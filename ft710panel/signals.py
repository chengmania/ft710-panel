"""Makes CW, RTTY and PSK31 audio for the simulator and the tests.

SPDX-License-Identifier: GPL-3.0-or-later
"""
import numpy as np

from .codes import FIGS, LTRS, MORSE_OUT, TO_FIGS, TO_LTRS, VARICODE

RATE = 8000


def cw_time(ch: str, wpm: float) -> float:
    """Seconds one character takes, with the gap after it."""
    code = MORSE_OUT.get(ch.upper())
    units = 4 if code is None else sum(4 if c == "-" else 2 for c in code) + 2
    return units * 1.2 / wpm


def cw(text, wpm=20, tone=600.0, jitter=0.0, rng=None, rate=RATE):
    dit, keys = 1.2 / wpm, []
    rng = rng or np.random.default_rng(1)

    def add(on, units):
        k = max(0.4, 1 + jitter * rng.normal()) if jitter else 1
        keys.append(np.full(int(units * dit * k * rate), float(on)))
    for ch in text.upper():
        code = MORSE_OUT.get(ch)
        if code is None:
            add(0, 4)
            continue
        for c in code:
            add(1, 3 if c == "-" else 1)
            add(0, 1)
        add(0, 2)
    k = np.concatenate(keys)
    ramp = np.hanning(int(0.01 * rate))
    k = np.convolve(k, ramp / ramp.sum(), "same")
    return k * np.sin(2 * np.pi * tone * np.arange(len(k)) / rate)


def rtty(text, center=2210.0, shift=170.0, baud=45.45, mark_high=False, rate=RATE):
    bits, figs = [1] * 20, False

    def put(code):
        bits.extend([0] + [code >> i & 1 for i in range(5)] + [1, 1])
    put(TO_LTRS)
    for ch in text.upper():
        table, other = (FIGS, LTRS) if figs else (LTRS, FIGS)
        if ch not in table and ch in other:
            figs = not figs
            put(TO_FIGS if figs else TO_LTRS)
            table = other
        if ch in table:
            put(table.index(ch))
            if ch == " " and figs:               # receivers fall back to letters after a space
                figs = False
                put(TO_LTRS)
    bits += [1] * 10
    b = np.array(bits)[np.minimum((np.arange(int(len(bits) * rate / baud)) * baud / rate).astype(int), len(bits) - 1)]
    up = b if mark_high else 1 - b
    return np.sin(2 * np.pi * np.cumsum(center - shift / 2 + shift * up) / rate)


def psk31(text, tone=1500.0, rate=RATE):
    bits = "0" * 40 + "".join(VARICODE[ord(c)] + "00" for c in text) + "0" * 20
    n = int(rate / 31.25)
    sym = np.cumprod([1.0] + [1.0 if b == "1" else -1.0 for b in bits])
    x = np.zeros((len(sym) + 1) * n)
    pulse = np.sin(np.pi * np.arange(2 * n) / (2 * n)) ** 2
    for i, s in enumerate(sym):
        x[i * n:(i + 2) * n] += s * pulse
    return x * np.sin(2 * np.pi * tone * np.arange(len(x)) / rate)


def noisy(x, snr_db, rng=None, rate=RATE):
    """Add white noise. SNR is in the usual 2.5 kHz bandwidth, for a tone of amplitude 1."""
    rng = rng or np.random.default_rng(710)
    n0 = 0.5 / 10 ** (snr_db / 10) / 2500
    return x + rng.normal(0, np.sqrt(n0 * rate / 2), len(x))

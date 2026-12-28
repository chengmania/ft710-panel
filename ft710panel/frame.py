"""Decoding of the FT-710's 4096-byte display frames.

SPDX-License-Identifier: GPL-3.0-or-later
Layout as documented by the wfview project (GPL-3.0).
"""
from dataclasses import dataclass

SIZE = 4096
SYNC = b"\xff\x01\xee\x01"
POINTS = 850
SPAN_POINTS = 790      # measured: this many points cover the nominal span
SPANS = (1000, 2000, 5000, 10000, 20000, 50000, 100000, 200000, 500000, 1000000)
# frame mode number -> CAT mode character
MODES = "12735D4B8CAF69E"


@dataclass(frozen=True)
class Frame:
    wf: bytes          # 850 levels, higher = stronger
    af_fft: bytes      # 200 levels, higher = stronger, 0-4 kHz
    af_osc: bytes      # 400 samples around 128
    info: bytes        # 150 raw status bytes
    freq_a: int        # main VFO (whichever of A/B is selected)
    freq_b: int        # sub VFO
    span: int          # Hz, 0 if unknown
    mode: str          # CAT mode character, "" if unknown
    scope_mode: int    # same numbering as CAT SS06
    speed: int         # sweep speed, same numbering as CAT SS00
    start: int         # window start in CURSOR and FIX modes

    @property
    def centered(self) -> bool:
        return self.scope_mode in (0, 3, 4)

    def freq_at(self, index: float) -> float:
        """Frequency of a point, 0..850. The span covers points 30..820."""
        mid = self.freq_a if self.centered else self.start + self.span / 2
        return mid + (index - POINTS / 2) * self.span / SPAN_POINTS

    def index_of(self, freq: float) -> float:
        mid = self.freq_a if self.centered else self.start + self.span / 2
        return POINTS / 2 + (freq - mid) * SPAN_POINTS / self.span if self.span else -1


def _bcd(b: bytes) -> int:
    s = b.hex()
    return int(s) if s.isdigit() else 0


def parse(raw: bytes) -> Frame:
    if len(raw) != SIZE or raw[-4:] != SYNC:
        raise ValueError("not a complete scope frame")
    d = raw[2900:3050]
    return Frame(
        wf=bytes(255 - v for v in raw[:POINTS]),
        af_fft=bytes(255 - v for v in raw[1700:1900]), af_osc=raw[1900:2300], info=d,
        freq_a=_bcd(d[64:69]), freq_b=_bcd(d[89:94]),
        span=SPANS[d[32] & 15] if d[32] & 15 < len(SPANS) else 0,
        mode=MODES[d[60]] if d[60] < len(MODES) else "",
        scope_mode=d[17], speed=d[33] >> 4,
        start=int.from_bytes(d[144:148], "big"),
    )


class Assembler:
    """Turns the endless SPI byte stream into aligned frames."""

    def __init__(self):
        self.buf = bytearray()
        self.locked = False
        self.resyncs = 0

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        out = []
        while True:
            if self.locked:
                if len(self.buf) < SIZE:
                    return out
                if self.buf[SIZE - 4:SIZE] == SYNC:
                    out.append(bytes(self.buf[:SIZE]))
                    del self.buf[:SIZE]
                    continue
                self.locked = False
                self.resyncs += 1
            # the frame ends with a run of SYNC words; the next frame starts after it
            p = self.buf.find(SYNC * 4)
            if p < 0:
                del self.buf[:-(len(SYNC) * 4)]
                return out
            while self.buf[p:p + 4] == SYNC:
                p += 4
            if len(self.buf) - p < 4:      # the run may continue in the next chunk
                return out
            del self.buf[:p]
            self.locked = True

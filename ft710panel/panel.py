"""The front panel widget: an FT-710 style 800x480 screen plus a key row.

SPDX-License-Identifier: GPL-3.0-or-later
"""
import math
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPolygonF)
from PySide6.QtWidgets import QWidget

from . import cat, frame
from .controls import SWR, Controls, Dial
from .decodepane import DecodePane
from .render import ScopeImage

W, H, KEYS_H = 800, 480, 52
LEFT, RIGHT = 180, 776       # meters on the left; keys, tuning knob and sliders on the right
FULL_W = LEFT + W + RIGHT
BLUE, AMBER, RED = QColor("#8f8fff"), QColor("#f0b428"), QColor("#ff2020")
WHITE, GREY, GREEN = QColor("#ffffff"), QColor("#9a9a9a"), QColor("#35c435")
SPEEDS = ("SLOW1", "SLOW2", "FAST1", "FAST2", "FAST3", "STOP")
SPAN_NAMES = ("1k", "2k", "5k", "10k", "20k", "50k", "100k", "200k", "500k", "1000k")
AGC = ("OFF", "FAST", "MID", "SLOW", "AUTO", "AUTO", "AUTO")
BANDS = ("1.8", "3.5", "5", "7", "10", "14", "18", "21", "24.5", "28", "50", "70/GEN")
OSC_TIMES = ("1ms", "3ms", "10ms", "30ms", "100ms", "300ms")
# Meter calibration from Hamlib's ft710.h (raw value -> dB relative to S9, watts, ...)
S_CAL = ((0, 12, 27, 40, 55, 65, 80, 95, 112, 130, 150, 172, 190, 220, 240, 255),
         (-54, -48, -42, -36, -30, -24, -18, -12, -6, 0, 10, 20, 30, 40, 50, 60))


def s_units(raw: int) -> str:
    db = float(np.interp(raw, *S_CAL))
    return f"S9+{db:.0f}" if db >= 1 else f"S{max(0, round(9 + db / 6))}"


def group(hz: int) -> str:
    return f"{hz // 1000000}.{hz // 1000 % 1000:03d}.{hz % 1000:03d}"


def tune_round(hz: float, span: int) -> int:
    step = 10 if span <= 20000 else 100 if span <= 200000 else 500
    return int(round(hz / step) * step)


def font(px, bold=True, italic=False, stretch=100):
    f = QFont("Roboto")
    f.setStyleHint(QFont.StyleHint.SansSerif)
    f.setPixelSize(int(px))
    f.setBold(bold)
    f.setItalic(italic)
    f.setStretch(stretch)
    return f


class Panel(Controls, DecodePane, QWidget):
    closing = Signal()

    def __init__(self, send, parent=None):
        super().__init__(parent)
        self._send = send
        self.st, self.fr, self.img = cat.State(), None, ScopeImage()
        self.cat_ok, self.cat_msg = False, "Connecting to the radio..."
        self.scope_ok, self.scope_msg = False, "Connecting to the scope..."
        self.dss, self.expand, self.multi = True, False, 0      # multi: 0 off, 1 audio scopes, 2 decoder
        self.popup = None            # (title, columns, [(label, selected, callback)])
        self.entry = None            # digits typed on the frequency keypad
        self.hits, self.note, self.note_until = [], "", 0.0
        self.sweep, self.cache = 0, {}
        self.pending_freq, self.pending_until = None, 0.0
        self.scope_rect = QRectF()
        self.init_controls()
        self.init_decode()
        self.press_at = QPointF()
        self.setMinimumSize(1050, 320)
        self.dial = Dial(self)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clock = QTimer(self, interval=500)
        self.clock.timeout.connect(self.update)
        self.clock.start()

    # ---- data in -------------------------------------------------------------
    def set_state(self, st):
        if st == self.st and self.pending_freq is None:
            return
        old, self.st = self.st, st
        self.decode_state(old, st)
        for k, (v, until) in list(self.lead.items()):    # our own newest setting leads, as for tuning
            if time.time() > until:
                del self.lead[k]
            elif k in st:
                st[k] = v
        self.follow_dial()
        # While tuning, our own frequency leads. The radio's answers lag behind, so accept them again
        # only after a short pause, and at the latest when pending_until has passed.
        now = time.time()
        if self.pending_freq is not None and (now > self.pending_until or (
                now > self.pending_until - 1.1 and self.main_freq_raw() == self.pending_freq)):
            self.pending_freq = None
            self.follow_dial()
        # needle movement alone can wait for the next sweep, a tenth of a second at most
        if not self.fr or self.slow_items(old) != self.slow_items(st):
            self.update()

    def set_frame(self, fr):
        if self.fr and (fr.span != self.fr.span or fr.scope_mode != self.fr.scope_mode
                        or abs(fr.freq_at(425) - self.fr.freq_at(425)) > fr.span):
            self.img.clear()
            self.sweep += 1
        if self.img.add(fr.wf, fr.speed):
            self.sweep += 1              # only a new row needs a new picture
        self.fr = fr
        self.update()

    def set_cat_status(self, ok, msg):
        self.cat_ok, self.cat_msg = ok, msg
        if not ok:
            self.st, self.pending_freq = cat.State(), None
            self.lead.clear()
            self.slide = None
            self.spin = 0.0
        self.update()

    def set_scope_status(self, ok, msg):
        self.scope_ok, self.scope_msg = ok, msg
        if not ok:
            self.fr = None
            self.img.clear()
        self.update()

    # ---- radio access ----------------------------------------------------------
    def send(self, cmd):
        if not self.cat_ok:
            return self.say("Radio not connected")
        if cmd[:2] in cat.RECALLS + ("MD", "BS", "AB", "BA"):    # everything may change now
            self.lead.clear()
            self.pending_freq = None
        self.lead = {k: v for k, v in self.lead.items() if not cmd.startswith(k)}
        try:
            self._send(cmd)
        except cat.CatError as e:
            self.say(str(e))

    def put(self, key, val):
        """Set a level that may change many times a second. Late readings must not pull it back."""
        self.st[key] = val
        self.send(key + val)
        if self.cat_ok:
            self.st[key], self.lead[key] = val, (val, time.time() + 1)
        self.update()

    def say(self, text):
        self.note, self.note_until = text, time.time() + 2.5
        self.update()

    def main_freq_raw(self):
        return self.st.num("FB" if self.st.main_is_b else "FA")

    def sub_freq(self):
        return self.st.num("FA" if self.st.main_is_b else "FB")

    def main_freq(self):
        return self.pending_freq if self.pending_freq is not None else self.main_freq_raw()

    def tune(self, hz):
        if self.st.get("LK") == "1":
            return self.say("Dial is locked")
        hz = int(hz)
        if not 30000 <= hz <= 75000000:
            return self.say("Frequency out of range")
        self.send(f"F{'B' if self.st.main_is_b else 'A'}{hz:09d}")
        if self.cat_ok:
            self.pending_freq, self.pending_until = hz, time.time() + 1.5
        self.update()

    # ---- small drawing helpers -----------------------------------------------
    def text(self, r, s, color=WHITE, px=16, align=Qt.AlignmentFlag.AlignCenter, **kw):
        self.p.setFont(font(px, **kw))
        self.p.setPen(color)
        self.p.drawText(r, align, s)

    def hit(self, r, fn, wheel=None, hold=None):
        self.hits.append((r, fn, wheel, hold))

    def key(self, r, label, on=False, value=None):
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#4a4a4a"))
        g.setColorAt(.5, QColor("#2c2c2c"))
        g.setColorAt(1, QColor("#1c1c1c"))
        self.p.fillRect(r, g)
        self.p.setPen(QPen(QColor("#0a0a0a"), 1))
        self.p.setBrush(Qt.BrushStyle.NoBrush)
        self.p.drawRect(r)
        if value is None:
            self.text(r, label, BLUE if on else WHITE, 17)
        else:
            h = r.height() / 2
            self.text(QRectF(r.x(), r.y() + 3, r.width(), h), label, AMBER, 15)
            self.text(QRectF(r.x(), r.y() + h - 2, r.width(), h), value, WHITE, 18)

    def badge(self, r, s, bg, px=16, fg=WHITE):
        self.p.setPen(Qt.PenStyle.NoPen)
        self.p.setBrush(bg)
        self.p.drawRoundedRect(r, 2, 2)
        self.text(r, s, fg, px)

    # ---- painting --------------------------------------------------------------
    def geometry_map(self):
        s = min(self.width() / FULL_W, self.height() / (H + KEYS_H))
        return s, (self.width() - FULL_W * s) / 2 + LEFT * s, (self.height() - (H + KEYS_H) * s) / 2

    def paintEvent(self, _):
        s, ox, oy = self.geometry_map()
        self.p = p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
                         | QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor("#15171a"))
        p.translate(ox, oy)
        p.scale(s, s)
        p.fillRect(QRectF(0, 0, W, H), Qt.GlobalColor.black)
        self.hits, self.knobs, self.sliders = [], [], []
        self.draw_all_meters()
        self.draw_side()
        self.draw_meter()
        self.draw_vfo()
        top = 110
        if not self.expand:
            self.draw_strip(QRectF(0, 112, 440, 58))
            self.draw_filter(QRectF(446, 112, 354, 58))
            top = 172
        self.draw_status(top)
        scope = QRectF(0, top + 22, W, 420 - top - 22)
        if self.multi:
            scope.setHeight(scope.height() - 112)
            if self.multi == 2:
                self.draw_decode(QRectF(0, 312, 800, 106))
            else:
                self.draw_osc(QRectF(0, 312, 396, 106))
                self.draw_affft(QRectF(402, 312, 398, 106))
        self.draw_scope(scope)
        self.draw_softkeys()
        self.draw_frontkeys()
        if not self.cat_ok:
            self.banner(QRectF(60, 40, 680, 40), "RADIO: " + self.cat_msg)
        if self.note and time.time() < self.note_until:
            self.banner(QRectF(200, 380, 400, 34), self.note)
        if self.entry is not None:
            self.draw_keypad()
        elif self.popup:
            self.draw_popup()
        p.end()
        self.dial.sync()
        self.p = None                # a painter must not outlive the window

    def banner(self, r, s):
        self.badge(r, s, QColor(120, 20, 20, 235), 15)

    def draw_meter(self):
        p, tx = self.p, self.st.get("TX", "0") != "0"
        c, rad = QPointF(118, 251), 208
        sweep = 32.0                                   # degrees either side of vertical

        def at(frac, r):
            a = math.radians(-sweep + 2 * sweep * frac)
            return QPointF(c.x() + r * math.sin(a), c.y() - r * math.cos(a))
        # upper scale: S units on the left 55 %, dB over S9 on the right
        marks = [(raw, lab) for raw, lab in zip(S_CAL[0][1:], ("1", "", "3", "", "5", "", "7", "", "9", "", "+20", "",
                                                                "+40", "", "+60"))]
        arc = QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad)
        s9 = 130 / 255
        for a, b, col in ((0, s9, WHITE), (s9, 1, BLUE)):
            p.setPen(QPen(col, 2))
            p.drawArc(arc, int((90 + sweep - 2 * sweep * a) * 16), int(-2 * sweep * (b - a) * 16))
        for raw, lab in marks:
            col = WHITE if raw <= 130 else BLUE
            p.setPen(QPen(col, 2))
            p.drawLine(at(raw / 255, rad), at(raw / 255, rad + (8 if lab else 5)))
            if lab:
                q = at(raw / 255, rad + 19)
                self.text(QRectF(q.x() - 20, q.y() - 9, 40, 18), lab, col, 14, italic=True)
        self.text(QRectF(0, 14, 20, 20), "S", WHITE, 17, italic=True)
        self.text(QRectF(236, 16, 26, 18), "dB", BLUE, 13, italic=True)
        inner = rad - 24
        p.setPen(QPen(WHITE, 1.5))
        p.drawArc(QRectF(c.x() - inner, c.y() - inner, 2 * inner, 2 * inner), int((90 + sweep) * 16), int(-2 * sweep * 16))
        for raw, lab in ((0, ""), (52, "1.5"), (89, "2"), (126, "3"), (173, "4"), (236, "5")):
            p.setPen(QPen(RED if raw >= 126 else WHITE, 1.5))
            p.drawLine(at(raw / 255, inner), at(raw / 255, inner + 6))
            q = at(raw / 255, inner - 9)
            self.text(QRectF(q.x() - 18, q.y() - 8, 36, 16), lab, RED if raw >= 126 else WHITE, 11, italic=True)
        self.text(QRectF(2, 88, 44, 18), "SWR", WHITE, 14, italic=True)
        raw = (self.rm(6) or 0) if tx else self.st.num("SM0")
        p.setPen(QPen(RED, 3))
        p.drawLine(at(raw / 255, rad - 62), at(raw / 255, rad + 6))
        if self.cat_ok:
            label = f"{float(np.interp(raw, *SWR)):.1f}" if tx else s_units(raw)
            self.text(QRectF(212, 90, 56, 18), label, RED if tx else GREY, 14)
        if self.st.get("RI0", "0")[:1] == "1":
            self.badge(QRectF(84, 88, 70, 18), "HI-SWR", RED, 13)

    def draw_vfo(self):
        st, tx = self.st, self.st.get("TX", "0") != "0"
        main_b = st.main_is_b
        info = st.get("OI" if main_b else "IF", "")
        kind = info[20:21] if len(info) > 20 else "0"
        a_name = {"1": self.channel_name(info[:3]), "2": "MT", "3": "QMB", "5": "PMS"}.get(kind, "VFO-B" if main_b else "VFO-A")
        r = QRectF(272, 8, 104, 22)
        self.badge(r, "TX" if tx else a_name, RED if tx else QColor("#5a5a5a"), 16)
        self.hit(r, lambda: self.send("SV"))
        r = QRectF(272, 32, 104, 24)
        self.badge(r, cat.MODE_NAMES.get(st.get("MD0", ""), "---"), QColor("#7f7fe8"), 18)
        self.hit(r, self.pop_mode)
        self.draw_freq(QRectF(380, 4, 416, 62), self.main_freq(), 60)
        self.text(QRectF(390, 66, 104, 18), "VFO-A" if main_b else "VFO-B", WHITE, 15, italic=True)
        self.badge(QRectF(390, 84, 104, 22), cat.MODE_NAMES.get(st.get("MD1", ""), "---"), QColor("#d01818"), 17)
        clar = st.get("CF000", "00")
        if clar[:1] == "1" or clar[1:2] == "1":
            off = st.get("CF001", "+0000")
            tag = "CLAR " + ("RX" if clar[0] == "1" else "") + ("TX" if clar[1] == "1" else "")
            self.text(QRectF(498, 70, 186, 34), f"{tag} {int(off):+d}", AMBER, 20)
        else:
            fb = self.sub_freq()
            self.text(QRectF(498, 68, 186, 38), group(fb) if fb else "", GREY, 33, italic=True,
                      align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        r = QRectF(692, 72, 104, 30)
        self.p.setPen(QPen(GREY, 1))
        self.p.setBrush(QColor("#161616"))
        self.p.drawRoundedRect(r, 3, 3)
        lev = st.get("SS04", "")
        self.text(r, "LEVEL " + (f"{float(lev):+.1f}" if lev else ""), AMBER, 14)
        self.hit(r, self.pop_level, lambda n: self.level(n * 0.5))

    def draw_freq(self, r, hz, px):
        """Main frequency; each digit is its own wheel target."""
        if not hz:
            return
        s, p = group(hz), self.p
        p.setFont(font(px, italic=True))
        fm = p.fontMetrics()
        dw, sw = fm.horizontalAdvance("0"), fm.horizontalAdvance(".")
        x = r.right() - 4
        p.setPen(QColor("#ff5050") if self.st.get("TX", "0") != "0" else WHITE)
        mult = 1
        for ch in reversed(s):
            w = sw if ch == "." else dw
            x -= w
            cell = QRectF(x, r.y(), w, r.height())
            p.drawText(cell.adjusted(-6, 0, 6, 0), Qt.AlignmentFlag.AlignCenter, ch)
            if ch != ".":
                self.hit(cell, self.open_keypad, lambda n, m=mult: self.tune(self.main_freq() + n * m))
                mult *= 10

    def draw_strip(self, r):
        st = self.st
        w = r.width() / 4
        cells = (("ATT", ("OFF", "6dB", "12dB", "18dB"), st.num("RA0"), "RA0"),
                 ("IPO", ("IPO", "AMP1", "AMP2"), st.num("PA0"), "PA0"),
                 ("DNF", ("OFF", "ON"), st.num("BC0"), "BC0"),
                 ("AGC", AGC, st.num("GT0"), "GT0"))
        for i, (name, opts, v, key) in enumerate(cells):
            c = QRectF(r.x() + i * w, r.y(), w, r.height())
            self.key(c, name, value=opts[v] if key in st and v < len(opts) else "--")
            if name == "DNF":
                self.hit(c, lambda v=v: self.send(f"BC0{1 - v}"))
            elif name == "AGC":
                self.hit(c, lambda v=v: self.pop("AGC", 5, [(o, min(v, 4) == n, f"GT0{n}") for n, o in enumerate(AGC[:5])]))
            else:
                self.hit(c, lambda name=name, opts=opts, v=v, key=key: self.pop(
                    name, len(opts), [(o, v == n, f"{key}{n}") for n, o in enumerate(opts)]))

    def draw_filter(self, r):
        """Pass band shape over the received audio spectrum (0-4 kHz)."""
        p, st = self.p, self.st
        mode = st.get("MD0", "")
        bw = cat.bandwidth(mode, st.num("SH0"))
        sh = st.get("IS0", "0+0000")
        shift = int(sh[1:]) if len(sh) == 6 else 0
        p.setPen(QPen(QColor("#707070"), 1))
        p.drawLine(QPointF(r.x(), r.bottom() - 3), QPointF(r.right(), r.bottom() - 3))
        base, h, mid = r.bottom() - 3, 40, r.center().x()
        px_hz = 170 / 3000                             # screen pixels per Hz
        half = min(max((bw or 2400) * px_hz / 2, 6), 165)
        x0, x1 = mid - half + shift * px_hz, mid + half + shift * px_hz
        shape = QPainterPath(QPointF(x0 - 8, base))
        for q in (QPointF(x0, base - h), QPointF(x1, base - h), QPointF(x1 + 8, base)):
            shape.lineTo(q)
        shape.closeSubpath()
        g = QLinearGradient(0, base - h, 0, base)
        g.setColorAt(0, QColor("#6a6a6a"))
        g.setColorAt(1, QColor("#2a2a2a"))
        p.fillPath(shape, g)
        if self.fr:
            p.save()
            p.setClipPath(shape)
            p.setPen(QPen(QColor("#d8d8d8"), 1))
            a = np.frombuffer(self.fr.af_fft, np.uint8)
            n = int(x1 - x0) + 16
            top_bin = min(len(a) - 1, max(8, int((bw or 2400) / 20 * 1.15)))
            for i in range(0, n, 2):
                v = a[int(i / n * top_bin)] / 255 * (h - 8)
                p.drawLine(QPointF(x0 - 8 + i, base), QPointF(x0 - 8 + i, base - v))
            p.restore()
        p.setPen(QPen(WHITE, 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape)
        p.setPen(QPen(AMBER, 2))
        if st.get("BP00", "000") == "001":             # manual notch
            x = x0 + (x1 - x0) * min(1, st.num("BP01") * 10 / max(bw or 3000, 1))
            p.drawPolyline(QPolygonF([QPointF(x - 5, base - h), QPointF(x, base), QPointF(x + 5, base - h)]))
        if st.get("CO00", "0000") == "0001":           # contour
            x = x0 + (x1 - x0) * min(1, st.num("CO01") / max(bw or 3000, 1))
            p.drawArc(QRectF(x - 12, base - h - 12, 24, 24), 180 * 16, 180 * 16)
        self.text(QRectF(r.right() - 92, r.y(), 90, 16), f"{bw} Hz" if bw else "WIDTH auto", BLUE, 12,
                  align=Qt.AlignmentFlag.AlignRight)
        if mode and mode not in "54ADBF":
            self.hit(r, self.pop_width, self.step_width)

    def draw_status(self, y):
        st = self.st
        icons = [("PROC", st.get("PR0") == "1"), ("KEYER", st.get("KR") == "1"), ("MONI", st.get("ML0") == "001"),
                 ("TUNE", st.get("AC", "000")[2:] in ("1", "3")), ("BK-IN", st.get("BI") == "1"),
                 ({"1": "+", "2": "-"}.get(st.get("OS0", "0"), ""), st.get("OS0", "0") in "12"),
                 ({"1": "TSQ", "2": "ENC"}.get(st.get("CT0", "0"), ""), st.get("CT0", "0") in "12"),
                 ("DNF", st.get("BC0") == "1"), ("NB", st.get("NB0") == "1"), ("DNR", st.get("NR0") == "1"),
                 ("SPLIT", st.get("ST") == "1"), ("LOCK", st.get("LK") == "1"),
                 ("TXW", st.get("TS") == "1"), ("S.REC", st.get("LM1") == "1"), ("MSG", st.get("PB0", "0") != "0")]
        x = 4
        self.p.setFont(font(13))
        fm = self.p.fontMetrics()
        for name, on in icons:
            if on and name:
                w = fm.horizontalAdvance(name) + 8
                self.text(QRectF(x, y + 2, w, 18), name, RED if name == "TUNE" else WHITE, 13)
                x += w
        if self.fr:
            m = "CENTER" if self.fr.centered else "CURSOR" if self.fr.scope_mode in (1, 6, 7) else "FIX"
            sp = SPEEDS[min(st.num("SS00") // 10000, 5)] if "SS00" in st else ""
            self.text(QRectF(500, y + 2, 296, 18), f"{m}  {sp}  SPAN  {self.fr.span // 1000}kHz", BLUE, 14,
                      align=Qt.AlignmentFlag.AlignRight)

    def view_x(self, r, hz):
        """Frequency to x, and back below. The view shows exactly the span."""
        return r.x() + (self.fr.index_of(hz) - 30) / frame.SPAN_POINTS * r.width()

    def view_freq(self, r, x):
        return self.fr.freq_at(30 + (x - r.x()) / r.width() * frame.SPAN_POINTS)

    def draw_scope(self, r):
        p = self.p
        axis = QRectF(r.x(), r.bottom() - 14, r.width(), 14)
        r = QRectF(r.x(), r.y(), r.width(), r.height() - 15)
        self.scope_rect = r
        if not self.fr:
            return self.text(r, "SCOPE: " + (self.scope_msg or "waiting for data"), GREY, 16)
        w, h = int(r.width()), int(r.height())
        if self.dss:
            self.draw_walls(r)
            self._blit(self.img.dss, w, h, r)
        else:
            sh = int(h * 0.42)
            p.setPen(QPen(QColor("#303030"), 1))
            for i in range(1, 6):
                p.drawLine(QPointF(0, r.y() + sh * i / 6), QPointF(W, r.y() + sh * i / 6))
            for i in range(1, 10):
                p.drawLine(QPointF(W * i / 10, r.y()), QPointF(W * i / 10, r.y() + sh))
            v = self.img.trace(w)
            path = QPainterPath(QPointF(0, r.y() + sh))
            for i, a in enumerate(v):
                path.lineTo(i, r.y() + sh - a * (sh - 4))
            path.lineTo(w, r.y() + sh)
            p.fillPath(path, QBrush(QColor("#e8e8e8")))
            self._blit(self.img.waterfall, w, h - sh - 1, QRectF(r.x(), r.y() + sh + 1, w, h - sh - 1))
        # frequency labels
        f, span = self.fr, self.fr.span
        for i in range(5):
            x = r.x() + r.width() * (0.1 + 0.2 * i)
            hz = self.view_freq(r, x)
            s = f"{(hz - f.freq_a) / 1000:+g}k" if f.centered and i != 2 else group(round(hz))
            self.text(QRectF(x - 60, axis.y(), 120, 14), s, QColor("#c8c8c8"), 11, bold=False)
            p.setPen(QPen(GREY, 1))
            p.drawLine(QPointF(x, axis.y() - 2), QPointF(x, axis.y() + 1))
        if span and self.st.get("SS02", "1")[:1] != "0":
            split = self.st.get("ST") == "1" or self.st.get("FT") == "1"
            if split:
                self.marker(r, self.sub_freq(), RED)
            # in CENTER mode the picture is centred on the radio, so the marker stays put while tuning
            self.marker(r, f.freq_a if f.centered else self.main_freq() or f.freq_a, GREEN if split else RED)
        self.hit(r, None, lambda n: self.tune(self.main_freq() + n * self.wheel_step()))

    def wheel_step(self):
        return 10 if not self.fr or self.fr.span <= 50000 else 100

    def _blit(self, make, w, h, r):
        """Draw a scope picture, building it only once per sweep."""
        key = (self.sweep, make.__name__, w, h)
        if self.cache.get("key") != key:
            a = np.ascontiguousarray(make(w, h))
            im = QImage(a.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()
            self.cache = {"key": key, "image": im}
        self.p.drawImage(r, self.cache["image"])

    def draw_walls(self, r):
        p = self.p
        p.setPen(QPen(QColor("#4c4c4c"), 1))
        inset, by = r.width() * 0.18, r.y() + r.height() * 0.42
        for sx in (1, -1):
            def x(t):
                return r.x() + t * inset if sx > 0 else r.right() - t * inset
            for i in range(6):
                t = i / 5
                floor = r.bottom() + (by - r.bottom()) * t
                roof = r.y() + r.height() * 0.05 * t
                p.drawLine(QPointF(x(t), floor), QPointF(x(t), roof))
                k = i / 5
                p.drawLine(QPointF(x(0), r.bottom() + (r.y() - r.bottom()) * k),
                           QPointF(x(1), by + (r.y() + r.height() * 0.05 - by) * k))

    def marker(self, r, hz, color):
        x = self.view_x(r, hz)
        if r.left() <= x <= r.right():
            self.p.setPen(QPen(color, 1.4))
            self.p.drawLine(QPointF(x, r.y() + 8), QPointF(x, r.bottom()))
            self.p.setBrush(color)
            self.p.drawPolygon(QPolygonF([QPointF(x - 6, r.y()), QPointF(x + 6, r.y()), QPointF(x, r.y() + 10)]))

    def draw_osc(self, r):
        p = self.p
        ss = self.st.get("SS07", "00000").ljust(5, "0")
        self.text(QRectF(r.x() + 4, r.y(), 200, 16), "OSCILLOSCOPE", BLUE, 13, align=Qt.AlignmentFlag.AlignLeft)
        t = int(ss[2]) if ss[2].isdigit() else 0
        self.text(QRectF(r.right() - 104, r.y(), 100, 16), OSC_TIMES[min(t, 5)] + "/Div", BLUE, 13,
                  align=Qt.AlignmentFlag.AlignRight)
        g = r.adjusted(1, 18, -1, -1)
        self.grid(g, 8, 4)
        if self.fr:
            a = np.frombuffer(self.fr.af_osc, np.uint8).astype(float) - 128
            n = len(a) - 1
            p.setPen(QPen(QColor("#20e8e8"), 1.2))
            p.drawPolyline(QPolygonF([QPointF(g.x() + i / n * g.width(), g.center().y() - v / 128 * g.height() / 2)
                                      for i, v in enumerate(a)]))
        self.hit(r, lambda: self.pop("OSCILLOSCOPE TIME/DIV", 3, [
            (o, n == t, f"SS07{ss[0]}{ss[1]}{n}{ss[3:]}") for n, o in enumerate(OSC_TIMES)]))

    def draw_affft(self, r):
        p = self.p
        ss = self.st.get("SS07", "00000").ljust(5, "0")
        att = int(ss[0]) if ss[0].isdigit() else 0
        self.text(QRectF(r.x() + 4, r.y(), 200, 16), "AF-FFT", BLUE, 13, align=Qt.AlignmentFlag.AlignLeft)
        self.text(QRectF(r.right() - 104, r.y(), 100, 16), f"ATT {att * 10}dB", BLUE, 13,
                  align=Qt.AlignmentFlag.AlignRight)
        g = r.adjusted(1, 18, -1, -14)
        self.grid(g, 8, 4)
        if self.fr:
            a = np.frombuffer(self.fr.af_fft, np.uint8)
            path = QPainterPath(QPointF(g.x(), g.bottom()))
            for i, v in enumerate(a):
                path.lineTo(g.x() + i / (len(a) - 1) * g.width(), g.bottom() - v / 255 * g.height())
            path.lineTo(g.right(), g.bottom())
            p.fillPath(path, QBrush(QColor("#8f8fff")))
        for i in range(5):
            x = min(max(g.x() + i / 4 * g.width(), g.x() + 12), g.right() - 14)
            self.text(QRectF(x - 20, g.bottom(), 40, 13), f"{i}k", GREY, 10, bold=False)
        self.hit(r, lambda: self.pop("AF-FFT ATT", 3, [
            (o, n == att, f"SS07{n}{ss[1:]}") for n, o in enumerate(("0dB", "10dB", "20dB"))]))

    def grid(self, g, nx, ny):
        self.p.setPen(QPen(QColor("#2c2c2c"), 1))
        for i in range(nx + 1):
            self.p.drawLine(QPointF(g.x() + g.width() * i / nx, g.y()), QPointF(g.x() + g.width() * i / nx, g.bottom()))
        for i in range(ny + 1):
            self.p.drawLine(QPointF(g.x(), g.y() + g.height() * i / ny), QPointF(g.right(), g.y() + g.height() * i / ny))

    def draw_softkeys(self):
        fr = self.fr
        name = "CENTER" if not fr or fr.centered else "CURSOR" if fr.scope_mode in (1, 6, 7) else "FIX"
        items = ((name, False, self.next_scope_mode), ("3DSS", self.dss, lambda: self.toggle("dss")),
                 ("DECODE" if self.multi == 2 else "MULTI", bool(self.multi), self.next_multi), ("EXPAND", self.expand, lambda: self.toggle("expand")),
                 ("SPAN", False, self.pop_span), ("SPEED", False, self.pop_speed))
        for i, (s, on, fn) in enumerate(items):
            r = QRectF(i * W / 6, 424, W / 6, 56)
            self.key(r, s, on)
            self.hit(r, fn)

    def draw_frontkeys(self):
        st = self.st

        def pct(key, top):
            return f"{st.num(key) * 100 // top}%" if key in st else "--"
        items = (("BAND", "", self.pop_band, None), ("MODE", "", self.pop_mode, None),
                 ("A/B", "", lambda: self.send("SV"), None), ("A=B", "", lambda: self.send("BA" if self.st.main_is_b else "AB"), None),
                 ("NB", "ON" if st.get("NB0") == "1" else "OFF", lambda: self.send(f"NB0{1 - st.num('NB0')}"), None),
                 ("DNR", "ON" if st.get("NR0") == "1" else "OFF", lambda: self.send(f"NR0{1 - st.num('NR0')}"), None),
                 ("AF", pct("AG0", 255), lambda: self.pop_gain("AF GAIN", "AG0", 255), lambda n: self.gain("AG0", n * 3, 255)),
                 ("RF", pct("RG0", 255), lambda: self.pop_gain("RF GAIN", "RG0", 255), lambda n: self.gain("RG0", n * 5, 255)),
                 ("SQL", pct("SQ0", 100), lambda: self.pop_gain("SQUELCH", "SQ0", 100), lambda n: self.gain("SQ0", n, 100)))
        w = W / len(items)
        for i, (s, v, fn, wheel) in enumerate(items):
            r = QRectF(i * w + 2, H + 6, w - 4, KEYS_H - 8)
            self.p.setPen(QPen(QColor("#555a60"), 1))
            self.p.setBrush(QColor("#2a2d31"))
            self.p.drawRoundedRect(r, 5, 5)
            if v:
                self.text(QRectF(r.x(), r.y() + 3, r.width(), 20), s, WHITE, 14)
                self.text(QRectF(r.x(), r.y() + 22, r.width(), 18), v, AMBER if v != "OFF" else GREY, 13)
            else:
                self.text(r, s, WHITE, 15)
            self.hit(r, fn, wheel)

    # ---- actions ---------------------------------------------------------------
    def toggle(self, name):
        setattr(self, name, not getattr(self, name))
        self.update()

    def next_scope_mode(self):
        """CENTER > CURSOR > FIX, keeping the radio's own 3DSS / waterfall choice."""
        cur = self.st.get("SS06", "4")[:1]
        for fam in ("012", "369", "47A"):
            if cur in fam:
                self.send(f"SS06{fam[(fam.index(cur) + 1) % 3]}0000")

    def level(self, d):
        try:
            v = float(self.st["SS04"])
        except (KeyError, ValueError):
            return
        v = max(-30.0, min(30.0, v + d))
        self.put("SS04", f"{v:+05.1f}")

    def gain(self, key, d, top):
        if key in self.st:
            v = max(0, min(top, self.st.num(key) + d))
            self.put(key, f"{v:03d}")

    def step_width(self, n):
        top = 23 if self.st.get("MD0", "") in "12" else 21
        v = max(1, min(top, self.st.num("SH0") + n))
        self.put("SH0", f"0{v:02d}")

    # ---- pop-ups ---------------------------------------------------------------
    def pop(self, title, cols, items, keep=False):
        def act(c):
            def go():
                if not keep:
                    self.popup = None
                c() if callable(c) else self.send(c)
            return go
        self.popup = (title, cols, [(lab, sel, act(c)) for lab, sel, c in items])
        self.update()

    def pop_span(self):
        cur = self.st.get("SS05", "")[:1]
        self.pop("SPAN", 4, [(s, cur == str(i), f"SS05{i}0000") for i, s in enumerate(SPAN_NAMES)])

    def pop_speed(self):
        cur = self.st.get("SS00", "")[:1]
        self.pop("SPEED", 3, [(s, cur == str(i), f"SS00{i}0000") for i, s in enumerate(SPEEDS)])

    def pop_mode(self):
        cur = self.st.get("MD0", "")
        self.pop("MODE", 5, [(cat.MODE_NAMES[m], cur == m, f"MD0{m}") for m in "12375D4BA8CF69E"])

    def pop_band(self):
        self.pop("BAND (MHz)", 4, [(b, False, f"BS{i:02d}") for i, b in enumerate(BANDS)])

    def pop_width(self):
        m, cur = self.st.get("MD0", ""), self.st.num("SH0")
        n = 24 if m in "12" else 22
        self.pop("WIDTH (Hz)", 6, [(str(cat.bandwidth(m, i)), cur == i, f"SH00{i:02d}") for i in range(1, n)])

    def pop_level(self):
        self.pop("SCOPE LEVEL", 4, [(f"{d:+g}", False, lambda d=d: self.level(d)) for d in (-5, -0.5, 0.5, 5)], keep=True)

    def pop_gain(self, title, key, top):
        self.pop(title, 4, [(f"{d:+d}%", False, lambda d=d: self.gain(key, round(d * top / 100), top))
                            for d in (-10, -2, 2, 10)], keep=True)

    def shade(self):
        """Dim everything behind a pop-up; a click there closes it."""
        everything = QRectF(-LEFT, 0, FULL_W, H + KEYS_H)
        self.p.fillRect(everything, QColor(0, 0, 0, 130))
        self.hits, self.knobs, self.sliders = [(everything, self.close_popup, None, None)], [], []

    def draw_popup(self):
        title, cols, items = self.popup
        self.shade()
        if title in ("FUNCTION", "MESSAGE"):
            return self.draw_func() if title == "FUNCTION" else self.draw_message()
        bw, bh, gap = min(118, 720 / cols - 8), 46, 8
        rows = math.ceil(len(items) / cols)
        w, h = cols * (bw + gap) + gap, rows * (bh + gap) + gap + 28
        w = max(w, 260)
        r = QRectF((W - w) / 2, (H - h) / 2, w, h)
        self.panel_box(r, title)
        x0 = r.x() + (w - (cols * (bw + gap) - gap)) / 2
        for i, (lab, sel, fn) in enumerate(items):
            b = QRectF(x0 + i % cols * (bw + gap), r.y() + 32 + i // cols * (bh + gap), bw, bh)
            self.silver(b, lab, sel)
            if sel is None:                            # not available yet
                self.p.fillRect(b, QColor(110, 116, 110, 170))
            self.hit(b, fn)

    def panel_box(self, r, title):
        self.hit(r, lambda: None)
        self.p.fillRect(r, QColor("#8c938c"))
        self.p.fillRect(QRectF(r.x() + 4, r.y() + 4, r.width() - 8, 22), QColor("#4a4a4a"))
        self.text(QRectF(r.x(), r.y() + 4, r.width(), 22), title, WHITE, 16)

    def silver(self, b, lab, sel=False):
        g = QLinearGradient(b.topLeft(), b.bottomLeft())
        g.setColorAt(0, QColor("#2a80ff" if sel else "#f8f8f8"))
        g.setColorAt(1, QColor("#0a50e0" if sel else "#b4b4b4"))
        self.p.setPen(QPen(QColor("#505050"), 1))
        self.p.setBrush(QBrush(g))
        self.p.drawRoundedRect(b, 3, 3)
        self.text(b, lab, WHITE if sel else QColor("#101010"), 18)

    def close_popup(self):
        self.popup = self.entry = None
        self.update()

    def open_keypad(self):
        self.popup, self.entry = None, ""
        self.update()

    def draw_keypad(self):
        self.shade()
        r = QRectF(240, 90, 320, 320)
        self.panel_box(r, "FREQUENCY (MHz)")
        box = QRectF(r.x() + 10, r.y() + 32, 300, 44)
        self.p.fillRect(box, Qt.GlobalColor.black)
        self.text(box, self.entry or "_", AMBER, 30)
        for i, k in enumerate("789456123.0<"):
            b = QRectF(r.x() + 10 + i % 3 * 76, r.y() + 86 + i // 3 * 57, 70, 50)
            self.silver(b, "BS" if k == "<" else k)
            self.hit(b, lambda k=k: self.keypad(k))
        for i, k in enumerate(("CLR", "ENT")):
            b = QRectF(r.x() + 238, r.y() + 86 + i * 114, 72, 107)
            self.silver(b, k, k == "ENT")
            self.hit(b, lambda k=k: self.keypad(k))

    def keypad(self, k):
        if k == "<":
            self.entry = self.entry[:-1]
        elif k == "CLR":
            self.entry = ""
        elif k == "ENT":
            try:
                hz = round(float(self.entry) * 1e6)
            except ValueError:
                hz = 0
            self.entry = None
            if hz:
                self.tune(hz)
        elif len(self.entry) < 10 and not (k == "." and "." in self.entry):
            self.entry += k
        self.update()

    # ---- input -------------------------------------------------------------------
    def to_screen(self, pos):
        s, ox, oy = self.geometry_map()
        return QPointF((pos.x() - ox) / s, (pos.y() - oy) / s)

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        q = self.to_screen(e.position())
        self.press_at = q
        self.spin = 0.0                  # any press stops the flywheel
        if self.grab_slider(q) or self.grab_knob(q):
            return
        for r, fn, _, hold in reversed(self.hits):
            if r.contains(q):
                if hold:
                    self.begin_hold(fn, hold)
                elif fn:
                    fn()
                elif self.fr and self.fr.span and r == self.scope_rect:
                    hz = self.view_freq(r, q.x())
                    near = self.scope_clicked(hz)
                    self.tune(tune_round(hz, self.fr.span) if near == hz else round(near / 10) * 10)
                return

    def wheelEvent(self, e):
        self.spin = 0.0
        q = self.to_screen(e.position())
        for i, (r, _, wheel, _) in reversed(list(enumerate(self.hits))):
            if r.contains(q):
                if i != self.wheel_on:             # touchpads send many small steps: add them up
                    self.wheel_on, self.wheel_acc = i, 0
                self.wheel_acc += e.angleDelta().y() or e.angleDelta().x()
                n = int(self.wheel_acc / 120)
                self.wheel_acc -= n * 120
                if wheel and n:
                    wheel(n)
                return

    def resizeEvent(self, _):
        self.dial.place()

    def closeEvent(self, e):
        self.spot_off()
        self.stop_message()
        e.ignore()                   # the program ends from here; see __main__
        self.closing.emit()

    def keyPressEvent(self, e):
        k, t = e.key(), e.text()
        self.spin = 0.0
        if self.entry is not None:
            if t and t in "0123456789.":
                self.keypad(t)
            elif t == ",":
                self.keypad(".")
            elif k == Qt.Key.Key_Backspace:
                self.keypad("<")
            elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.keypad("ENT")
            elif k == Qt.Key.Key_Escape:
                self.close_popup()
        elif k == Qt.Key.Key_Escape:
            self.close_popup()
        elif t and t in "0123456789":
            self.open_keypad()
            self.keypad(t)
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            d = {Qt.Key.Key_Left: -10, Qt.Key.Key_Right: 10, Qt.Key.Key_Up: 1000, Qt.Key.Key_Down: -1000}[k]
            self.tune(self.main_freq() + d)
        else:
            super().keyPressEvent(e)

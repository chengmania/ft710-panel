"""Everything around the screen: the meter column, front panel keys and knobs.

SPDX-License-Identifier: GPL-3.0-or-later
Key names, knob functions and tuning steps follow the FT-710 operation manual.
"""
import math
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QBrush, QColor, QConicalGradient, QLinearGradient, QPainter, QPen, QPixmap,
                           QRadialGradient)
from PySide6.QtWidgets import QWidget

from . import cat

# raw reading -> value, from Hamlib's ft710.h
S_RAW, S_DB = (0, 12, 27, 40, 55, 65, 80, 95, 112, 130, 150, 172, 190, 220, 240, 255), \
    (-54, -48, -42, -36, -30, -24, -18, -12, -6, 0, 10, 20, 30, 40, 50, 60)
PO = ((0, 27, 94, 147, 176, 205), (0, 5, 25, 50, 75, 100))
SWR = ((0, 26, 52, 89, 126, 173, 236, 255), (1, 1.2, 1.5, 2, 3, 4, 5, 25))
ID = ((0, 53, 65, 78, 86, 98, 107), (0, 5, 6, 7, 8, 9, 10))
COMP = ((0, 40, 60, 85, 135, 150, 175, 195, 220), (0, 2.5, 5, 7.5, 10, 12.5, 15, 17.5, 20))
VDD = ((0, 255), (0, 13.8 * 255 / 192))

FUNCS = {"1": "LEVEL", "2": "PEAK", "3": "COLOR", "4": "CONTRAST", "5": "DIMMER", "G": "CW PITCH",
         "7": "MIC GAIN", "8": "PROC LEVEL", "9": "AMC LEVEL", "A": "VOX GAIN", "B": "VOX DELAY", "C": "ANTI VOX",
         "D": "RF POWER", "E": "MONI LEVEL", "F": "CW SPEED", "H": "BK-DELAY", "6": "M-GROUP", "0": "---", "a": "AESS", "c": "AESS-CF"}


def delay_ms(v: int) -> str:
    return f"{(30, 50, 100, 150, 200, 250)[v] if v < 6 else (v - 3) * 100} ms"


# Plain levels: FUNC item -> (CAT key, digits, lowest, highest, text)
LEVELS = {"7": ("MG", 3, 0, 100, str), "9": ("AO", 3, 1, 100, str), "A": ("VG", 3, 0, 100, str),
          "B": ("VD", 2, 0, 33, delay_ms), "C": ("AV", 3, 0, 100, str), "D": ("PC", 3, 5, 100, "{} W".format),
          "F": ("KS", 3, 4, 60, "{} wpm".format), "G": ("KP", 2, 0, 75, lambda v: f"{300 + v * 10} Hz"),
          "H": ("SD", 2, 0, 33, delay_ms), "a": ("AS1", 3, 0, 100, "{} %".format)}
# Levels with an off position: FUNC item -> (CAT key, lowest, switch key, off, on)
SWITCHED = {"E": ("ML1", 0, "ML0", "000", "001")}
GROUPS = ("001", "020", "040", "060", "080", "P1L", "501")     # first channel of each memory group
VOICE = "125D4B"                                               # modes with voice messages
DSPS = ("STEP", "SHIFT", "WIDTH", "NOTCH", "CONTOUR", "APF")
CW = "37"
LEFT_W = 180
WHITE, GREY, AMBER = QColor("#ffffff"), QColor("#8a8f94"), QColor("#f0b428")
RED, GREEN, BLUE = QColor("#ff3030"), QColor("#35d435"), QColor("#8f8fff")


def dial_step(mode: str, fn: str) -> int:
    """Hz per dial step; fn is the FN answer: 0 normal, 1 FINE, 2 FAST."""
    t = (100, 10, 1000) if mode in tuple("5D4BAF") else (20, 1, 100) if mode in tuple("1237") else (10, 1, 100)
    return t[int(fn) if fn in ("0", "1", "2") else 0]


class Controls:
    """Mixed into Panel; uses its drawing helpers and send()."""

    def init_controls(self):
        self.knobs = []              # (centre, radius, steps per turn, turn, press, hold)
        self.step_on = False         # STEP is ours: the radio has no CAT command to select it
        self.last_sf1 = None
        self.side = {}               # cached picture of the keys and knobs
        self.drag = None             # [knob, last position, leftover angle, total angle]
        self.lead = {}               # settings just changed here: key -> (value, valid until)
        self.sliders = []            # (touch area, track, key, full scale)
        self.slide = None            # [key, full scale, track, grab offset]
        self.rfsql = "RG0"           # what the RF GAIN/SQL slider controls
        self.spotting = False
        self.dial_freq = 0
        self.func_local = None       # AESS and AESS-CF: the radio has no CAT code to put them on its FUNC knob
        self.last_sf0 = None
        self.group_try = (0, 0.0)
        self.msg_stop = ()           # commands that end the message we started
        self.fly = False             # flywheel on/off
        self.spin = 0.0              # dial speed while it coasts, degrees per second
        self.moves = []              # recent hand movements: (time, degrees)
        self.spin_timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.spin_timer.timeout.connect(self.coast)
        self.faces = {}
        self.wheel_on, self.wheel_acc = -1, 0
        self.held = None             # short-press action waiting for release
        self.hold_fn = None
        self.hold_timer = QTimer(self, singleShot=True, interval=700)
        self.hold_timer.timeout.connect(self.do_hold)

    # ---- press, hold and turn --------------------------------------------------
    def begin_hold(self, short, long):
        self.held, self.hold_fn = short, long
        self.hold_timer.start()

    def do_hold(self):
        fn, self.held, self.hold_fn = self.hold_fn, None, None
        if fn:
            fn()

    def grab_knob(self, q):
        for k in self.knobs:
            d = q - k[0]
            if math.hypot(d.x(), d.y()) <= k[1]:
                self.drag = [k, d, 0.0, 0.0]
                self.moves.clear()
                if k[4] or k[5]:
                    self.begin_hold(k[4], k[5])
                return True
        return False

    def mouseMoveEvent(self, e):
        if self.slide:
            self.slide_to(self.to_screen(e.position()).x())
        elif self.drag:
            self.turn_by_pointer(self.to_screen(e.position()))

    def turn_by_pointer(self, q):
        """Turn the held knob by how far the pointer moved around it."""
        k, last, left, total = self.drag
        d = q - k[0]
        self.drag[1] = d
        r0, r1 = math.hypot(last.x(), last.y()), math.hypot(d.x(), d.y())
        if min(r0, r1) < 1:
            return
        turn = math.degrees(math.atan2(last.x() * d.y() - last.y() * d.x(), last.x() * d.x() + last.y() * d.y()))
        # Near the middle a tiny movement is a huge angle. Fade it out there, so crossing the
        # centre is calm instead of making the knob jump.
        turn *= min(1.0, (min(r0, r1) / (0.55 * k[1])) ** 2)
        total += abs(turn)
        if total > 4:                                    # turning, not pressing
            self.held = self.hold_fn = None
            self.hold_timer.stop()
        left += turn
        n = int(left / (360 / k[2]))
        self.drag[2:] = [left - n * 360 / k[2], total]
        if k[3] == self.turn_dial and self.can_tune():
            self.moves.append((time.monotonic(), turn))
            self.dial.follow_hand(turn)
        if n:
            k[3](n)

    def coast(self):
        """The flywheel: keep turning, a little slower every moment."""
        now = time.monotonic()
        dt, self.spin_at = min(now - self.spin_at, 0.1), now
        self.spin *= math.exp(-dt / 0.7)
        if abs(self.spin) < 25 or not self.can_tune() or self.popup or self.entry is not None:
            self.spin = 0.0
            self.spin_timer.stop()
            return
        turn = self.spin * dt
        self.dial.follow_hand(turn)
        self.spin_left += turn
        n = int(self.spin_left / 1.8)
        self.spin_left -= n * 1.8
        if n:
            self.turn_dial(n)

    def dial_led(self):
        """True while the hand or the flywheel moves the drawn dial itself."""
        return bool(self.spin or (self.drag and self.drag[0][3] == self.turn_dial))

    def can_tune(self):
        return self.cat_ok and self.st.get("LK") != "1" and bool(self.main_freq())

    def mouseReleaseEvent(self, e):
        self.hold_timer.stop()
        if self.fly and self.drag and self.drag[0][3] == self.turn_dial:
            now = time.monotonic()
            v = sum(t for at, t in self.moves if now - at < 0.1) / 0.1
            if abs(v) > 150:                             # a flick, not a careful stop
                self.spin = max(-1080.0, min(1080.0, v))
                self.spin_left, self.spin_at = self.drag[2], now
                self.spin_timer.start()
        fn, self.held, self.hold_fn, self.drag, self.slide = self.held, None, None, None, None
        self.spot_off()
        if fn:
            fn()

    # ---- meters ------------------------------------------------------------------
    def rm(self, n):
        v = self.st.get(f"RM{n}", "")[:3]
        return int(v) if v.isdigit() else None

    GAUGES = (  # name, full scale (raw), marks, start of the coloured part
        ("S", 255, ((12, "1"), (40, "3"), (65, "5"), (95, "7"), (130, "9"), (172, "+20"), (220, "+40"), (255, "+60")), 130),
        ("PO", 225, ((0, "0"), (27, "5"), (94, "25"), (147, "50"), (205, "100")), 205),
        ("ALC", 255, ((0, "0"), (64, ""), (128, "50"), (191, ""), (255, "100")), 999),
        ("COMP", 220, ((0, "0"), (60, "5"), (135, "10"), (175, "15"), (220, "20")), 135),
        ("ID", 118, ((0, "0"), (53, "5"), (78, "7"), (107, "10")), 999),
        ("VDD", 255, ((0, "0"), (70, "5"), (139, "10"), (192, "13.8"), (222, "16")), 222))
    GX, GW, GH, GR, SWEEP = -174, 166, 88, 134, 31.0

    def gauge_at(self, i, frac, rad):
        a = math.radians(-self.SWEEP + 2 * self.SWEEP * min(max(frac, 0), 1.02))
        return QPointF(self.GX + self.GW / 2 + rad * math.sin(a), 24 + i * self.GH + self.GR - rad * math.cos(a))

    def gauge_values(self):
        """[(raw or None, text)] in the order of GAUGES."""
        st, tx = self.st, self.st.get("TX", "0") != "0"
        out = []
        if tx or "SM0" not in st:
            out.append((None, "--"))
        else:
            raw = st.num("SM0")
            db = float(np.interp(raw, S_RAW, S_DB))
            out.append((raw, f"S9+{db:.0f}" if db >= 1 else f"S{max(0, round(9 + db / 6))}"))
        for n, cal, fmt, only_tx in (
                (5, PO, lambda v: f"{v:.0f} W", True), (4, ((0, 255), (0, 100)), lambda v: f"{v:.0f} %", True),
                (3, COMP, lambda v: f"{v:.0f} dB", True),
                (7, ID, lambda v: f"{v:.1f} A" if v < 10 else "10+ A", False), (8, VDD, lambda v: f"{v:.1f} V", False)):
            v = self.rm(n) if tx or not only_tx else None
            out.append((v, "--" if v is None else fmt(float(np.interp(v, *cal)))))
        return out

    def draw_all_meters(self):
        p = self.p
        s = self.geometry_map()[0] * self.devicePixelRatioF()
        if self.faces.get("s") != s:                     # the scales never change: draw them once
            pm = QPixmap(max(1, math.ceil(LEFT_W * s)), max(1, math.ceil(532 * s)))
            pm.fill(QColor("#15171a"))
            self.p = QPainter(pm)
            self.p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
            self.p.scale(s, s)
            self.p.translate(LEFT_W, 0)
            for i in range(len(self.GAUGES)):
                self.draw_face(i)
            self.p.end()
            self.p, self.faces = p, {"s": s, "pm": pm}
        pm = self.faces["pm"]
        p.drawPixmap(QRectF(-LEFT_W, 0, pm.width() / s, pm.height() / s), pm, QRectF(pm.rect()))
        for i, (raw, text) in enumerate(self.gauge_values()):
            y, live = 4 + i * self.GH, raw is not None
            self.text(QRectF(self.GX + 66, y + 62, self.GW - 74, 20), text, AMBER if live else GREY, 15,
                      Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            f = (raw or 0) / self.GAUGES[i][1]
            p.setPen(QPen(RED if live else QColor("#5a2222"), 2.2))
            p.drawLine(self.gauge_at(i, f, self.GR - 34), self.gauge_at(i, f, self.GR + 5))

    def draw_face(self, i):
        p, (name, full, marks, hot) = self.p, self.GAUGES[i]
        r = QRectF(self.GX, 4 + i * self.GH, self.GW, self.GH - 4)
        p.setPen(QPen(QColor("#3a3e43"), 1))
        p.setBrush(Qt.GlobalColor.black)
        p.drawRoundedRect(r, 6, 6)
        c = QPointF(r.center().x(), 24 + i * self.GH + self.GR)
        arc = QRectF(c.x() - self.GR, c.y() - self.GR, 2 * self.GR, 2 * self.GR)
        colour, split = (BLUE if name == "S" else RED), min(hot / full, 1)
        for a, b, col in ((0, split, WHITE), (split, 1, colour)):
            if b > a:
                p.setPen(QPen(col, 2))
                p.drawArc(arc, round((90 + self.SWEEP - 2 * self.SWEEP * a) * 16), round(-2 * self.SWEEP * (b - a) * 16))
        for raw, lab in marks:
            col = colour if raw > hot else WHITE
            p.setPen(QPen(col, 1.6))
            p.drawLine(self.gauge_at(i, raw / full, self.GR), self.gauge_at(i, raw / full, self.GR + 6))
            q = self.gauge_at(i, raw / full, self.GR + 13)
            x = min(max(q.x(), r.x() + 11), r.right() - 11)
            self.text(QRectF(x - 20, q.y() - 7, 40, 14), lab, col, 10.5, italic=True)
        self.text(QRectF(r.x() + 8, r.y() + 62, 80, 20), "S-METER" if name == "S" else name, WHITE, 14,
                  Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, italic=True)

    # ---- keys and knobs ------------------------------------------------------------
    def box(self, r):
        self.p.setPen(QPen(QColor("#3a3e43"), 1))
        self.p.setBrush(QColor("#1d2023"))
        self.p.drawRoundedRect(r, 8, 8)

    def button(self, r, label, value="", on=False, fn=None, wheel=None, hold=None):
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#3c4147"))
        g.setColorAt(1, QColor("#24272b"))
        self.p.setPen(QPen(AMBER if on else QColor("#5a6067"), 1.4))
        self.p.setBrush(QBrush(g))
        self.p.drawRoundedRect(r, 6, 6)
        if value:
            h = r.height() / 2
            self.text(QRectF(r.x(), r.y() + 3, r.width(), h), label, WHITE, 14)
            self.text(QRectF(r.x(), r.y() + h - 3, r.width(), h), value, AMBER if on else GREY, 13)
        else:
            self.text(r, label, AMBER if on else WHITE, 14)
        self.hit(r, fn, wheel, hold)

    def small_knob(self, c, rad, frac, turn, press, hold):
        p = self.p
        p.setPen(QPen(QColor("#0c0d0e"), 2))
        g = QRadialGradient(c.x() - rad * .3, c.y() - rad * .4, rad * 1.5)
        g.setColorAt(0, QColor("#6a7077"))
        g.setColorAt(1, QColor("#1b1d20"))
        p.setBrush(QBrush(g))
        p.drawEllipse(c, rad, rad)
        p.setPen(QPen(QColor("#4b5157"), 1))
        for i in range(36):
            a = math.radians(i * 10)
            p.drawLine(QPointF(c.x() + math.cos(a) * rad * .86, c.y() + math.sin(a) * rad * .86),
                       QPointF(c.x() + math.cos(a) * rad * .97, c.y() + math.sin(a) * rad * .97))
        a = math.radians(135 + 270 * min(max(frac, 0), 1))
        p.setPen(QPen(AMBER, 3))
        p.drawLine(QPointF(c.x() + math.cos(a) * rad * .45, c.y() + math.sin(a) * rad * .45),
                   QPointF(c.x() + math.cos(a) * rad * .8, c.y() + math.sin(a) * rad * .8))
        self.knobs.append((c, rad, 30, turn, press, hold))
        self.hit(QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad), None, turn)

    @staticmethod
    def slow_items(st):
        return {k: v for k, v in st.items() if k != "SM0" and not k.startswith("RM")}

    @staticmethod
    def dial_blind(st):
        """Leave out what only the dial and the screen show, so tuning does not redraw the keys."""
        return {k: v for k, v in st.items() if k not in ("FA", "FB", "IF", "OI", "RI0", "CF001", "AG0", "RG0", "SQ0")}

    def draw_side(self):
        """Keys and knobs change rarely, so redraw them only when something they show has changed."""
        s = self.geometry_map()[0] * self.devicePixelRatioF()
        key = (s, self.slow_items(self.dial_blind(self.st)), self.step_on, self.func_sel(), self.fly, self.st.get("SF1") != self.last_sf1,
               self.cat_ok, self.memory())
        x0, w, h = 804, 772, 532
        if self.side.get("key") != key:
            pm = QPixmap(max(1, math.ceil(w * s)), max(1, math.ceil(h * s)))
            pm.fill(QColor("#15171a"))
            screen, hits, knobs = self.p, self.hits, self.knobs
            self.hits, self.knobs = [], []
            self.p = QPainter(pm)
            self.p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
            self.p.scale(s, s)
            self.p.translate(-x0, 0)
            self.draw_controls()
            self.p.end()
            self.side = {"key": key, "pm": pm, "hits": self.hits, "knobs": self.knobs}
            self.p, self.hits, self.knobs = screen, hits, knobs
        pm = self.side["pm"]
        self.p.drawPixmap(QRectF(x0, 0, pm.width() / s, pm.height() / s), pm, QRectF(pm.rect()))
        self.hits += self.side["hits"]
        self.knobs += self.side["knobs"]
        self.draw_sliders()

    def draw_controls(self):
        st = self.st
        self.box(QRectF(806, 4, 258, 524))
        self.button(QRectF(816, 14, 114, 46), "MODE", cat.MODE_NAMES.get(st.get("MD0", ""), "---"), False, self.pop_mode)
        dnr = st.get("NR0") == "1"
        self.button(QRectF(940, 14, 114, 46), "DNR", (f"ON  {st.num('RL0')}" if dnr else f"OFF  {st.num('RL0')}")
                    if "NR0" in st else "--", dnr, lambda: self.send(f"NR0{1 - st.num('NR0')}"), self.dnr_level, self.pop_dnr)
        # FUNC
        f = self.func_sel()
        val, frac = self.func_value(f)
        self.text(QRectF(816, 70, 110, 18), "FUNC", GREY, 13)
        self.small_knob(QPointF(871, 136), 44, frac, self.turn_func, self.pop_func, None)
        r = QRectF(936, 96, 120, 80)
        self.p.setPen(QPen(QColor("#50565c"), 1))
        self.p.setBrush(QColor("#0c0d0e"))
        self.p.drawRoundedRect(r, 4, 4)
        self.text(QRectF(r.x(), r.y() + 10, r.width(), 24), FUNCS.get(f, "---"), AMBER, 16)
        self.text(QRectF(r.x(), r.y() + 40, r.width(), 28), val, WHITE, 21)
        self.hit(r, self.pop_func, self.turn_func)
        # DSP
        d = self.dsp_sel()
        val, frac = self.dsp_value(d)
        self.text(QRectF(816, 198, 110, 18), "STEP / DSP", GREY, 13)
        self.small_knob(QPointF(871, 264), 44, frac, self.turn_dsp, self.next_dsp, self.reset_dsp_one)
        r = QRectF(936, 224, 120, 80)
        self.p.setPen(QPen(QColor("#50565c"), 1))
        self.p.setBrush(QColor("#0c0d0e"))
        self.p.drawRoundedRect(r, 4, 4)
        self.text(QRectF(r.x(), r.y() + 10, r.width(), 24), self.dsp_name(d), AMBER, 16)
        self.text(QRectF(r.x(), r.y() + 40, r.width(), 28), val, WHITE, 21)
        self.hit(r, self.next_dsp, self.turn_dsp)
        active = {1: st.get("IS0", "0+0000")[1:] not in ("+0000", "-0000"), 3: st.get("BP00") == "001",
                  4: st.get("CO00") == "0001", 5: st.get("CO02") == "0001"}
        for i, name in enumerate(DSPS):
            b = QRectF(816 + i % 3 * 81, 322 + i // 3 * 54, 76, 48)
            self.button(b, self.dsp_name(i), "", i == d, lambda i=i: self.pick_dsp(i))
            if active.get(i):                              # small lamp: this one is in use
                self.p.setPen(Qt.PenStyle.NoPen)
                self.p.setBrush(GREEN)
                self.p.drawEllipse(QPointF(b.right() - 8, b.y() + 8), 3.5, 3.5)
        nar = st.get("NA0") == "1"
        self.button(QRectF(816, 446, 114, 66), "NAR", ("ON" if nar else "OFF") if "NA0" in st else "--", nar,
                    lambda: self.send(f"NA0{1 - st.num('NA0')}"))
        self.button(QRectF(940, 446, 114, 66), "DSP RESET", "hold", False,
                    lambda: self.say("Hold DSP RESET to reset all DSP settings"), None, self.reset_dsp)
        self.draw_dial()
        self.draw_more_keys()

    # ---- keys and sliders right of the dial --------------------------------------------
    def memory(self):
        """What the main display shows: ("0", "") for a VFO, ("1", "001") for memory channel 1, ..."""
        info = self.st.get("OI" if self.st.main_is_b else "IF", "")
        return (info[20], info[:3]) if len(info) > 20 else ("0", "")

    @staticmethod
    def channel_name(chan):
        """001 is M-01, 501 is 5-01 (5 MHz band), P1L stays as it is."""
        return "M-" + chan[1:] if chan[:1] == "0" else "5-" + chan[1:] if chan[:1] == "5" else chan

    def draw_more_keys(self):
        st = self.st
        self.box(QRectF(1370, 4, 202, 212))
        split, spot = st.get("ST") == "1", st.get("CS") == "1"
        rx, tx = (c == "1" for c in st.get("CF000", "00")[:2])
        kind, chan = self.memory()
        main, sub = ("MB", "MA") if st.main_is_b else ("MA", "MB")
        keys = (("SPLIT", ("ON" if split else "OFF") if "ST" in st else "--", split, lambda: self.send(f"ST{1 - st.num('ST')}"), None),
                ("CLAR", ("RXTX" if rx and tx else "RX" if rx else "TX" if tx else "OFF") if "CF000" in st else "--",
                 rx or tx, self.next_clar, self.clear_clar),
                ("ZIN/SPOT", "SPOT" if spot else "CW", spot, self.zero_in, self.spot_on),
                ("QMB", "RECALL" if kind == "3" else "hold: store", kind == "3", lambda: self.send("QR"), self.store_qmb),
                ("V/M", {"0": "VFO", "1": self.channel_name(chan), "2": "MT", "3": "QMB", "5": chan}.get(kind, "--"),
                 kind != "0", lambda: self.send("VM"), None),
                ("M\u25b8V", "hold: sub", False, lambda: self.copy_memory(main), lambda: self.copy_memory(sub)))
        for i, (name, value, on, fn, hold) in enumerate(keys):
            self.button(QRectF(1378 + i % 2 * 96, 14 + i // 2 * 66, 90, 58), name, value, on, fn, None, hold)

    def next_clar(self):
        """OFF > RX > TX > RXTX > OFF, as on the radio."""
        if "CF000" in self.st:
            order = ("00", "10", "01", "11")
            cur = self.st["CF000"][:2]
            self.send(f"CF000{order[(order.index(cur) + 1) % 4 if cur in order else 0]}000")

    def clear_clar(self):
        self.send("CF001+0000")
        self.say("Clarifier offset cleared")

    def is_cw(self):
        return self.st.get("MD0", "") in tuple(CW)

    def zero_in(self):
        if self.st.get("CS") == "1":
            self.send("CS0")
        elif self.is_cw():
            self.send("ZI0")
        else:
            self.say("ZIN/SPOT works in CW only")

    def spot_on(self):
        if not self.is_cw():
            return self.say("ZIN/SPOT works in CW only")
        self.send("CS1")
        self.spotting = self.cat_ok

    def spot_off(self):
        if self.spotting:
            self.spotting = False
            self.send("CS0")

    def store_qmb(self):
        self.send("QI")
        self.say("Stored in quick memory")

    def copy_memory(self, cmd):
        self.send(cmd)
        self.say(f"Memory copied to VFO-{cmd[1]}")

    def draw_sliders(self):
        """RF GAIN/SQL with AF GAIN below it. Drawn live, so they follow the hand."""
        self.box(QRectF(1370, 222, 202, 306))
        rf = self.rfsql == "RG0"
        for i, (lab, key) in enumerate((("RF GAIN", "RG0"), ("SQL", "SQ0"))):
            self.button(QRectF(1378 + i * 96, 232, 90, 30), lab, "", rf == (key == "RG0"), lambda key=key: self.pick_rfsql(key))
        self.slider(300, self.rfsql, 255 if rf else 100)
        self.text(QRectF(1370, 392, 202, 20), "AF GAIN", WHITE, 14)
        self.slider(450, "AG0", 255)

    def pick_rfsql(self, key):
        self.rfsql = key
        self.update()

    def slider(self, y, key, top):
        p, track = self.p, QRectF(1394, y + 6, 154, 8)
        live = key in self.st
        v = min(self.st.num(key), top)
        p.setPen(QPen(QColor("#50565c"), 1))
        p.setBrush(QColor("#0c0d0e"))
        p.drawRoundedRect(track, 4, 4)
        x = track.x() + v / top * track.width()
        if live:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(AMBER)
            p.drawRoundedRect(QRectF(track.x(), track.y() + 1, x - track.x(), track.height() - 2), 3, 3)
        p.setPen(QPen(QColor("#50565c"), 1))
        for i in range(11):
            tx = track.x() + i / 10 * track.width()
            p.drawLine(QPointF(tx, y + 28), QPointF(tx, y + (35 if i % 5 == 0 else 32)))
        thumb = QRectF(x - 10, y - 7, 20, 34)
        g = QLinearGradient(thumb.topLeft(), thumb.bottomLeft())
        g.setColorAt(0, QColor("#7b828a" if live else "#3a3e43"))
        g.setColorAt(1, QColor("#33373c" if live else "#24272b"))
        p.setPen(QPen(AMBER if self.slide and self.slide[0] == key else QColor("#0c0d0e"), 1.4))
        p.setBrush(QBrush(g))
        p.drawRoundedRect(thumb, 4, 4)
        p.setPen(QPen(WHITE if live else GREY, 1.6))
        p.drawLine(QPointF(x, y - 2), QPointF(x, y + 22))
        self.text(QRectF(1370, y + 40, 202, 22), f"{v * 100 // top}%" if live else "--", AMBER if live else GREY, 17)
        area = QRectF(1376, y - 14, 190, 48)
        self.sliders.append((area, track, key, top))
        self.hit(area, None, lambda n: self.gain(key, n * max(1, top // 50), top))

    def grab_slider(self, q):
        for area, track, key, top in self.sliders:
            if area.contains(q) and key in self.st:
                x = track.x() + self.st.num(key) / top * track.width()
                if abs(q.x() - x) > 14:                  # beside the thumb: one small step, never a jump in volume
                    self.gain(key, round(top * (0.05 if q.x() > x else -0.05)), top)
                    x = track.x() + self.st.num(key) / top * track.width()
                self.slide = [key, top, track, q.x() - x]
                self.update()
                return True
        return False

    def slide_to(self, x):
        key, top, track, off = self.slide
        v = max(0, min(top, round((x - off - track.x()) / track.width() * top)))
        if key in self.st and v != self.st.num(key):
            self.put(key, f"{v:03d}")

    def draw_dial(self):
        """The frame around the dial. The dial itself is the Dial widget on top."""
        st, c, rad = self.st, QPointF(1216, 262), 138
        self.box(QRectF(1070, 4, 294, 524))
        self.text(QRectF(1070, 32, 294, 18), "BUSY / TX", GREY, 13)
        self.knobs.append((c, rad, 200, self.turn_dial, None, None))
        self.hit(QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad), None, self.turn_dial)
        lock, fn = st.get("LK") == "1", st.get("FN", "")
        self.text(QRectF(1070, 402, 294, 20), "LOCKED" if lock else "MAIN DIAL", RED if lock else WHITE, 14)
        self.button(QRectF(1080, 424, 87, 44), "LOCK", ("ON" if lock else "OFF") if "LK" in st else "--", lock,
                    lambda: self.send(f"LK{1 - st.num('LK')}"))
        self.button(QRectF(1174, 424, 87, 44), "FINE/FAST", {"0": "NORMAL", "1": "FINE", "2": "FAST"}.get(fn, "--"),
                    fn in ("1", "2"), lambda: self.send(f"FN{(st.num('FN') + 1) % 3}"))
        self.button(QRectF(1267, 424, 87, 44), "FLYWHEEL", "ON" if self.fly else "OFF", self.fly, self.toggle_fly)
        step = dial_step(st.get("MD0", ""), st.get("FN", "0"))
        for i, (lab, n) in enumerate((("-10", -10), ("-1", -1), ("+1", 1), ("+10", 10))):
            self.button(QRectF(1080 + i * 69, 474, 64, 46), lab, f"{abs(n) * step} Hz", False, lambda n=n: self.turn_dial(n))

    def toggle_fly(self):
        self.fly, self.spin = not self.fly, 0.0
        self.say("Flick the dial and let go. Click anywhere to stop it." if self.fly else "Flywheel off")

    # ---- tuning dial -----------------------------------------------------------------
    def turn_dial(self, n):
        st = self.st
        if "1" in st.get("CF000", "00")[:2] and "CF001" in st:      # the clarifier takes over the dial
            if st.get("LK") == "1":
                return self.say("Dial is locked")
            v = max(-9990, min(9990, int(st["CF001"]) + n * dial_step(st.get("MD0", ""), st.get("FN", "0"))))
            self.put("CF001", f"{v:+05d}")
            if not self.dial_led():
                self.dial.glide(n * 1.8)
            return
        f = self.main_freq()
        if f:
            step = dial_step(self.st.get("MD0", ""), self.st.get("FN", "0"))
            self.tune(round(f / step) * step + n * step)
            self.follow_dial()

    def follow_dial(self):
        """Turn the drawn dial with the frequency, also when the real dial is turned."""
        f = self.main_freq()
        if f and self.dial_freq and f != self.dial_freq:
            steps = (f - self.dial_freq) / dial_step(self.st.get("MD0", ""), self.st.get("FN", "0"))
            hand = self.dial_led()
            if abs(steps) <= 200 and not hand:           # a band change should not spin it
                self.dial.glide(steps * 1.8)
        self.dial_freq = f or self.dial_freq

    # ---- DNR -------------------------------------------------------------------------
    def dnr_level(self, n):
        if "RL0" in self.st:
            v = max(1, min(15, self.st.num("RL0") + n))
            self.put("RL0", f"{v:02d}")

    def pop_dnr(self):
        cur = self.st.num("RL0")
        self.pop("DNR LEVEL", 5, [(str(i), cur == i, f"RL0{i:02d}") for i in range(1, 16)])

    # ---- FUNC knob -------------------------------------------------------------------
    def dimmer(self):
        v = self.st.get("DA", "")
        return [int(v[i:i + 2]) for i in (0, 2, 4, 6)] if len(v) == 8 and v.isdigit() else None

    def func_value(self, f):
        """(text, 0..1) for the FUNC window."""
        st, da = self.st, self.dimmer()
        if f == "1" and "SS04" in st:
            v = float(st["SS04"])
            return f"{v:+.1f} dB", (v + 30) / 60
        if f == "2" and "SS01" in st:
            return f"LV{st.num('SS01') // 10000 + 1}", st.num("SS01") / 40000
        if f == "3" and "SS03" in st:
            v = int(st["SS03"][:1] or "0", 16)
            return f"COLOR-{v + 1}", v / 10
        if f in ("4", "5") and da:
            v = da[1 if f == "4" else 2]
            return str(v), v / 20
        if f == "6":
            chan = self.memory()[1] if self.memory()[0] in ("1", "2", "5") else ""
            return (f"GROUP {self.group_of(chan) + 1}" if chan else "V/M first"), self.group_of(chan) / 6
        if f == "c" and "AS2" in st:
            return ("1000 Hz", 1) if st["AS2"] == "002" else ("700 Hz", 0)
        if f == "8" and "PL" in st and "PR0" in st:
            v = st.num("PL") if st["PR0"] == "1" else 0
            return str(v) if v else "OFF", v / 100
        if f in SWITCHED:
            key, _, sw, off, _ = SWITCHED[f]
            if key in st and sw in st:
                return ("OFF", 0) if st[sw] == off else (str(st.num(key)), st.num(key) / 100)
        if f in LEVELS and LEVELS[f][0] in st:
            key, _, lo, hi, fmt = LEVELS[f]
            v = min(max(st.num(key), 0), hi)
            return fmt(v), (v - lo) / (hi - lo)
        return "--", 0

    @staticmethod
    def group_of(chan):
        if chan[:1] == "P":
            return 5
        if chan[:1] == "5":
            return 6
        return min(int(chan) // 20, 4) if chan.isdigit() else 0

    def func_sel(self):
        """The function on the FUNC knob, as a key of FUNCS."""
        cur = self.st.get("SF0", "0")
        if cur != self.last_sf0:                        # picked on the radio itself
            if self.last_sf0 is not None:
                self.func_local = None
            self.last_sf0 = cur
        return self.func_local or cur

    def turn_func(self, n):
        st, f, da = self.st, self.func_sel(), self.dimmer()
        put = self.put
        if f == "1":
            self.level(n * 0.5)
        elif f == "2" and "SS01" in st:
            put("SS01", f"{max(0, min(4, st.num('SS01') // 10000 + n))}0000")
        elif f == "3" and "SS03" in st:
            put("SS03", f"{max(0, min(10, int(st['SS03'][:1] or '0', 16) + n)):X}0000")
        elif f in ("4", "5") and da:
            i = 1 if f == "4" else 2
            da[i] = max(0, min(20, da[i] + n))
            put("DA", "".join(f"{v:02d}" for v in da))
        elif f == "6":
            self.next_group(n)
        elif f == "c" and "AS2" in st:
            put("AS2", "002" if n > 0 else "001")
        elif f == "8" and "PL" in st and "PR0" in st:
            # Measured: PR00 is off, and setting any level turns the processor on. (Yaesu's manual lists
            # 1 as off and 2 as on. On the radio 1 is on, and sending it resets the level to 50.)
            v = min(100, (st.num("PL") if st["PR0"] == "1" else 0) + n)
            if v > 0:
                put("PL", f"{v:03d}")
                other = ("PR0", "1")
            else:
                put("PR0", "0")
                other = ("PL", "000")
            self.st[other[0]], self.lead[other[0]] = other[1], (other[1], time.time() + 1)
        elif f == "a" and "AS1" in st:                   # the radio only takes steps of 5 %
            put("AS1", f"{max(0, min(100, (st.num('AS1') // 5 + n) * 5)):03d}")
        elif f in SWITCHED and SWITCHED[f][0] in st and SWITCHED[f][2] in st:
            key, lo, sw, off, on = SWITCHED[f]
            if st[sw] == off:
                if n > 0:                               # comes back at the level it had
                    put(sw, on)
            elif st.num(key) + n < lo:
                put(sw, off)
            else:
                put(key, f"{min(100, st.num(key) + n):03d}")
        elif f in LEVELS and LEVELS[f][0] in st:
            key, digits, lo, hi, _ = LEVELS[f]
            put(key, f"{max(lo, min(hi, st.num(key) + n)):0{digits}d}")
        elif f == "0":
            self.say("Press FUNC and pick a function first")
        else:
            self.say(f"{FUNCS.get(f, 'This')} is not available in this mode")
        self.update()

    def next_group(self, n):
        kind, chan = self.memory()
        if kind not in ("1", "2", "5"):
            return self.say("Press V/M first: groups are for memory channels")
        g, until = self.group_try                        # skip past groups that hold no channels
        g = (g if time.monotonic() < until else self.group_of(chan)) + (1 if n > 0 else -1)
        g %= len(GROUPS)
        self.group_try = (g, time.monotonic() + 2)
        self.send("MC" + GROUPS[g])

    def pop_func(self):
        self.popup = ("FUNCTION", 7, self.func_items())
        self.update()

    def func_items(self):
        """The radio's function screen, row by row: (label, selected, action, value, available)."""
        st, cur = self.st, self.func_sel()

        def knob(f):
            def go():
                self.popup = None
                self.func_local = f if f in "ac" else None
                if f not in "ac" and st.get("SF0") != f:
                    self.put("SF0", f)                  # at once: the next turn must not hit the old function
                self.update()
            val = self.func_value(f)[0]
            return FUNCS[f], cur == f, go, val if f != "6" or val != "V/M first" else "", val != "--"

        def switch(name, key, off, on):
            def go():
                self.put(key, off if self.st[key] == on else on) if key in self.st else \
                    self.say(f"{name} is not available in this mode")
            return name, False, go, "--" if key not in st else "ON" if st[key] == on else "OFF", key in st
        rec = st.get("LM1") == "1"
        txw = switch("TXW", "TS", "0", "1")
        if st.get("ST") != "1" and st.get("TS") != "1":
            txw = ("TXW", False, lambda: self.say("TXW listens on the transmit frequency: turn SPLIT on first"), "OFF", False)
        return [knob("1"), knob("2"), switch("MARKER", "SS02", "00000", "10000"), knob("4"), knob("5"), knob("6"), None,
                knob("7"), switch("MIC EQ", "PR1", "0", "1"), knob("8"), knob("9"), knob("A"), knob("B"), knob("C"),
                knob("D"), knob("E"), switch("KEYER", "KR", "0", "1"), switch("BK-IN", "BI", "0", "1"), knob("F"), knob("G"),
                knob("H"),
                ("MESSAGE", False, self.pop_message, "", True), ("RECORD", rec, self.record, "STOP" if rec else "", True),
                ("PLAY", False, lambda: self.say("Yaesu has no command for PLAY: use the radio's screen"), "", False),
                txw, None, knob("a"), knob("c")]

    def record(self):
        """Received audio to the SD card in the radio."""
        on = self.st.get("LM1") == "1"
        self.send(f"LM1{0 if on else 1}")
        self.say("Recording stopped" if on else "Recording needs an SD card in the radio")

    def func_key(self, r, label, value, sel, live, fn, fg=WHITE):
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#474d53"))
        g.setColorAt(1, QColor("#24282c"))
        self.p.setPen(QPen(AMBER if sel else QColor("#5a6067"), 2 if sel else 1))
        self.p.setBrush(QBrush(g))
        self.p.drawRoundedRect(r, 3, 3)
        dim = QColor("#6d7378")
        if value:
            self.text(QRectF(r.x(), r.y() + 5, r.width(), r.height() / 2 - 3), label, fg if live else dim, 15)
            self.text(QRectF(r.x(), r.center().y() - 1, r.width(), r.height() / 2 - 3), value, AMBER if live else dim, 16)
        else:
            self.text(r, label, fg if live else dim, 15)
        self.hit(r, fn)

    def func_page(self):
        r = QRectF(0, 112, 800, 368)
        self.p.fillRect(r, Qt.GlobalColor.black)
        self.hit(r, lambda: None)

    def draw_func(self):
        """Laid out like the radio's own function screen."""
        items = self.func_items()
        self.popup = ("FUNCTION", 7, items)
        self.func_page()
        tops = (118, 196, 264, 342)
        self.p.setPen(QPen(QColor("#6a7076"), 1))
        for y in (187, 333, 411):
            self.p.drawLine(QPointF(4, y), QPointF(796, y))
        for i, it in enumerate(items):
            if it:
                lab, sel, fn, val, live = it
                self.func_key(QRectF(4 + i % 7 * 113.5, tops[i // 7], 109, 60), lab, val, sel, live, fn)
        self.func_key(QRectF(571.5, 420, 222.5, 52), "BACK", "", True, True, self.close_popup, AMBER)

    # ---- messages ----------------------------------------------------------------------
    def pop_message(self):
        self.popup = ("MESSAGE", 1, self.message_items())
        self.update()

    def message_items(self):
        """The five memories: (label, selected, action, text, available)."""
        st, mode, out = self.st, self.st.get("MD0", ""), []
        for i in range(1, 6):
            if self.is_cw():
                kind = st.get(f"EX0202{5 + i:02d}", "0")[:1]       # 0 TEXT memory, 1 MESSAGE (paddle) memory
                text = st.get(f"KM{i}", "").rstrip("}").strip() if kind == "0" else "recorded with the paddle"
                cmd, ok = f"KY{kind}{i}", bool(text)
            else:
                text, cmd, ok = "voice message", f"PB0{i}", bool(mode) and mode in VOICE
            out.append((str(i), False, lambda cmd=cmd, ok=ok, text=text: self.play_message(cmd, ok, text), text or "(empty)", ok))
        return out

    def play_message(self, cmd, ok, text=""):
        if not ok:
            return self.say("Nothing to play here")
        if self.st.get("BI") not in ("0", "1"):
            return self.say("BK-IN state unknown, not sending")
        self.msg_stop = ("KY00", "KY10") if cmd[:2] == "KY" else ("PB00",)
        self.send(cmd)
        if cmd[:3] == "KY0" and self.cat_ok:                 # a text memory: we know what is sent
            self.type_message(text)

    def stop_message(self):
        self.stop_typing()
        for c in self.msg_stop:
            self.send(c)
        self.msg_stop = ()

    def draw_message(self):
        items = self.message_items()
        self.popup = ("MESSAGE", 1, items)
        self.func_page()
        air = self.st.get("BI") == "1"
        self.p.fillRect(QRectF(4, 116, 792, 30), QColor("#a01414") if air else QColor("#2f5d2f"))
        self.text(QRectF(4, 116, 792, 30), "BK-IN is ON: a message key TRANSMITS" if air
                  else "BK-IN is OFF: you hear the message, nothing is transmitted", WHITE, 16)
        for i, (lab, _, fn, text, live) in enumerate(items):
            y = 154 + i * 51
            self.func_key(QRectF(4, y, 80, 46), lab, "", False, live, fn, QColor("#ff6a6a") if air else WHITE)
            self.text(QRectF(98, y, 694, 46), text, WHITE if live else GREY, 17,
                      Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.func_key(QRectF(4, 420, 222, 52), "STOP", "", False, True, self.stop_any_message, RED)
        self.func_key(QRectF(288, 420, 222, 52), "BK-IN", "ON" if air else "OFF", False, "BI" in self.st,
                      lambda: self.send(f"BI{1 - self.st.num('BI')}"))
        self.func_key(QRectF(571.5, 420, 222.5, 52), "BACK", "", True, True, self.pop_func, AMBER)

    def stop_any_message(self):
        self.msg_stop = ("KY00", "KY10") if self.is_cw() else ("PB00",)
        self.stop_message()

    # ---- STEP / DSP knob ---------------------------------------------------------------
    def dsp_name(self, i):
        return "MCH" if i == 0 and self.memory()[0] in ("1", "2", "5") else DSPS[i]

    def dsp_sel(self):
        """0 = STEP, 1-5 = the DSP function selected on the radio."""
        cur = self.st.get("SF1")
        if cur != self.last_sf1:                        # picked on the radio itself
            if self.last_sf1 is not None:
                self.step_on = False
            self.last_sf1 = cur
        return 0 if self.step_on else min(self.st.num("SF1"), 5)

    def dsp_value(self, d):
        st = self.st
        if d == 0:
            kind, chan = self.memory()
            return ("5 kHz" if kind == "0" else "QMB" if kind == "3" else self.channel_name(chan)), 0.5
        if d == 1 and len(st.get("IS0", "")) == 6:
            v = int(st["IS0"][1:])
            return f"{v:+d} Hz", (v + 1200) / 2400
        if d == 2 and "SH0" in st:
            bw = cat.bandwidth(st.get("MD0", ""), st.num("SH0"))
            return f"{bw} Hz" if bw else "DEFAULT", st.num("SH0") / 23
        if d == 3 and "BP00" in st:
            v = st.num("BP01")
            return f"{v * 10} Hz" if st["BP00"] == "001" else "OFF", v / 320
        if d == 4 and "CO00" in st:
            v = st.num("CO01")
            return f"{v} Hz" if st["CO00"] == "0001" else "OFF", v / 3200
        if d == 5 and "CO02" in st:
            v = st.num("CO03")
            return f"{(v - 25) * 10:+d} Hz" if st["CO02"] == "0001" else "OFF", v / 50
        return "--", 0

    def pick_dsp(self, i):
        """First touch selects; touching NOTCH, CONTOUR or APF again switches it on or off."""
        if i == 0:
            self.step_on = True
            return self.update()
        if self.dsp_sel() != i:
            if i == 5 and self.st.get("MD0", "") not in tuple(CW):
                return self.say("APF works in CW only")
            self.step_on = False
            self.update()
            return self.put("SF1", str(i)) if self.st.num("SF1") != i else None
        key = {3: ("BP00", "001", "000"), 4: ("CO00", "0001", "0000"), 5: ("CO02", "0001", "0000")}.get(i)
        if key:
            self.send(key[0] + (key[2] if self.st.get(key[0]) == key[1] else key[1]))

    def next_dsp(self):
        self.pick_dsp((self.dsp_sel() + 1) % (6 if self.st.get("MD0", "") in tuple(CW) else 5))

    def turn_dsp(self, n):
        st, d = self.st, self.dsp_sel()

        def put(key, val, enable=None):
            if key not in st:
                return
            if enable and st.get(enable[0]) != enable[1]:
                self.put(*enable)
            self.put(key, val)
        if d == 0 and self.memory()[0] in ("1", "2", "5"):
            for _ in range(min(abs(n), 5)):
                self.send("CH0" if n > 0 else "CH1")
        elif d == 0:
            f = self.main_freq()
            if f:                                       # land on 5 kHz channels
                self.tune(((f // 5000) + n) * 5000 if n > 0 else (-(-f // 5000) + n) * 5000)
                self.follow_dial()
        elif d == 1 and len(st.get("IS0", "")) == 6:
            v = max(-1200, min(1200, int(st["IS0"][1:]) + 20 * n))
            put("IS0", f"0{v:+05d}")
        elif d == 2:
            if st.get("MD0", "") in tuple("54ADBF"):
                self.say("Filter width is fixed in this mode")
            elif "SH0" in st:
                self.step_width(n)
        elif d == 3:
            put("BP01", f"{max(1, min(320, st.num('BP01') + n)):03d}", ("BP00", "001"))
        elif d == 4:
            put("CO01", f"{max(10, min(3200, (st.num('CO01') // 10 + n * 2) * 10)):04d}", ("CO00", "0001"))
        elif d == 5:
            put("CO03", f"{max(0, min(50, st.num('CO03') + n)):04d}", ("CO02", "0001"))
        self.update()

    def reset_dsp_one(self):
        cmd = {1: "IS00+0000", 2: "SH0000", 3: "BP00000", 4: "CO000000", 5: "CO020000"}.get(self.dsp_sel())
        if cmd:
            self.send(cmd)
            self.say(DSPS[self.dsp_sel()] + " reset")

    def reset_dsp(self):
        for c in ("IS00+0000", "SH0000", "BP00000", "CO000000", "CO020000"):
            self.send(c)
        self.say("DSP settings reset")


class Dial(QWidget):
    """The main dial, as its own small widget so it can move at full frame rate.

    Under the hand it follows the pointer exactly. Scrolling, the +/- keys and the
    radio's own dial make it glide to the new position.
    """
    CX, CY, R = 1216, 262, 142

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.angle = self.goal = 0.0
        self.pm = {}
        self.look = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)   # Panel handles the mouse
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)            # moving it repaints only it
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.tick)

    def place(self):
        s, ox, oy = self.panel.geometry_map()
        self.setGeometry(round(ox + (self.CX - self.R) * s), round(oy + (self.CY - 212) * s),
                         round(2 * self.R * s), round((212 + self.R) * s))

    def follow_hand(self, deg):
        self.angle += deg
        self.goal = self.angle
        self.timer.stop()
        self.update()

    def glide(self, deg):
        self.goal += deg
        if not self.timer.isActive():
            self.timer.start()

    def tick(self):
        d = self.goal - self.angle
        if abs(d) < 0.05:
            self.angle = self.goal = self.goal % 360
            self.timer.stop()
        else:
            self.angle += d * 0.3
        self.update()

    def ring(self):
        """Indicator colour, as the radio's factory setting."""
        w, st = self.panel, self.panel.st
        if not w.cat_ok:
            return "#303438"
        info = st.get("OI" if st.main_is_b else "IF", "")
        if st.get("CF000", "00")[:2] != "00" or st.get("ST") == "1":
            return "#ff3030"
        return "#ffffff" if info[20:21] in ("1", "2", "3", "5") else "#35d435" if st.main_is_b else "#3a6cff"

    def lamp(self):
        st = self.panel.st
        return "#ff3030" if st.get("TX", "0") != "0" else "#35d435" if st.get("RI0", "")[6:7] == "1" else "#303438"

    def sync(self):
        """Repaint if anything but the angle changed."""
        look = (self.ring(), self.lamp(), bool(self.panel.popup or self.panel.entry is not None))
        if look != self.look:
            self.look = look
            self.update()

    def render(self, s):
        """Pictures of the still parts and of the turning part."""
        size = math.ceil(2 * self.R * s)
        out = []
        for turning in (False, True):
            pm = QPixmap(size, size)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(s, s)
            c, rad = QPointF(self.R, self.R), 138
            if not turning:
                g = QConicalGradient(c, 60)
                for i in range(9):
                    g.setColorAt(i / 8, QColor("#5a6066" if i % 2 else "#22252a"))
                p.setPen(QPen(QColor("#08090a"), 2))
                p.setBrush(QBrush(g))
                p.drawEllipse(c, rad - 8, rad - 8)
                g = QRadialGradient(c.x() - 30, c.y() - 40, rad)
                g.setColorAt(0, QColor("#4a4f55"))
                g.setColorAt(1, QColor("#1e2124"))
                p.setBrush(QBrush(g))
                p.setPen(QPen(QColor("#0c0d0e"), 1))
                p.drawEllipse(c, rad - 24, rad - 24)
            else:
                p.setPen(QPen(QColor("#101214"), 2))
                for i in range(60):                      # knurled rim
                    a = math.radians(i * 6)
                    p.drawLine(QPointF(c.x() + math.cos(a) * (rad - 20), c.y() + math.sin(a) * (rad - 20)),
                               QPointF(c.x() + math.cos(a) * (rad - 9), c.y() + math.sin(a) * (rad - 9)))
                q = QPointF(c.x(), c.y() + 74)           # finger dimple
                g = QRadialGradient(q, 28)
                g.setColorAt(0, QColor("#15171a"))
                g.setColorAt(1, QColor("#3c4147"))
                p.setBrush(QBrush(g))
                p.setPen(QPen(QColor("#0c0d0e"), 1))
                p.drawEllipse(q, 27, 27)
            p.end()
            out.append(pm)
        return out

    def paintEvent(self, _):
        s = self.panel.geometry_map()[0]
        ps = s * self.devicePixelRatioF()
        if self.pm.get("s") != ps:
            self.pm = {"s": ps, "pair": self.render(ps)}
        still, turning = self.pm["pair"]
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor("#1d2023"))
        p.scale(s, s)
        p.setPen(QPen(QColor("#0c0d0e"), 1))
        p.setBrush(QColor(self.lamp()))
        p.drawRoundedRect(QRectF(self.R - 30, 4, 60, 9), 4, 4)
        c = QPointF(self.R, 212)
        p.setPen(QPen(QColor(self.ring()), 5))
        p.setBrush(QColor("#0c0d0e"))
        p.drawEllipse(c, 138, 138)
        box = QRectF(-self.R, -self.R, 2 * self.R, 2 * self.R)
        p.translate(c)
        p.drawPixmap(box, still, QRectF(still.rect()))
        p.rotate(self.angle)
        p.drawPixmap(box, turning, QRectF(turning.rect()))
        if self.panel.popup or self.panel.entry is not None:
            p.resetTransform()
            p.fillRect(self.rect(), QColor(0, 0, 0, 130))
        p.end()

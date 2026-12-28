"""The decoder part of the screen: audio spectrum, mode keys and the text.

SPDX-License-Identifier: GPL-3.0-or-later
"""
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainterPath, QPen

from .signals import cw_time

RX, SENT, BLUE, GREY = QColor("#e4ece4"), QColor("#f0b428"), QColor("#8f8fff"), QColor("#9a9a9a")
BY_MODE = {"3": "CW", "7": "CW", "6": "RTTY", "9": "RTTY", "E": "PSK31"}
LINES, TOP_HZ = 4, 3000


def wrap(log, width):
    """[(char, sent)] -> lines of the same, broken at spaces."""
    lines, line = [], []
    for c in log:
        if c[0] == "\n":
            lines.append(line)
            line = []
            continue
        line.append(c)
        if len(line) > width:
            cut = next((i for i in range(len(line) - 1, 0, -1) if line[i][0] == " "), None)
            if cut is None:
                cut = width - 1
            lines.append(line[:cut + 1])
            line = line[cut + 1:]
    return lines + [line]


class DecodePane:
    """Mixed into Panel."""

    def init_decode(self):
        self.decoder = None                      # audio.Decoder, set by the program
        self.dec_kind, self.dec_tone, self.dec_rev = "CW", None, False
        self.dec_info, self.dec_msg = None, ""
        self.log, self.log_scroll = [], 0
        self.tx_until, self.was_tx = 0.0, False
        self.typing = ""                         # rest of a message this program is sending
        self.type_timer = QTimer(self, singleShot=True)
        self.type_timer.timeout.connect(self.type_next)

    # ---- settings ----------------------------------------------------------------
    def next_multi(self):
        """OFF > the radio's own MULTI > the decoder."""
        self.multi = (int(self.multi) + 1) % 3
        self.tune_decoder()
        self.update()

    def auto_tone(self):
        """Where the radio puts the signal in this mode."""
        if self.dec_kind == "CW":
            return 300.0 + 10 * self.st.num("KP", 30)
        if self.dec_kind == "RTTY":
            return (1275 if self.st.get("EX010515") == "0" else 2125) + 85.0
        return {"0": 1000.0, "2": 2000.0}.get(self.st.get("EX010419"), 1500.0)

    def mark_high(self):
        """On the air mark is the higher frequency; lower sideband turns that around."""
        return (self.st.get("MD0", "") not in ("1", "6", "8")) != self.dec_rev

    def tune_decoder(self):
        if self.decoder:
            tone = self.dec_tone if self.dec_tone is not None else self.auto_tone()
            self.decoder.tune(self.dec_kind, float(tone), self.dec_kind == "RTTY" and self.mark_high())
            if self.multi == 2:
                self.decoder.active.set()
            else:
                self.decoder.active.clear()

    def pick_decoder(self, kind):
        if kind != self.dec_kind:
            self.dec_kind, self.dec_tone, self.dec_rev = kind, None, False
        self.tune_decoder()
        self.update()

    def pick_tone(self, hz):
        self.dec_tone = float(max(200, min(TOP_HZ - 100, round(hz))))
        self.tune_decoder()
        self.update()

    def decode_state(self, old, st):
        """New radio state: follow the mode, and notice transmitting."""
        mode = st.get("MD0")
        if mode and mode != old.get("MD0"):
            self.dec_tone, self.dec_rev = None, False
            self.dec_kind = BY_MODE.get(mode, self.dec_kind)
        tx = st.get("TX", "0") != "0"
        if tx:
            self.tx_until = time.time() + 0.8    # decoding lags a little
        if tx != self.was_tx:
            self.was_tx = tx
            if self.decoder:
                self.decoder.restart()           # other levels, other speed
        self.tune_decoder()

    # ---- text ----------------------------------------------------------------------
    def set_text(self, s):
        """Text from the decoder."""
        if not self.typing:                      # our own message is shown from its text instead
            self.add_text(s, time.time() < self.tx_until)

    def add_text(self, s, sent):
        for ch in s.replace("\r", "\n"):
            if self.log and self.log[-1][1] != sent and self.log[-1][0] != "\n":
                self.log.append(("\n", sent))
            if ch in "\n " and (not self.log or self.log[-1][0] == ch or self.log[-1][0] == "\n"):
                continue
            if ch == "\n" or ch.isprintable():
                self.log.append((ch, sent))
        del self.log[:-6000]
        if self.multi == 2:
            self.update()

    def type_message(self, text):
        """Show a CW message in step with the radio sending it."""
        self.typing = text.strip() + " "
        self.type_next()

    def type_next(self):
        if self.typing:
            ch, self.typing = self.typing[0], self.typing[1:]
            self.add_text(ch, True)
            self.type_timer.start(int(1000 * cw_time(ch, max(4, self.st.num("KS", 20)))))

    def stop_typing(self):
        self.typing = ""
        self.type_timer.stop()

    def clear_text(self):
        self.log.clear()
        self.log_scroll = 0
        self.update()

    def set_audio(self, info):
        self.dec_info = info
        if self.multi == 2 and not self.fr:      # otherwise the scope's sweeps repaint
            self.update()

    def set_audio_status(self, ok, msg):
        self.dec_msg = msg
        if not ok:
            self.dec_info = None
        self.update()

    # ---- drawing ---------------------------------------------------------------------
    def draw_decode(self, r):
        self.draw_audio(QRectF(r.x(), r.y(), 246, r.height()))
        x = r.x() + 254
        keys = [("CW", 58), ("RTTY", 62), ("PSK31", 66)]
        for name, w in keys:
            self.small_key(QRectF(x, r.y(), w, 22), name, name == self.dec_kind, lambda n=name: self.pick_decoder(n))
            x += w + 4
        if self.dec_kind == "RTTY":
            self.small_key(QRectF(x, r.y(), 50, 22), "REV", self.dec_rev, self.flip_rtty)
        self.small_key(QRectF(r.right() - 62, r.y(), 62, 22), "CLEAR", False, self.clear_text)
        label = self.dec_info[2] if self.dec_info else ""
        self.text(QRectF(r.right() - 230, r.y(), 160, 22), label, BLUE, 14, align=Qt.AlignmentFlag.AlignCenter)
        box = QRectF(r.x() + 254, r.y() + 26, r.width() - 254, r.height() - 26)
        p = self.p
        p.setPen(QPen(QColor("#2c2c2c"), 1))
        p.setBrush(QColor("#080a08"))
        p.drawRect(box)
        f = QFont("DejaVu Sans Mono")
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setPixelSize(15)
        p.setFont(f)
        cw = p.fontMetrics().horizontalAdvance("M")
        lines = wrap(self.log, int((box.width() - 12) / cw))
        self.log_scroll = max(0, min(self.log_scroll, len(lines) - LINES))
        end = len(lines) - self.log_scroll
        for i, line in enumerate(lines[max(0, end - LINES):end]):
            y, i0 = box.y() + 2 + i * 19, 0
            while i0 < len(line):                # runs of one colour
                i1 = i0
                while i1 < len(line) and line[i1][1] == line[i0][1]:
                    i1 += 1
                p.setPen(SENT if line[i0][1] else RX)
                p.drawText(QRectF(box.x() + 6 + i0 * cw, y, box.width(), 19), Qt.AlignmentFlag.AlignVCenter,
                           "".join(c for c, _ in line[i0:i1]))
                i0 = i1
        if self.dec_msg:
            self.text(box, "SOUND: " + self.dec_msg, GREY, 14)
        elif not self.log:
            self.text(box, "Click a signal in the audio spectrum to decode it", GREY, 14, bold=False)
        self.hit(box, None, self.scroll_text)

    def scroll_text(self, n):
        self.log_scroll = max(0, self.log_scroll + n)
        self.update()

    def flip_rtty(self):
        self.dec_rev = not self.dec_rev
        self.tune_decoder()
        self.update()

    def small_key(self, r, label, on, fn):
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#474d53"))
        g.setColorAt(1, QColor("#24282c"))
        self.p.setPen(QPen(SENT if on else QColor("#5a6067"), 1.4))
        self.p.setBrush(QBrush(g))
        self.p.drawRoundedRect(r, 3, 3)
        self.text(r, label, SENT if on else RX, 13)
        self.hit(r, fn)

    def draw_audio(self, r):
        p = self.p
        self.text(QRectF(r.x() + 4, r.y(), 160, 16), "DECODE  " + self.dec_kind, BLUE, 13,
                  align=Qt.AlignmentFlag.AlignLeft)
        tone = self.dec_info[1] if self.dec_info else self.dec_tone or self.auto_tone()
        self.text(QRectF(r.right() - 84, r.y(), 80, 16), f"{tone:.0f} Hz", BLUE, 13, align=Qt.AlignmentFlag.AlignRight)
        g = r.adjusted(1, 18, -1, -14)
        self.grid(g, 6, 4)

        def x(hz):
            return g.x() + hz / TOP_HZ * g.width()
        if self.dec_info:
            db = self.dec_info[0]
            lo = float(np.percentile(db, 40))
            v = np.clip((db - lo + 4) / 50, 0, 1)
            path = QPainterPath(QPointF(g.x(), g.bottom()))
            for i in range(0, len(v) - 2, 3):
                path.lineTo(g.x() + i / (len(v) - 1) * g.width(), g.bottom() - float(v[i:i + 3].max()) * g.height())
            path.lineTo(g.right(), g.bottom())
            p.fillPath(path, QBrush(BLUE))
        p.setPen(QPen(QColor("#ff3030"), 1.4))
        for off in {"CW": (0,), "RTTY": (-85, 85), "PSK31": (-16, 16)}[self.dec_kind]:
            p.drawLine(QPointF(x(tone + off), g.y()), QPointF(x(tone + off), g.bottom()))
        for k in range(4):
            lx = min(max(x(k * 1000), g.x() + 6), g.right() - 10)
            self.text(QRectF(lx - 20, g.bottom(), 40, 13), f"{k}k" if k else "0", GREY, 10, bold=False)
        self.audio_rect = g
        self.hit(r, self.click_audio, lambda n: self.pick_tone(tone + 5 * n))

    def click_audio(self):
        g = self.audio_rect
        self.pick_tone((self.press_at.x() - g.x()) / g.width() * TOP_HZ)

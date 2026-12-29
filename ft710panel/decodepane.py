"""The decoder part of the screen: audio spectrum, mode keys and the text.

SPDX-License-Identifier: GPL-3.0-or-later
"""
import math
import time
from collections import deque

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QLinearGradient, QPainterPath, QPen

from .render import EDGE, WF_LUT
from .signals import cw_time

RX, SENT, BLUE, GREY = QColor("#e4ece4"), QColor("#f0b428"), QColor("#8f8fff"), QColor("#9a9a9a")
BY_MODE = {"3": "CW", "7": "CW", "6": "RTTY", "9": "RTTY", "E": "PSK31"}
LINES, TOP_HZ, BIN = 4, 3000, 8000 / 2048
WIDTH = {"CW": 700, "RTTY": 1000, "PSK31": 2400}        # Hz shown, around the radio's own tone
SLACK = 0.35                                 # s, uncertainty of the radio's transmit state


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
        self.tx_from = self.tx_until = 0.0       # when the radio last transmitted
        self.own = deque(maxlen=60)              # own sending, not yet known to be on the air
        self.rows = deque(maxlen=60)             # audio spectra, newest first
        self.seek_at = 0.0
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
            self.decoder.tune(self.dec_kind, float(tone), self.dec_kind == "RTTY" and self.mark_high(),
                              self.dec_tone is not None)
            wpm = self.st.num("KS")              # only the radio's keyer runs at that speed, a straight key does not
            self.decoder.keyer = (300.0 + 10 * self.st.num("KP", 30), wpm if self.st.get("KR") == "1" else 0)
            if self.multi == 2:
                self.decoder.active.set()
            else:
                self.decoder.active.clear()

    def pick_decoder(self, kind):
        if kind != self.dec_kind:
            self.dec_kind, self.dec_tone, self.dec_rev = kind, None, False
        self.tune_decoder()
        self.rows.clear()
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
        now = time.time()
        if st.get("TX", "0") != "0":
            if now > self.tx_until:
                self.tx_from = now - SLACK
            self.tx_until = math.inf             # until the radio reports receiving
        elif self.tx_until == math.inf:
            self.tx_until = now + SLACK
        self.show_own()
        if self.decoder:
            # with break-in the radio returns to receive between words: that is still one transmission
            self.decoder.tx_until = self.tx_until + 0.4
        self.tune_decoder()

    def on_air(self):
        return time.time() < self.tx_until + 0.4

    # ---- text ----------------------------------------------------------------------
    def set_text(self, s):
        """Text from the receive decoder."""
        if self.dec_kind != "CW":
            self.add_text(s, time.time() < self.tx_until + 0.5)
        elif not self.on_air() and not self.typing:
            self.add_text(s, False)

    def set_sent(self, s, began):
        """Text from the decoder for one's own sending. It counts only if the radio transmitted then."""
        self.own.append((s, began))
        self.show_own()

    def show_own(self):
        while self.own:
            s, began = self.own[0]
            if self.tx_from <= began <= self.tx_until:
                if not self.typing:              # a message of this program is shown from its text instead
                    self.add_text(s, True)
            elif time.time() - began < 1.5:
                return                           # the radio's state may still arrive
            self.own.popleft()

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
        self.own.clear()
        self.log_scroll = 0
        self.update()

    def set_audio(self, info):
        self.dec_info = info
        self.rows.appendleft(info[0])
        if self.seek_at and time.time() > self.seek_at:
            self.seek_at = 0.0
            hz = self.strongest(self.auto_tone(), 250)
            if hz and self.dec_kind == "CW" and self.dec_tone is None:
                self.pick_tone(hz)
        if self.multi == 2 and not self.fr:      # otherwise the scope's sweeps repaint
            self.update()

    def strongest(self, hz, reach, need=8):
        """The signal nearest in strength and place: its tone in Hz, or None if there is only noise."""
        if not self.rows:
            return None
        db = np.array(self.rows)                 # keyed signals come and go: mostly the loud moments count
        a = (np.percentile(db, 85, axis=0) + db.mean(0)) / 2
        if self.dec_kind == "RTTY":              # two tones, one shift apart
            k = round(85 / BIN)
            two = np.full_like(a, a.min())
            two[k:-k] = np.minimum(a[2 * k:], a[:-2 * k])
            a = two
        elif self.dec_kind == "PSK31":           # as wide as its two tones
            a = np.convolve(a, np.ones(9) / 9, "same")
        f = np.arange(len(a)) * BIN
        m = np.abs(f - hz) <= reach
        if not m.any() or a[m].max() < np.median(a[np.abs(f - hz) <= max(reach, 300)]) + need:
            return None
        i = int(np.argmax(np.where(m, a, -999)))
        return float(f[i])

    def scope_clicked(self, hz):
        """The nearest signal on the scope, for the narrow modes; then find its exact tone in the audio."""
        if self.st.get("MD0") not in ("3", "7") or not self.img.rows:
            return hz
        a = np.max(list(self.img.rows)[:12], axis=0)
        i = round(self.fr.index_of(hz)) - EDGE
        lo, hi = max(i - 6, 0), min(i + 7, len(a))
        if lo >= hi:
            return hz
        j = lo + int(np.argmax(a[lo:hi]))
        if a[j] < np.median(a) + 0.08:
            return hz
        self.dec_tone, self.seek_at = None, time.time() + 1.5
        self.rows.clear()
        self.tune_decoder()
        return self.fr.freq_at(j + EDGE)

    def set_audio_status(self, ok, msg):
        self.dec_msg = msg
        if not ok:
            self.dec_info = None
        self.update()

    # ---- drawing ---------------------------------------------------------------------
    def draw_decode(self, r):
        self.draw_audio(QRectF(r.x(), r.y(), 384, r.height()))
        x = r.x() + 392
        keys = [("CW", 42), ("RTTY", 48), ("PSK31", 54)]
        for name, w in keys:
            self.small_key(QRectF(x, r.y(), w, 22), name, name == self.dec_kind, lambda n=name: self.pick_decoder(n))
            x += w + 4
        if self.dec_kind == "RTTY":
            self.small_key(QRectF(x, r.y(), 40, 22), "REV", self.dec_rev, self.flip_rtty)
        self.small_key(QRectF(r.right() - 54, r.y(), 54, 22), "CLEAR", False, self.clear_text)
        label = self.dec_info[2] if self.dec_info else ""
        if self.dec_kind == "CW" and self.on_air():
            label = f"SENDING {self.st.num('KS')}"
        self.text(QRectF(r.right() - 146, r.y(), 88, 22), label, BLUE, 14, align=Qt.AlignmentFlag.AlignCenter)
        box = QRectF(r.x() + 392, r.y() + 26, r.width() - 392, r.height() - 26)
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
            self.text(box, "Click a signal on the left to decode it", GREY, 14, bold=False)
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

    def view(self):
        """Lowest and highest tone shown."""
        mid = self.auto_tone()
        w = WIDTH[self.dec_kind]
        lo = min(max(0.0, mid - w / 2), TOP_HZ - w)
        return lo, lo + w

    def draw_audio(self, r):
        p = self.p
        tone = self.dec_tone if self.dec_tone is not None else self.auto_tone()
        info = self.dec_info
        # the decoder's own fine tuning, once it has heard about the latest choice
        if info and info[3][0] == self.dec_kind and abs(info[3][1] - tone) < 1:
            tone = info[1]
        self.text(QRectF(r.x() + 4, r.y(), 160, 16), "DECODE  " + self.dec_kind, BLUE, 13,
                  align=Qt.AlignmentFlag.AlignLeft)
        self.text(QRectF(r.right() - 84, r.y(), 80, 16), f"{tone:.0f} Hz", BLUE, 13, align=Qt.AlignmentFlag.AlignRight)
        g = r.adjusted(1, 18, -1, -14)
        lo, hi = self.view()
        self.audio_rect, self.audio_view = g, (lo, hi)

        def x(hz):
            return g.x() + (hz - lo) / (hi - lo) * g.width()
        p.fillRect(g, QColor("#04040c"))
        if self.rows:
            w, h, n = 380, len(self.rows), self.rows.maxlen
            at = np.linspace(lo, hi, w) / BIN
            db = np.array([np.interp(at, np.arange(len(a)), a) for a in self.rows])
            base = float(np.percentile(db, 40))
            lev = np.zeros((n, w))
            lev[:h] = np.clip((db - base - 3) / 42, 0, 1)
            pic = WF_LUT[(lev * 255).astype(np.uint8)]
            p.drawImage(g, QImage(pic.tobytes(), w, n, w * 4, QImage.Format.Format_RGB32))
            line = QPainterPath()                # the signal of this moment on top of its history
            for i in range(0, w, 2):
                q = QPointF(g.x() + i / (w - 1) * g.width(), g.bottom() - float(lev[:2, i:i + 2].max()) * g.height() * 0.9)
                line.lineTo(q) if i else line.moveTo(q)
            p.setPen(QPen(QColor("#d0d0ff"), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(line)
        p.setPen(QPen(QColor("#ff3030"), 1.6))
        for off in {"CW": (0,), "RTTY": (-85, 85), "PSK31": (-16, 16)}[self.dec_kind]:
            p.drawLine(QPointF(x(tone + off), g.y()), QPointF(x(tone + off), g.bottom()))
        step = 100 if hi - lo <= 1000 else 500
        for f in range(int(-(-lo // step) * step), int(hi) + 1, step):
            lx = min(max(x(f), g.x() + 14), g.right() - 14)
            self.text(QRectF(lx - 20, g.bottom(), 40, 13), str(f), GREY, 10, bold=False)
        self.hit(r, self.click_audio, lambda n: self.pick_tone(tone + 5 * n))

    def click_audio(self):
        """Take the signal under or next to the pointer; if there is none, exactly that place."""
        g, (lo, hi) = self.audio_rect, self.audio_view
        per = (hi - lo) / g.width()
        hz = lo + (self.press_at.x() - g.x()) * per
        self.pick_tone(self.strongest(hz, 14 * per) or hz)

"""python -m ft710panel [--demo] [--port /dev/... or COM5]

SPDX-License-Identifier: GPL-3.0-or-later
"""
import argparse
import os
import signal
import sys

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from . import cat, sim
from .audio import AudioError, Decoder, NamedAudio, RadioAudio
from .ft4222 import FT4222
from .panel import FULL_W, H, KEYS_H, Panel
from .scope import ScopeReader
from .share import FLRIG_PORT, HAMLIB_PORT, Share


class Bridge(QObject):
    """Carries data from the worker threads to the GUI thread."""
    state = Signal(object)
    frame = Signal(object)
    cat_status = Signal(bool, str)
    scope_status = Signal(bool, str)
    text = Signal(str)
    sent = Signal(str, float)
    audio = Signal(object)
    audio_status = Signal(bool, str)


def build(demo=False, port=None, audio=None):
    b = Bridge()
    if demo:
        radio = sim.SimRadio()

        def open_cat():
            return sim.SimPort(radio)

        def open_scope():
            return sim.SimScope(radio)

        def open_audio():
            return sim.SimAudio(radio)
    else:
        def open_cat():
            path = port or cat.find_port()
            if not path:
                raise cat.CatError("FT-710 USB port not found (radio off or unplugged?)")
            return cat.open_port(path)
        open_scope = FT4222

        def open_audio():
            if audio or sys.platform == "win32":
                return NamedAudio(audio)
            path = port or cat.find_port()
            if not path:
                raise AudioError("radio not found")
            return RadioAudio(path)
    link = cat.CatLink(open_cat, b.state.emit, b.cat_status.emit)
    scope = ScopeReader(open_scope, b.frame.emit, b.scope_status.emit)
    w = Panel(link.send)
    w.setWindowTitle("FT-710 Panel" + (" (demo)" if demo else ""))
    room = w.screen().availableGeometry()
    k = min(room.width() * 0.97 / FULL_W, room.height() * 0.9 / (H + KEYS_H), 1.4)
    w.resize(int(FULL_W * k), int((H + KEYS_H) * k))
    w.decoder = Decoder(open_audio, b.text.emit, b.audio.emit, b.audio_status.emit, b.sent.emit)
    b.text.connect(w.set_text)
    b.sent.connect(w.set_sent)
    b.audio.connect(w.set_audio)
    b.audio_status.connect(w.set_audio_status)
    b.state.connect(w.set_state)
    b.frame.connect(w.set_frame)
    b.cat_status.connect(w.set_cat_status)
    b.scope_status.connect(w.set_scope_status)
    return w, link, scope, b


def main():
    ap = argparse.ArgumentParser(prog="ft710panel", description="Native front panel for the Yaesu FT-710")
    ap.add_argument("--demo", action="store_true", help="use a simulated radio")
    ap.add_argument("--port", help="serial port of the radio (default: found automatically)")
    if sys.platform == "win32":
        ap.add_argument("--audio", metavar="NAME", help="the radio's sound input, or part of its name")
    else:
        ap.set_defaults(audio=None)              # found automatically
    ap.add_argument("--flrig-port", type=int, metavar="N", help=f"share the radio like flrig (default {FLRIG_PORT}, 0: off)")
    ap.add_argument("--hamlib-port", type=int, metavar="N", help=f"share it like rigctld (default {HAMLIB_PORT}, 0: off)")
    a = ap.parse_args()
    if a.flrig_port is None:
        a.flrig_port = 0 if a.demo else FLRIG_PORT      # a simulated radio is shared only on request
    if a.hamlib_port is None:
        a.hamlib_port = 0 if a.demo else HAMLIB_PORT
    app = QApplication(sys.argv[:1])
    app.setDesktopFileName("ft710panel")
    w, link, scope, bridge = build(a.demo, a.port, a.audio)
    # Leave the event loop with the window still in place. app.quit() would destroy it first, and a
    # repaint still on its way then crashes inside Qt's Wayland code.
    app.setQuitOnLastWindowClosed(False)
    w.closing.connect(lambda: app.exit(0))
    link.start()
    scope.start()
    w.decoder.start()
    share = Share(link, a.flrig_port, a.hamlib_port)
    if share.status:
        w.setWindowTitle(f"{w.windowTitle()}  –  {share.status}")
    w.show()
    signal.signal(signal.SIGINT, lambda *_: app.exit(0))
    signal.signal(signal.SIGTERM, lambda *_: app.exit(0))
    tick = QTimer(interval=200)              # lets Python see signals
    tick.timeout.connect(lambda: None)
    tick.start()
    rc = app.exec()
    share.stop()
    link.stop()                              # closes the serial port and the scope
    scope.stop()
    w.decoder.stop()
    sys.stdout.flush()
    sys.stderr.flush()
    # The radio is released; the window goes with the process.
    os._exit(rc)


if __name__ == "__main__":
    main()

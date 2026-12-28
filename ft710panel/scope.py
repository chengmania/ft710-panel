"""Background reader that delivers decoded scope frames.

SPDX-License-Identifier: GPL-3.0-or-later
"""
import threading

from . import frame
from .ft4222 import ScopeUsbError


class ScopeReader(threading.Thread):
    def __init__(self, opener, on_frame, on_status):
        super().__init__(daemon=True, name="scope")
        self.opener, self.on_frame, self.on_status = opener, on_frame, on_status
        self.stop_flag = threading.Event()

    def run(self):
        while not self.stop_flag.is_set():
            dev, up = None, False
            try:
                dev = self.opener()
                asm, dry = frame.Assembler(), 0
                while not self.stop_flag.is_set():
                    got = asm.feed(dev.read())
                    dry = 0 if got else dry + 1
                    if got:
                        if not up:
                            up = True
                            self.on_status(True, "")
                        self.on_frame(frame.parse(got[-1]))
                    elif dry >= 20:             # about a second: alignment lost, reopen to realign
                        raise ScopeUsbError("Scope connected, but no valid data (is the radio on?)")
            except Exception as e:
                if up:                          # first hiccup after good data: retry at once, quietly
                    quick = True
                else:
                    quick = False
                    self.on_status(False, str(e))
                self.stop_flag.wait(0.1 if quick else 2)
            finally:
                if dev is not None:
                    dev.close()

    def stop(self):
        self.stop_flag.set()
        if self.is_alive():
            self.join(4)

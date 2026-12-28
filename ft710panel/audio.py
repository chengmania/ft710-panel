"""The radio's received audio, taken from its USB sound device, and the decoder thread.

SPDX-License-Identifier: GPL-3.0-or-later
Uses PulseAudio's or PipeWire's parec, so other programs can listen at the same time.
"""
import json
import os
import shutil
import subprocess
import threading

import numpy as np

from . import decode


class AudioError(Exception):
    pass


def usb_hub(path: str) -> str:
    """'.../usb3/3-2/3-2.1/...' -> '.../usb3/3-2': the hub inside the radio."""
    parts = path.split("/")
    usb = [i for i, p in enumerate(parts) if p[:1].isdigit() and "-" in p and ":" not in p and p.replace("-", "").replace(".", "").isdigit()]
    return "/".join(parts[:usb[-1]]) if len(usb) > 1 else ""


def find_source(port: str, sources=None, sysfs=None) -> tuple[str, str]:
    """(sound source, its sysfs path) on the same USB hub as the radio's serial port.

    It never falls back to another source: that could be a microphone.
    """
    if sources is None:
        if not shutil.which("pactl") or not shutil.which("parec"):
            raise AudioError("pactl and parec are missing (package pulseaudio-utils)")
        out = subprocess.run(["pactl", "-f", "json", "list", "sources"], capture_output=True, timeout=5,
                             env={**os.environ, "LC_ALL": "C.UTF-8"})
        try:
            sources = json.loads(out.stdout)
        except ValueError:
            raise AudioError("cannot list sound devices") from None
    if sysfs is None:
        sysfs = os.path.realpath(f"/sys/class/tty/{os.path.basename(os.path.realpath(port))}/device")
    hub = usb_hub(sysfs)
    for s in sources:
        path = s.get("properties", {}).get("sysfs.path", "")
        full = path if path.startswith("/sys") else "/sys" + path
        if hub and full.startswith(hub + "/") and not s["name"].endswith(".monitor"):
            return s["name"], full
    raise AudioError("the radio's USB sound device was not found")


class RadioAudio:
    """Blocking reader: 8 kHz mono samples from -1 to 1."""

    def __init__(self, port):
        name, self.path = find_source(port)
        self.p = subprocess.Popen(
            ["parec", f"--device={name}", "--format=s16le", f"--rate={decode.RATE}", "--channels=1", "--raw",
             "--latency-msec=50", "--client-name=FT-710 Panel", "--property=node.dont-reconnect=true"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def read(self, n):
        # if the radio is unplugged the sound server might switch us to a microphone: stop instead
        d = self.p.stdout.read(n * 2) if os.path.exists(self.path) else b""
        if len(d) < n * 2:
            raise AudioError("the radio's sound stopped")
        return np.frombuffer(d, "<i2") / 32768

    def close(self):
        self.p.terminate()
        self.p.stdout.close()
        self.p.wait(2)


class Decoder(threading.Thread):
    """Listens and decodes while switched on. Callbacks run on this thread."""
    BLOCK = 800

    def __init__(self, opener, on_text, on_info, on_status):
        super().__init__(daemon=True, name="decode")
        self.opener, self.on_text, self.on_info, self.on_status = opener, on_text, on_info, on_status
        self.want = ("CW", 600.0, False, 0)          # kind, tone, mark high, restart counter
        self.active, self.stop_flag = threading.Event(), threading.Event()

    def tune(self, kind, tone, high=False):
        if self.want[:3] != (kind, tone, high):
            self.want = (kind, tone, high, self.want[3])

    def restart(self):
        self.want = (*self.want[:3], self.want[3] + 1)

    def make(self, want):
        kind, tone, high, _ = want
        return decode.Rtty(self.on_text, tone, high) if kind == "RTTY" else decode.KINDS[kind](self.on_text, tone)

    def run(self):
        while not self.stop_flag.is_set():
            if not self.active.wait(0.2):
                continue
            src = None
            try:
                src = self.opener()
                self.on_status(True, "")
                have, dec, recent, i = None, None, np.zeros(2048), 0
                while self.active.is_set() and not self.stop_flag.is_set():
                    x = src.read(self.BLOCK)
                    if self.want != have:
                        have = self.want
                        dec = self.make(have)
                    dec.feed(x)
                    recent = np.concatenate((recent, x))[-2048:]
                    i += 1
                    if i % 2 == 0:
                        p = np.abs(np.fft.rfft(recent * np.hanning(2048)))[:769]        # 0-3 kHz
                        self.on_info((20 * np.log10(p + 1e-6), dec.tone, dec.label()))
            except Exception as e:                   # no sound device, unplugged: report and retry
                self.on_status(False, str(e))
                self.stop_flag.wait(2)
            finally:
                if src is not None:
                    src.close()

    def stop(self):
        self.stop_flag.set()
        self.active.set()
        if self.is_alive():
            self.join(3)

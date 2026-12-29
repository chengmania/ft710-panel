"""The radio's received audio, taken from its USB sound device, and the decoder thread.

SPDX-License-Identifier: GPL-3.0-or-later
Uses PulseAudio's or PipeWire's parec, so other programs can listen at the same time.
"""
import json
import os
import queue
import shutil
import subprocess
import threading
import time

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


class NamedAudio:
    """The same for Windows, where the user names the device: nothing there tells it apart from a microphone."""

    def __init__(self, name, sd=None):
        if not name:
            raise AudioError("start with --audio NAME to choose the radio's sound (see INSTALL)")
        if sd is None:
            try:
                import sounddevice as sd
            except (ImportError, OSError):
                raise AudioError("sounddevice is missing (pip install sounddevice)") from None
        apis = sd.query_hostapis()               # MME converts to 8 kHz by itself
        hits = [i for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0
                and apis[d["hostapi"]]["name"] == "MME" and name.lower() in d["name"].lower()]
        if len(hits) != 1:
            raise AudioError(f"{len(hits) or 'no'} sound inputs match '{name}'")
        self.q, self.rest = queue.Queue(200), b""
        self.s = sd.RawInputStream(samplerate=decode.RATE, blocksize=400, device=hits[0], channels=1, dtype="int16",
                                   callback=self.heard)
        self.s.start()

    def heard(self, data, frames, time_info, status):
        try:
            self.q.put_nowait(bytes(data))
        except queue.Full:
            pass

    def read(self, n):
        while len(self.rest) < n * 2:
            try:
                self.rest += self.q.get(timeout=2)
            except queue.Empty:
                raise AudioError("the radio's sound stopped") from None
        d, self.rest = self.rest[:n * 2], self.rest[n * 2:]
        return np.frombuffer(d, "<i2") / 32768

    def close(self):
        self.s.close()


class Decoder(threading.Thread):
    """Listens and decodes while switched on. Callbacks run on this thread."""
    BLOCK = 400

    def __init__(self, opener, on_text, on_info, on_status, on_sent=lambda s, began: None):
        super().__init__(daemon=True, name="decode")
        self.opener, self.on_text, self.on_info, self.on_status = opener, on_text, on_info, on_status
        self.on_sent = on_sent                       # text and the time its first element began
        self.want = ("CW", 600.0, False, False)      # kind, tone, mark high, chosen by hand
        self.keyer = (600.0, 0)                      # pitch and speed of the radio's own keyer; 0: unknown
        self.tx_until = 0.0                          # end of the radio's transmission, infinite while it lasts
        self.active, self.stop_flag = threading.Event(), threading.Event()

    def tune(self, kind, tone, high=False, by_hand=False):
        self.want = (kind, tone, high, by_hand)

    def make(self, want):
        kind, tone, high, _ = want
        return decode.Rtty(self.on_text, tone, high) if kind == "RTTY" else decode.KINDS[kind](self.on_text, tone)

    def retune(self, dec, have, want):
        """Keep what is known about the signal for a small correction."""
        if dec is None or have[0] != want[0] or have[2] != want[2]:
            dec = self.make(want)
        else:
            far = abs(dec.tone - want[1]) > 20
            dec.set_tone(want[1])
            if far:
                dec.reset()
        if want[0] == "CW":                          # chosen by hand: do not wander off to a neighbour
            dec.PULL = 25 if want[3] else decode.Cw.PULL
        return dec

    def own(self):
        """Decoder for the operator's sending. It always listens; the panel shows its text while transmitting."""
        def emit(s):
            self.on_sent(s, time.time() - (k.count - k.began) * k.HOP / decode.RATE)
        k = decode.Cw(emit, self.keyer[0]) if not self.keyer[1] else decode.Keyer(emit, *self.keyer)
        return k

    def run(self):
        while not self.stop_flag.is_set():
            if not self.active.wait(0.2):
                continue
            src = None
            try:
                src = self.opener()
                self.on_status(True, "")
                have, dec, own, keyer, was_tx = None, None, None, None, False
                recent, i = np.zeros(2048), 0
                while self.active.is_set() and not self.stop_flag.is_set():
                    x = src.read(self.BLOCK)
                    want = self.want
                    if want != have:
                        dec, have = self.retune(dec, have, want), want
                    if have[0] == "CW":
                        if self.keyer != keyer:
                            keyer = self.keyer
                            own = self.own()
                        own.feed(x)
                        if time.time() < self.tx_until:
                            was_tx = True
                        else:
                            if was_tx:               # the other station again: other level, other speed
                                was_tx = False
                                dec.resume()
                            dec.feed(x)
                    else:
                        dec.feed(x)
                    recent = np.concatenate((recent, x))[-2048:]
                    i += 1
                    if i % 2 == 0:
                        p = np.abs(np.fft.rfft(recent * np.hanning(2048)))[:769]        # 0-3 kHz
                        self.on_info((20 * np.log10(p + 1e-6), dec.tone, dec.label(), have))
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

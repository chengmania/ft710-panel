"""Command line scope test: python -m ft710panel.probe [seconds] [dump-file]

SPDX-License-Identifier: GPL-3.0-or-later
"""
import sys
import time

from . import frame
from .ft4222 import FT4222, ScopeUsbError


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 5
    try:
        dev = FT4222()
    except ScopeUsbError as e:
        sys.exit(f"FAILED: {e}")
    print("chip version", dev.version, "packet", dev.packet)
    asm, frames, raw, t0 = frame.Assembler(), [], bytearray(), time.time()
    try:
        while time.time() - t0 < secs:
            data = dev.read()
            raw += data
            frames += asm.feed(data)
    except ScopeUsbError as e:
        print("ERROR", e)
    finally:
        dev.close()
    dt = time.time() - t0
    print(f"{len(raw)} bytes, {len(frames)} frames, {len(frames) / dt:.1f} fps, resyncs {asm.resyncs}")
    if len(sys.argv) > 2:
        with open(sys.argv[2], "wb") as f:
            f.write(raw)
    if not frames:
        print("first bytes:", bytes(raw[:64]).hex())
        sys.exit("FAILED: no valid frames")
    f = frame.parse(frames[-1])
    print(f"VFO-A {f.freq_a} VFO-B {f.freq_b} mode {f.mode} span {f.span} scope mode {f.scope_mode:X}")
    print(f"levels min {min(f.wf)} max {max(f.wf)}, distinct frames {len(set(frames))}")
    print("OK")


if __name__ == "__main__":
    main()

import random

import pytest

from ft710panel import frame
from ft710panel.ft4222 import strip_status


def make(fill=0x40, freq="0014250000"):
    r = bytearray([fill]) * frame.SIZE
    r[2900 + 64:2900 + 69] = bytes.fromhex(freq)
    r[2900 + 89:2900 + 94] = bytes.fromhex("0007074000")
    r[2900 + 32], r[2900 + 60], r[2900 + 17] = 6, 1, 4
    r[-64:] = frame.SYNC * 16
    return bytes(r)


def test_parse():
    f = frame.parse(make())
    assert (f.freq_a, f.freq_b, f.span, f.mode, f.scope_mode) == (14250000, 7074000, 100000, "2", 4)
    assert len(f.wf) == 850 and f.wf[0] == 255 - 0x40


def test_frequency_axis():
    f = frame.parse(make())
    assert f.freq_at(425) == 14250000
    assert (f.freq_at(30), f.freq_at(820)) == (14200000, 14300000)
    r = bytearray(make())
    r[2900 + 17], r[2900 + 32] = 0xA, 0x87          # FIX, 200 kHz: values seen on a real radio
    r[2900 + 144:2900 + 148] = (3500000).to_bytes(4, "big")
    f = frame.parse(bytes(r))
    assert (f.span, f.freq_at(30), f.freq_at(820)) == (200000, 3500000, 3700000)
    assert f.index_of(3600000) == 425


def test_rejects_bad_frames():
    for bad in (b"", make()[:-1], bytes(4096)):
        with pytest.raises(ValueError):
            frame.parse(bad)


@pytest.mark.parametrize("chunk", [1, 7, 512, 4096, 9999])
def test_assembler_any_offset_and_chunk(chunk):
    want = [make(i + 1) for i in range(6)]
    stream = b"".join(want)[1234:]
    a, got = frame.Assembler(), []
    for i in range(0, len(stream), chunk):
        got += a.feed(stream[i:i + chunk])
    assert got == want[1:]


def test_assembler_recovers_from_lost_bytes():
    want = [make(i + 1) for i in range(6)]
    s = b"".join(want)
    a = frame.Assembler()
    got = a.feed(s[:9000] + s[9100:])
    assert a.resyncs == 1 and want[-1] in got and all(g in want for g in got)


def test_assembler_noise_is_bounded():
    a = frame.Assembler()
    for _ in range(50):
        assert a.feed(random.Random(1).randbytes(4096)) == []
    assert len(a.buf) <= 16


def test_strip_status():
    assert strip_status(b"\x02\x00" + b"a" * 62 + b"\x02\x00bc") == b"a" * 62 + b"bc"
    assert strip_status(b"\x02\x00") == b""

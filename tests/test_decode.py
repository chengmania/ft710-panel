import difflib
import time

import numpy as np
import pytest

from ft710panel import audio, codes, decode, signals, sim
from test_cat import wait
from test_panel import click, ui, wheel  # noqa: F401

TEXT = "CQ CQ DE W1AW W1AW K UR RST 599 599 NAME JOE QTH PA 73"


def run(cls, x, block=800, **kw):
    out = []
    d = cls(out.append, **kw)
    x = np.concatenate((np.zeros(8000), x, np.zeros(12000)))
    x = signals.noisy(x, run.snr)
    for i in range(0, len(x), block):
        d.feed(x[i:i + block])
    return " ".join("".join(out).split())


@pytest.mark.parametrize("wpm", [8, 13, 20, 30, 45])
@pytest.mark.parametrize("snr", [20, 3])
def test_cw(wpm, snr):
    run.snr = snr
    assert run(decode.Cw, signals.cw(TEXT, wpm, 625), tone=600) == TEXT


def test_cw_change_of_station():
    run.snr = 15
    x = np.concatenate((signals.cw("CQ DE W1AW K", 15), np.zeros(30000), signals.cw("W1AW DE K3XYZ K3XYZ", 28, 630)))
    assert run(decode.Cw, x) == "CQ DE W1AW K W1AW DE K3XYZ K3XYZ"


@pytest.mark.parametrize("snr", [20, 0])
@pytest.mark.parametrize("high", [False, True])
def test_rtty(snr, high):
    run.snr = snr
    out = run(decode.Rtty, signals.rtty(TEXT, 2225, mark_high=high), tone=2210, mark_high=high)
    assert out.endswith(TEXT[3:])


@pytest.mark.parametrize("off", [0, -12, 30])
def test_psk31_locks_on_near_the_click(off):
    run.snr = 0
    assert run(decode.Psk, signals.psk31("the quick Brown fox, 123!? " * 2, 1500 + off)).endswith("Brown fox, 123!?")


@pytest.mark.parametrize("cls", [decode.Cw, decode.Rtty, decode.Psk])
def test_noise_prints_nothing(cls):
    run.snr = 0
    assert len(run(cls, np.zeros(8000 * 40))) <= 1


@pytest.mark.parametrize("cls", [decode.Cw, decode.Rtty, decode.Psk])
def test_faster_than_real_time(cls):
    run.snr = 0
    t = time.time()
    run(cls, np.zeros(8000 * 10))
    assert time.time() - t < 3


def test_code_tables():
    assert len(codes.LTRS) == len(codes.FIGS) == 32 and len(codes.VARICODE_IN) == 128
    assert all("00" not in c and c[0] == c[-1] == "1" for c in codes.VARICODE)


ROOT = "/sys/devices/pci0000:00/0000:00:08.1/usb3"
SOURCES = [{"name": "mic", "properties": {"sysfs.path": "/devices/pci0000:00/0000:00:08.1/usb3/3-1/3-1.1/3-1.1:1.0/sound/card3"}},
           {"name": "radio.monitor", "properties": {"sysfs.path": "/devices/pci0000:00/0000:00:08.1/usb3/3-2/3-2.2/3-2.2:1.0/sound/card2"}},
           {"name": "radio", "properties": {"sysfs.path": "/devices/pci0000:00/0000:00:08.1/usb3/3-2/3-2.2/3-2.2:1.0/sound/card2"}}]


def test_finds_the_radios_sound_and_never_a_microphone():
    tty = ROOT + "/3-2/3-2.1/3-2.1:1.0/ttyUSB0"
    assert audio.find_source("", SOURCES, tty)[0] == "radio"
    for src, port in ((SOURCES[:2], tty), (SOURCES, ROOT + "/3-4/3-4:1.0/ttyUSB0"), (SOURCES, "/sys/devices/platform/serial")):
        with pytest.raises(audio.AudioError):
            audio.find_source("", src, port)


def test_named_sound_device_for_windows():
    class Stream:
        def __init__(self, device, callback, **kw):
            self.device, self.cb, self.closed = device, callback, False

        def start(self):
            for v in (1000, -1000):
                self.cb(np.full(300, v, "<i2").tobytes(), 300, None, None)

        def close(self):
            self.closed = True

    class Sd:
        RawInputStream = Stream

        def query_hostapis(self): return [{"name": "MME"}, {"name": "Windows WASAPI"}]

        def query_devices(self):
            return [{"name": n, "hostapi": h, "max_input_channels": c} for n, h, c in (
                ("Microphone (FIFINE)", 0, 2), ("Speakers (USB Audio Device)", 0, 0),
                ("Microphone (USB Audio Device)", 0, 1), ("Microphone (USB Audio Device)", 1, 1))]
    a = audio.NamedAudio("usb audio", Sd())
    assert a.s.device == 2
    x = a.read(400)
    assert len(x) == 400 and x[0] > 0 > x[-1]
    a.close()
    assert a.s.closed
    for name in (None, "", "Microphone", "nothing"):         # never guesses
        with pytest.raises(audio.AudioError):
            audio.NamedAudio(name, Sd())


def test_decoder_thread_starts_stops_and_retries():
    radio, text, status, tries = sim.SimRadio(), [], [], []
    radio.r["MD0"] = "3"

    def opener():
        tries.append(1)
        if len(tries) == 1:
            raise audio.AudioError("not there")
        return sim.SimAudio(radio, pace=False)
    d = audio.Decoder(opener, text.append, lambda i: time.sleep(0.001), lambda ok, m: status.append((ok, m)))
    d.tune("CW", 700)
    d.start()
    time.sleep(0.3)
    assert not tries                         # silent until switched on
    d.active.set()
    assert wait(lambda: "FT710" in "".join(text), 8)
    assert status[:2] == [(False, "not there"), (True, "")]
    d.active.clear()
    time.sleep(0.4)
    n = len(text)
    time.sleep(0.3)
    assert len(text) == n
    d.stop()
    assert not d.is_alive()


class FakeDecoder:
    def __init__(self):
        import threading
        self.active, self.tuned, self.keyer, self.tx_until = threading.Event(), None, None, 0

    def tune(self, *a):
        self.tuned = a[:3]


@pytest.fixture
def pane(ui):  # noqa: F811
    ui.decoder = FakeDecoder()
    ui.next_multi()
    ui.next_multi()
    ui.grab()
    return ui


def shown(w):
    return "".join(c for c, _ in w.log)


def state(w, **kw):
    from ft710panel import cat
    w.radio.r.update(kw)
    w.set_state(cat.State(w.radio.r))
    w.grab()


def test_multi_key_has_three_positions(ui):  # noqa: F811
    ui.decoder = FakeDecoder()
    seen = []
    for _ in range(4):
        seen.append((ui.multi, ui.decoder.active.is_set()))
        click(ui, 333, 450)
    assert seen == [(0, False), (1, False), (2, True), (0, False)] and ui.sent == []


def test_decoder_follows_the_radio(pane):
    for mode, want in (("3", ("CW", 700.0, False)), ("6", ("RTTY", 2210.0, False)), ("9", ("RTTY", 2210.0, True)),
                       ("E", ("PSK31", 1500.0, False)), ("2", ("PSK31", 1500.0, False))):
        state(pane, MD0=mode)
        assert pane.decoder.tuned == want
    state(pane, MD0="3", KP="30")
    assert pane.decoder.tuned == ("CW", 600.0, False)


def test_decoder_keys_and_click_on_a_signal(pane):
    click(pane, 392 + 46 + 24, 323)          # RTTY
    click(pane, 392 + 46 + 52 + 58 + 20, 323)                  # REV
    assert pane.decoder.tuned == ("RTTY", 2210.0, True)
    click(pane, 392 + 46 + 52 + 27, 323)     # PSK31
    click(pane, 1 + 382 * (1000 - 300) / 2400, 360)
    assert pane.decoder.tuned[0] == "PSK31" and abs(pane.decoder.tuned[1] - 1000) < 15
    t = pane.decoder.tuned[1]
    wheel(pane, 100, 360, 1)
    assert pane.decoder.tuned[1] == t + 5 and pane.sent == []


def test_received_and_sent_text_are_told_apart(pane):
    pane.set_text("CQ DE W1AW")
    pane.set_sent("E", time.time())          # heard, but the radio is not known to transmit yet
    assert shown(pane) == "CQ DE W1AW"
    pane.own.clear()
    state(pane, TX="2")
    pane.set_text("GARBLE")                  # the receive decoder has no say now
    for c in "W1AW DE FT710":
        pane.set_sent(c, time.time())
    assert shown(pane) == "CQ DE W1AW\nW1AW DE FT710"
    assert [s for _, s in pane.log] == [False] * 10 + [True] * 14
    pane.grab()
    pane.clear_text()
    assert not pane.log


def test_own_cw_message_is_shown_as_it_is_sent(pane):
    from PySide6.QtTest import QTest
    state(pane, MD0="3", KS="060")
    pane.pop_message()
    pane.popup[2][0][2]()
    pane.set_text("GARBLE")                  # the sidetone must not appear a second time
    QTest.qWait(700)
    assert "CQ CQ CQ DE FT710 K".startswith(shown(pane)) and 1 < len(shown(pane)) < 12
    assert all(s for _, s in pane.log)
    pane.stop_any_message()
    n = shown(pane)
    QTest.qWait(300)
    assert shown(pane) == n


def test_long_text_wraps_and_scrolls(pane):
    from ft710panel.decodepane import wrap
    pane.set_text("THE QUICK BROWN FOX " * 40)
    pane.grab()
    lines = wrap(pane.log, 30)
    assert max(map(len, lines)) <= 31 and "".join(c for ln in lines for c, _ in ln) == shown(pane)
    wheel(pane, 600, 380, 3)
    assert pane.log_scroll == 3
    wheel(pane, 600, 380, -9)
    assert pane.log_scroll == 0


def test_no_sound_message(pane):
    pane.set_audio_status(False, "not found")
    pane.grab()


def info(pane, tones, kind="CW", tone=700.0, n=12):
    """Audio spectra as the decoder thread reports them."""
    t = np.arange(2048) / 8000
    rng = np.random.default_rng(1)
    for i in range(n):
        x = rng.normal(0, 0.02, 2048) + sum(0.3 * np.sin(2 * np.pi * f * t + i) for f in tones)
        p = np.abs(np.fft.rfft(x * np.hanning(2048)))[:769]
        pane.set_audio((20 * np.log10(p + 1e-6), tone, "", (kind, tone, False, False)))


def x_of(hz, lo, hi):
    return 1 + (hz - lo) / (hi - lo) * 382


@pytest.mark.parametrize("miss", [-9, 0, 9])
def test_a_click_near_a_signal_takes_it_exactly(pane, miss):
    state(pane, MD0="3", KP="30")
    info(pane, [523, 712], tone=600.0)
    pane.grab()
    click(pane, x_of(712, 250, 950) + miss, 360)
    assert abs(pane.dec_tone - 712) < 4
    pane.grab()                                  # the marker moves at once, without waiting for the decoder
    click(pane, x_of(523, 250, 950) + miss, 360)
    assert abs(pane.dec_tone - 523) < 4
    click(pane, x_of(850, 250, 950), 360)        # nothing there: that very place
    assert abs(pane.dec_tone - 850) < 4


def test_click_on_rtty_and_psk(pane):
    state(pane, MD0="9")
    info(pane, [2300 - 85, 2300 + 85], "RTTY", 2210.0)
    pane.grab()
    click(pane, x_of(2300, 1710, 2710) + 8, 360)
    assert abs(pane.dec_tone - 2300) < 5
    state(pane, MD0="E")
    pane.rows.clear()
    info(pane, [1234 - 15.6, 1234 + 15.6], "PSK31", 1500.0)
    pane.grab()
    click(pane, x_of(1234, 300, 2700) - 8, 360)
    assert abs(pane.dec_tone - 1234) < 14


def test_scope_click_lands_on_the_signal(pane):
    from ft710panel import frame
    state(pane, MD0="3")
    port = sim.SimScope(pane.radio)
    del port, frame
    fr = pane.fr
    if fr is None:
        pytest.skip("no scope in this fixture")
    pane.img.rows.clear()
    row = np.full(790, 0.2, np.float32)
    row[400] = 0.9
    pane.img.rows.extend([row] * 5)
    hz = pane.scope_clicked(fr.freq_at(404 + 30))
    assert hz == fr.freq_at(430) and pane.seek_at
    assert pane.scope_clicked(fr.freq_at(200)) == fr.freq_at(200)


OWN = "CQ CQ DE FT710 FT710 K"


@pytest.mark.parametrize("wpm", [5, 12, 18, 25, 35, 50])
def test_own_sending_from_the_first_letter(wpm):
    out = []
    k = decode.Keyer(out.append, 600, wpm)
    x = np.concatenate((np.random.default_rng(3).normal(0, 0.03, 4000), signals.cw(OWN, wpm, 600), np.zeros(12000)))
    for i in range(0, len(x), 400):
        k.feed(x[i:i + 400])
    assert "".join(out).strip() == OWN


@pytest.mark.parametrize("wpm", (14, 23, 32))
def test_cw_through_fading(wpm):
    """18 dB up and down every 3 seconds, as heard on 80 m."""
    run.snr = 40
    text = "CQ CQ DE W1AW/4 W1AW/4 K " * 2
    x = np.concatenate((np.zeros(8000), signals.cw(text, wpm, 600) * 0.3, np.zeros(8000)))
    x *= 10 ** (-(9 + 9 * np.sin(2 * np.pi * 0.35 * np.arange(len(x)) / decode.RATE)) / 20)
    x += np.random.default_rng(1).normal(0, 0.004, len(x))
    got = run(decode.Cw, x, tone=600).replace(" ", "")
    want = text.replace(" ", "")
    assert difflib.SequenceMatcher(None, want, got, autojunk=False).ratio() > 0.9, got


def by_hand(text, unit, amp, letter, word):
    """Keying with an operator's wide spaces, in units; 600 Hz."""
    from ft710panel.codes import MORSE
    code = {v: k for k, v in MORSE.items()}
    n, parts = int(unit * decode.RATE), []
    for w in text.split():
        for ch in w:
            for e in code[ch]:
                parts += [np.ones(n * (3 if e == "-" else 1)), np.zeros(n)]
            parts.append(np.zeros(int(n * (letter - 1))))
        parts.append(np.zeros(int(n * (word - letter))))
    k = np.convolve(np.concatenate(parts), np.hanning(40) / np.hanning(40).sum(), "same")
    return amp * k * np.sin(2 * np.pi * 600 / decode.RATE * np.arange(len(k)))


@pytest.mark.parametrize("wpm", (12, 18, 28))
def test_faint_sidetone_after_a_loud_band(wpm):
    """Measured on the radio: noise 2.4e-4 and sidetone about 1.8e-4 while sending, the band 35 dB above that."""
    rng, u = np.random.default_rng(3), 1.2 / wpm
    band = lambda sec: rng.normal(0, 0.0145, int(sec * decode.RATE))
    out, at = [], [0]
    k = decode.Keyer(lambda c: out.append((c, at[0])), 600, wpm)
    turns = []
    for _ in range(3):
        sent = by_hand("TEST DE W1AW", u, 1.8e-4, 4.6, 8.2)
        for loud, x in ((True, band(6)), (False, sent + rng.normal(0, 2.4e-4, len(sent)))):
            out.clear()
            for i in range(0, len(x), 400):
                k.feed(x[i:i + 400])
            if not loud:
                turns.append("".join(c for c, _ in out))
    assert all(t.replace(" ", "").endswith("TESTDEW1AW") for t in turns), turns
    assert all(t.strip().endswith("DE W1AW") for t in turns), turns


@pytest.mark.parametrize("level", (1.8e-4, 3e-3, 0.1))
def test_no_stray_letters_when_the_band_comes_and_goes(level):
    """Slivers of the band must not look like dots, whether the sidetone is faint, middling or strong."""
    rng, out = np.random.default_rng(8), []
    k = decode.Keyer(out.append, 600, 18)
    sent = by_hand("TEST W1AW", 1.2 / 18, level, 3, 7)
    for turn in range(12):
        n = int((3 + turn * 0.37) * decode.RATE)
        x = np.concatenate((rng.normal(0, 0.0145, n), sent + rng.normal(0, 2.4e-4, len(sent))))
        for i in range(0, len(x), 400):
            k.feed(x[i:i + 400])
        if turn == 0:                            # before the first transmission the band is not known yet
            assert "".join(out).strip().endswith("TEST W1AW")
            out.clear()
    k.feed(rng.normal(0, 0.0145, 80000))
    assert "".join(out).split() == ["TEST", "W1AW"] * 11


def test_break_in_station_and_operator_take_turns(ui):  # noqa: F811
    """The whole path in real time: receive, send with break-in, receive again."""
    from ft710panel import cat, panel
    w = panel.Panel(lambda c: None)
    rng, wpm = np.random.default_rng(5), 30
    you = signals.cw("DE W1AW W1AW K", 24, 640) * 0.3
    me = signals.cw("W1AW DE FT710", wpm, 600) * 0.5
    x = np.concatenate((np.zeros(4000), you, np.zeros(6000), me, np.zeros(9000), you, np.zeros(9000)))
    a = 4000 + len(you) + 6000
    x += rng.normal(0, 0.01, len(x))
    env = np.convolve(np.abs(me) > 0.05, np.ones(1600), "full")[:len(me)] > 0      # 200 ms semi break-in

    class Src:
        i, t = 0, time.time()

        def read(self, n):
            i = self.i
            self.i = i + n
            if self.i > len(x):
                raise audio.AudioError("end")
            time.sleep(max(0, self.t + self.i / 8000 - time.time()))
            return x[i:self.i]

        def close(self):
            pass
    src = Src()
    text, sent = [], []
    d = audio.Decoder(lambda: src, text.append, lambda i: None, lambda ok, m: None, lambda s, t: sent.append((s, t)))
    w.decoder, w.multi = d, 2
    base = {"MD0": "3", "KP": "30", "KS": f"{wpm:03d}", "KR": "1", "TX": "0"}
    w.set_state(cat.State(base))
    d.start()
    src.t = time.time()
    while src.i < len(x) - 400:
        i = src.i - 1200 - a                     # the state arrives 0.15 s late
        tx = 0 <= i < len(env) and env[i]
        w.set_state(cat.State(base, TX="1" if tx else "0"))
        while text:
            w.set_text(text.pop(0))
        while sent:
            w.set_sent(*sent.pop(0))
        time.sleep(0.05)
    time.sleep(0.3)
    w.set_state(cat.State(base, SM0="1"))
    d.stop()
    mine = "".join(c for c, s in w.log if s).strip()
    theirs = "".join(c for c, s in w.log if not s).split()
    assert mine == "W1AW DE FT710", w.log
    assert theirs == ["DE", "W1AW", "W1AW", "K"] * 2, theirs

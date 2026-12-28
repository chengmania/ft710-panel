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
        self.active, self.tuned, self.restarts = threading.Event(), None, 0

    def tune(self, *a):
        self.tuned = a

    def restart(self):
        self.restarts += 1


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
    click(pane, 344, 323)                    # RTTY
    click(pane, 476, 323)                    # REV
    assert pane.decoder.tuned == ("RTTY", 2210.0, True)
    click(pane, 414, 323)                    # PSK31
    click(pane, 1 + 244 / 3, 360)
    assert pane.decoder.tuned[0] == "PSK31" and abs(pane.decoder.tuned[1] - 1000) < 15
    t = pane.decoder.tuned[1]
    wheel(pane, 100, 360, 1)
    assert pane.decoder.tuned[1] == t + 5 and pane.sent == []


def test_received_and_sent_text_are_told_apart(pane):
    pane.set_text("CQ DE W1AW")
    state(pane, TX="2")
    pane.set_text("W1AW DE FT710")
    assert shown(pane) == "CQ DE W1AW\nW1AW DE FT710" and pane.decoder.restarts == 1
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

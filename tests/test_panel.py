import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ft710panel import cat, frame, panel, sim


@pytest.fixture
def ui():
    app = QApplication.instance() or QApplication([])
    radio, sent = sim.SimRadio(), []
    port = sim.SimPort(radio)

    def send(c):
        sent.append(cat.check_set(c))
        port.write(c.encode() + b";")
        w.set_state(cat.State(radio.r))
    w = panel.Panel(send)
    w.resize(panel.FULL_W, 532)     # scale 1: the helpers below add the left column
    w.show()
    w.set_cat_status(True, "")
    w.set_scope_status(True, "")
    w.set_state(cat.State(radio.r))
    w.set_frame(frame.parse(sim.SimScope(radio, 0).frame()))
    w.sent, w.radio, w.app = sent, radio, app
    w.grab()
    yield w
    w.hide()


def click(w, x, y):
    QTest.mouseClick(w, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(x) + panel.LEFT, int(y)))
    w.grab()


def wheel(w, x, y, n):
    p = QPointF(x + panel.LEFT, y)
    w.wheelEvent(QWheelEvent(p, p, QPoint(), QPoint(0, 120 * n), Qt.MouseButton.NoButton,
                             Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    w.grab()


def test_click_scope_tunes_to_that_frequency(ui):
    click(ui, 600, 300)             # 200 kHz span: 600 is +50 kHz
    assert ui.sent == ["FA007110000"]


def test_click_axis_or_edges_never_misfires(ui):
    click(ui, 400, 415)
    assert ui.sent == []


def test_span_popup(ui):
    click(ui, 600, 450)
    assert ui.popup[0] == "SPAN"
    ui.popup[2][6][2]()
    assert ui.sent == ["SS0560000"] and ui.popup is None


def test_popup_outside_click_closes(ui):
    click(ui, 60, 140)
    assert ui.popup[0] == "ATT"
    click(ui, 5, 5)
    assert ui.popup is None and ui.sent == []


def test_strip_dnf_toggle_and_front_keys(ui):
    click(ui, 275, 140)
    click(ui, 360, 510)             # NB
    click(ui, 200, 510)             # A/B
    assert ui.sent == ["BC01", "NB01", "SV"]
    assert ui.radio.r["VS"] == "1"


def test_after_ab_swap_vfo_b_is_main(ui):
    click(ui, 200, 510)
    assert ui.main_freq() == 7015000 and ui.sub_freq() == 7060000
    QTest.keyClick(ui, Qt.Key.Key_Right)
    assert ui.sent == ["SV", "FB007015010"] and ui.radio.r["FA"] == "007060000"
    ui.grab()
    click(ui, 280, 510)             # A=B copies main to sub
    assert ui.sent[-1] == "BA" and ui.radio.r["FA"] == "007015010"


def test_scope_mode_cycle_keeps_family(ui):
    for _ in range(3):
        click(ui, 60, 450)
    assert ui.sent == ["SS0670000", "SS06A0000", "SS0640000"]


def test_wheel_on_digit_tunes_that_digit(ui):
    ones = [h for h in ui.hits if h[1] == ui.open_keypad]
    r = ones[3][0]                  # 4th digit from the right = kHz
    wheel(ui, r.center().x(), r.center().y(), 1)
    assert ui.sent == ["FA007061000"]


def test_keypad_typing(ui):
    QTest.keyClicks(ui, "14.074")
    QTest.keyClick(ui, Qt.Key.Key_Return)
    assert ui.sent == ["FA014074000"]
    QTest.keyClicks(ui, "99")
    QTest.keyClick(ui, Qt.Key.Key_Return)
    assert len(ui.sent) == 1 and "range" in ui.note


def test_lock_blocks_tuning(ui):
    click(ui, 1123, 446)
    click(ui, 600, 300)
    assert ui.sent == ["LK1"]


def test_nothing_sent_when_disconnected(ui):
    ui.set_cat_status(False, "gone")
    ui.grab()
    click(ui, 600, 300)
    click(ui, 200, 510)
    assert ui.sent == []


def test_all_views_modes_and_every_control(ui):
    """Press everything in every view: no crash, and only allowed commands."""
    for m in cat.MODE_NAMES:
        ui.radio.r["MD0"] = m
        for view in range(8):
            ui.dss, ui.multi, ui.expand = view & 1, view & 2, view & 4
            ui.set_state(cat.State(ui.radio.r))
            ui.grab()
        for i in range(len(ui.hits)):
            ui.popup = ui.entry = None
            ui.dss, ui.multi, ui.expand = True, True, False
            ui.grab()
            if i < len(ui.hits) and ui.hits[i][1]:
                ui.hits[i][1]()
                ui.grab()
                if ui.popup:
                    ui.popup[2][-1][2]()
            ui.radio.r["MD0"] = m
            if i < len(ui.hits) and ui.hits[i][2]:
                ui.hits[i][2](1)
            if i < len(ui.hits) and ui.hits[i][3]:
                ui.hits[i][3]()
    assert not any(c.startswith(("KY", "PB")) for c in ui.sent)      # only the message keys do that
    assert ui.sent and all(cat.ALLOWED.fullmatch(c) for c in ui.sent)
    assert not any(c.startswith(("TX", "MX", "AC", "VX", "PS", "EX")) for c in ui.radio.log)


def test_scope_audio_settings_keep_the_radios_other_digits(ui):
    ui.multi = True
    ui.grab()
    click(ui, 200, 360)
    ui.popup[2][4][2]()
    ui.grab()
    click(ui, 600, 360)
    ui.popup[2][2][2]()
    assert ui.sent == ["SS0701410", "SS0721410"]


def test_missing_data_draws(ui):
    ui.set_state(cat.State())
    ui.set_scope_status(False, "none")
    ui.multi = True
    ui.grab()


def test_fast_enough(ui):
    sc = sim.SimScope(ui.radio, 0)
    for _ in range(50):
        ui.set_frame(frame.parse(sc.frame()))
    fr = [frame.parse(sc.frame()) for _ in range(10)]
    t = time.time()
    for f in fr:
        ui.set_frame(f)
        ui.grab()
    assert (time.time() - t) / 10 < 0.08


def test_s_units():
    assert [panel.s_units(x) for x in (0, 65, 130, 172)] == ["S0", "S5", "S9", "S9+20"]
    assert panel.group(7060000) == "7.060.000"


@pytest.mark.parametrize("speed,rows", [(0, 6), (1, 10), (2, 15), (3, 30), (4, 60), (5, 0)])
def test_waterfall_follows_the_speed_setting(ui, speed, rows):
    ui.radio.r["SS00"] = f"{speed}0000"
    sc = sim.SimScope(ui.radio, 0)
    ui.img.clear()
    for _ in range(60):
        ui.set_frame(frame.parse(sc.frame()))
    assert len(ui.img.rows) == rows
    assert ui.img.trace(800).max() > 0       # the spectrum line stays live, even in STOP

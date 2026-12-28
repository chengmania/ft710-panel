import math

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from ft710panel import cat, controls, panel
from test_panel import click, ui, wheel  # noqa: F401


def pt(x, y):
    return QPoint(int(round(x)) + panel.LEFT, int(round(y)))


def drag(w, cx, cy, r, degrees, steps=60):
    def at(a):
        return pt(cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a)))
    QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=at(0))
    for i in range(1, steps + 1):
        QTest.mouseMove(w, at(degrees * i / steps))
        w.app.processEvents()
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=at(degrees))
    w.grab()


def hold(w, x, y):
    QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=pt(x, y))
    QTest.qWait(800)
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=pt(x, y))
    w.grab()


def test_dial_drag_one_turn_is_200_steps(ui):
    drag(ui, 1216, 262, 110, 360)
    assert abs(int(ui.radio.r["FA"]) - 7064000) <= 40       # LSB: 20 Hz x 200
    drag(ui, 1216, 262, 110, -360)
    assert abs(int(ui.radio.r["FA"]) - 7060000) <= 40


def test_dial_is_not_pulled_back_by_old_readings(ui):
    """Turn up, then down, while late answers from the radio still arrive."""
    ui._send = lambda c: None                # the radio is slow: nothing takes effect yet
    ui.turn_dial(9)
    ui.turn_dial(-4)
    for f in (7060000, 7060100, 7060180, 7060060):
        ui.radio.r["FA"] = f"{f:09d}"
        ui.set_state(cat.State(ui.radio.r))
        assert ui.main_freq() == 7060100
    ui.pending_until = 0                     # turning stopped: the radio's own value counts again
    ui.radio.r["SM0"] = "111"
    ui.set_state(cat.State(ui.radio.r))
    assert ui.main_freq() == 7060060


def test_crossing_the_centre_does_not_jump(ui):
    QTest.mousePress(ui, Qt.MouseButton.LeftButton, pos=pt(1216 - 60, 263))
    for x in range(-60, 61, 4):
        QTest.mouseMove(ui, pt(1216 + x, 263))
        ui.app.processEvents()
    QTest.mouseRelease(ui, Qt.MouseButton.LeftButton, pos=pt(1276, 263))
    assert abs(ui.main_freq() - 7060000) <= 60


def test_dial_follows_hand_exactly_and_glides_otherwise(ui):
    drag(ui, 1216, 262, 110, 90)
    assert abs(ui.dial.angle - 90) < 1
    ui.dial.angle = ui.dial.goal = 0
    ui.turn_dial(10)
    assert ui.dial.angle == 0 and ui.dial.goal == pytest.approx(18)
    QTest.qWait(500)
    assert ui.dial.angle == pytest.approx(18, abs=0.1)


def test_tuning_does_not_redraw_the_keys(ui):
    ui.grab()
    key = ui.side["key"]
    ui.turn_dial(5)
    ui.grab()
    assert ui.side["key"] == key


def test_dial_wheel_fine_fast_and_lock(ui):
    wheel(ui, 1216, 262, 1)
    assert ui.sent == ["FA007060020"]
    click(ui, 1217, 446)
    wheel(ui, 1216, 262, 1)
    click(ui, 1217, 446)
    wheel(ui, 1216, 262, -1)
    assert ui.sent[1:] == ["FN1", "FA007060021", "FN2", "FA007059900"]
    click(ui, 1123, 446)                     # LOCK, beside the dial
    n = len(ui.sent)
    wheel(ui, 1216, 262, 1)
    assert len(ui.sent) == n


def test_touchpad_small_steps_add_up(ui):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QWheelEvent
    p = QPointF(pt(1216, 262))
    for _ in range(8):
        ui.wheelEvent(QWheelEvent(p, p, QPoint(), QPoint(0, 15), Qt.MouseButton.NoButton,
                                  Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    assert ui.sent == ["FA007060020"]


def test_dnr_press_scroll_and_hold(ui):
    click(ui, 990, 35)
    wheel(ui, 990, 35, 1)
    assert ui.sent == ["NR01", "RL006"]
    hold(ui, 990, 35)
    assert ui.popup[0] == "DNR LEVEL" and ui.sent == ["NR01", "RL006"]


def test_mode_key(ui):
    click(ui, 870, 35)
    assert ui.popup[0] == "MODE"


def test_func_knob(ui):
    wheel(ui, 871, 136, 2)
    assert ui.sent == ["SS04+01.0"]
    click(ui, 871, 136)
    assert ui.popup[0] == "FUNCTION"
    ui.popup[2][4][2]()                     # DIMMER
    ui.grab()
    wheel(ui, 871, 136, -1)
    assert ui.sent[1:] == ["SF05", "DA00101410"]


def names(ui):
    ui.pop_func()
    ui.grab()
    return {i[0]: i for i in ui.popup[2] if i}


def test_func_screen_has_everything_the_radio_shows(ui):
    ui.pop_func()
    ui.grab()
    assert [i[0] if i else None for i in ui.popup[2]] == [
        "LEVEL", "PEAK", "MARKER", "CONTRAST", "DIMMER", "M-GROUP", None,
        "MIC GAIN", "MIC EQ", "PROC LEVEL", "AMC LEVEL", "VOX GAIN", "VOX DELAY", "ANTI VOX",
        "RF POWER", "MONI LEVEL", "KEYER", "BK-IN", "CW SPEED", "CW PITCH", "BK-DELAY",
        "MESSAGE", "RECORD", "PLAY", "TXW", None, "AESS", "AESS-CF"]
    v = names(ui)
    assert (v["RF POWER"][3], v["VOX DELAY"][3], v["CW SPEED"][3], v["PROC LEVEL"][3], v["AESS-CF"][3]) == \
        ("100 W", "500 ms", "20 wpm", "OFF", "700 Hz")


@pytest.mark.parametrize("name,n,want", [
    ("MIC GAIN", 2, ["SF07", "MG052"]), ("AMC LEVEL", -1, ["SF09", "AO099"]), ("VOX GAIN", 1, ["SF0A", "VG051"]),
    ("VOX DELAY", 1, ["SF0B", "VD09"]), ("ANTI VOX", 1, ["SF0C", "AV051"]), ("RF POWER", -5, ["SF0D", "PC095"]),
    ("CW SPEED", 1, ["SF0F", "KS021"]), ("CW PITCH", 1, ["SF0G", "KP41"]), ("BK-DELAY", -1, ["SF0H", "SD03"]),
    ("PROC LEVEL", 3, ["SF08", "PL003"]), ("MONI LEVEL", 1, ["SF0E", "ML0001"]),
    ("AESS", 3, ["AS1065"]), ("AESS-CF", 1, ["AS2002"])])
def test_every_knob_function(ui, name, n, want):
    names(ui)[name][2]()
    assert ui.popup is None
    ui.grab()
    wheel(ui, 871, 136, n)
    assert ui.sent == want


def test_switched_levels_turn_off_at_the_bottom(ui):
    refresh(ui, SF0="8", PR0="1", PL="002")
    wheel(ui, 871, 136, -1)
    wheel(ui, 871, 136, -1)
    assert ui.sent == ["PL001", "PR00"] and ui.func_value("8")[0] == "OFF"


def test_func_switches_stay_on_the_screen(ui):
    names(ui)["TXW"][2]()
    assert ui.sent == [] and "SPLIT" in ui.note
    refresh(ui, ST="1")
    for n in ("MARKER", "MIC EQ", "KEYER", "BK-IN", "TXW", "RECORD"):
        names(ui)[n][2]()
        assert ui.popup[0] == "FUNCTION"
    assert ui.sent == ["SS0200000", "PR11", "KR1", "BI1", "TS1", "LM11"]
    names(ui)["RECORD"][2]()
    assert ui.sent[-1] == "LM10"


def test_unavailable_function_sends_nothing(ui):
    del ui.radio.r["MG"]                     # as in CW
    refresh(ui, SF0="7")
    wheel(ui, 871, 136, 1)
    names(ui)["PLAY"][2]()
    assert ui.sent == []


def test_aess_gives_way_when_the_radio_picks_a_function(ui):
    names(ui)["AESS"][2]()
    ui.grab()
    assert ui.func_sel() == "a"
    refresh(ui, SF0="D")
    assert ui.func_sel() == "D"


def test_memory_group(ui):
    refresh(ui, SF0="6")
    wheel(ui, 871, 136, 1)
    assert ui.sent == [] and "V/M" in ui.note
    ui.send("VM")
    ui.grab()
    wheel(ui, 871, 136, 1)                   # these groups are empty in the simulator: keep going
    wheel(ui, 871, 136, 1)
    assert ui.sent == ["VM", "MC020", "MC040"]


def test_cw_messages(ui):
    refresh(ui, MD0="3")
    names(ui)["MESSAGE"][2]()
    ui.grab()
    assert ui.popup[2][0][3] == "CQ CQ CQ DE FT710 K" and ui.popup[2][2][3] == "(empty)"
    click(ui, 44, 177)
    assert ui.sent == ["KY01"] and ui.radio.r["TX"] == "0"       # BK-IN off: sidetone only
    click(ui, 400, 446)                      # BK-IN on
    click(ui, 44, 279)                       # empty memory
    click(ui, 44, 381)                       # number 5 is a paddle memory
    assert ui.sent[1:] == ["BI1", "KY15"] and ui.radio.r["TX"] == "2"
    click(ui, 115, 446)                      # STOP
    assert ui.sent[3:] == ["KY00", "KY10"] and ui.radio.r["TX"] == "0"


def test_voice_messages_and_closing_stops_them(ui):
    ui.pop_message()
    ui.grab()
    click(ui, 44, 228)
    ui.close()
    assert ui.sent == ["PB02", "PB00"]


def test_no_message_without_known_break_in_or_in_data_modes(ui):
    refresh(ui, MD0="C")
    ui.pop_message()
    ui.popup[2][0][2]()
    del ui.radio.r["BI"]
    refresh(ui, MD0="3")
    ui.pop_message()
    ui.popup[2][0][2]()
    assert ui.sent == []


def flick(w, deg_per_step=9):
    c, rad = (1216, 262), 110
    def at(a):
        return pt(c[0] + rad * math.cos(math.radians(a)), c[1] + rad * math.sin(math.radians(a)))
    QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=at(0))
    for i in range(1, 13):
        QTest.mouseMove(w, at(i * deg_per_step))
        QTest.qWait(10)
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=at(12 * deg_per_step))
    return w.main_freq()


def test_flywheel_coasts_and_a_click_stops_it(ui):
    f = flick(ui)
    QTest.qWait(200)
    assert ui.main_freq() == f               # off: stays where it was let go
    click(ui, 1310, 446)
    f = flick(ui)
    QTest.qWait(250)
    g = ui.main_freq()
    assert ui.spin > 0 and g > f + 200
    click(ui, 1216, 262)
    g = ui.main_freq()
    QTest.qWait(200)
    assert ui.main_freq() == g and not ui.spin
    flick(ui)
    QTest.qWait(3200)
    assert not ui.spin and not ui.spin_timer.isActive()     # comes to rest by itself


def test_flywheel_ignores_a_careful_stop_and_lock(ui):
    ui.fly = True
    f = flick(ui, 0.5)
    QTest.qWait(150)
    assert ui.main_freq() == f
    flick(ui)
    refresh(ui, LK="1")
    n = len(ui.sent)
    QTest.qWait(150)
    assert len(ui.sent) == n and not ui.spin


@pytest.mark.parametrize("sel,n,want", [
    ("0", 1, ["FA007065000"]), ("1", -2, ["IS00-0040"]), ("2", -1, ["SH0018"]),
    ("3", 1, ["BP00001", "BP01151"]), ("4", 1, ["CO000001", "CO011020"]), ("5", 1, ["CO020001", "CO030026"])])
def test_dsp_knob(ui, sel, n, want):
    ui.radio.r["SF1"] = sel if sel != "0" else "2"
    ui.set_state(cat.State(ui.radio.r))
    ui.grab()
    if sel == "0":
        click(ui, 854, 340)                  # STEP key
    wheel(ui, 871, 264, n)
    assert ui.sent == want


def test_dsp_keys_select_then_toggle(ui):
    click(ui, 854, 382)                      # NOTCH
    click(ui, 854, 382)
    click(ui, 854, 382)
    click(ui, 1016, 382)                     # APF is CW only
    assert ui.sent == ["SF13", "BP00001", "BP00000"] and "CW" in ui.note


def test_dsp_reset_needs_hold(ui):
    click(ui, 990, 480)
    assert ui.sent == []
    hold(ui, 990, 480)
    assert ui.sent == ["IS00+0000", "SH0000", "BP00000", "CO000000", "CO020000"]


def test_step_lands_on_5khz(ui):
    ui.radio.r.update(FA="007061230")
    ui.set_state(cat.State(ui.radio.r))
    ui.grab()
    click(ui, 854, 340)
    wheel(ui, 871, 264, 1)
    wheel(ui, 871, 264, -1)
    assert ui.sent == ["FA007065000", "FA007060000"]


def test_dsp_knob_press_cycles_and_radio_can_take_over(ui):
    for _ in range(4):
        click(ui, 871, 264)                  # SHIFT > WIDTH > NOTCH > CONTOUR > STEP
    assert ui.sent == ["SF12", "SF13", "SF14"] and ui.dsp_sel() == 0
    ui.radio.r["SF1"] = "3"                  # picked on the real radio
    ui.lead = {k: (v, 0) for k, (v, _) in ui.lead.items()}       # a second after our own last press
    ui.set_state(cat.State(ui.radio.r))
    assert ui.dsp_sel() == 3


def test_side_controls_are_blocked_behind_popup(ui):
    click(ui, 870, 35)
    click(ui, 1216, 150)
    assert ui.popup is None and ui.sent == []


def test_all_meters_draw_in_transmit(ui):
    ui.radio.r["TX"] = "2"                   # mic PTT on the radio itself
    ui.set_state(cat.State(ui.radio.r))
    ui.grab()
    assert [g[0] for g in ui.GAUGES] == ["S", "PO", "ALC", "COMP", "ID", "VDD"]
    assert [v[1] for v in ui.gauge_values()] == ["--", "100 W", "27 %", "5 dB", "0.0 A", "13.8 V"]


def test_steps_match_manual():
    assert [controls.dial_step("2", f) for f in "012"] == [20, 1, 100]
    assert [controls.dial_step("C", f) for f in "012"] == [10, 1, 100]
    assert [controls.dial_step("4", f) for f in "012"] == [100, 10, 1000]


@pytest.mark.parametrize("c", ["PR02", "PR12", "PL000", "SF10", "SF00", "SF0I", "PC101", "PC004", "KY06", "KY20", "PB06", "VX1", "PS0", "EX0202060", "KM1X", "LM01", "AC002", "VD34", "DA00212020", "RL016", "RL000", "KP76", "IS00+1220", "CO030051"])
def test_new_limits(c):
    with pytest.raises(cat.CatError):
        cat.check_set(c)


def test_side_picture_follows_state(ui):
    a = ui.side["pm"].toImage()
    ui.radio.r["SM0"] = "200"
    ui.set_state(cat.State(ui.radio.r))
    ui.grab()
    assert ui.side["pm"].toImage() == a      # the needle alone does not redraw it
    ui.radio.r["NR0"] = "1"
    ui.set_state(cat.State(ui.radio.r))
    ui.grab()
    assert ui.side["pm"].toImage() != a


def refresh(ui, **kw):
    ui.radio.r.update(kw)
    ui.set_state(cat.State(ui.radio.r))
    ui.grab()


def test_split_and_clar_keys(ui):
    click(ui, 1423, 43)
    for _ in range(4):
        click(ui, 1519, 43)
    assert ui.sent == ["ST1", "CF00010000", "CF00001000", "CF00011000", "CF00000000"]


def test_clar_takes_over_the_dial(ui):
    click(ui, 1519, 43)
    wheel(ui, 1216, 262, 2)
    wheel(ui, 1216, 262, -5)
    assert ui.sent[1:] == ["CF001+0040", "CF001-0060"] and ui.main_freq() == 7060000
    hold(ui, 1519, 43)
    assert ui.sent[3:] == ["CF001+0000"] and ui.st["CF001"] == "+0000"
    refresh(ui, LK="1")
    wheel(ui, 1216, 262, 1)
    assert len(ui.sent) == 4


def test_zin_spot_is_cw_only_and_tone_stops_on_release(ui):
    click(ui, 1423, 109)
    hold(ui, 1423, 109)
    assert ui.sent == []
    refresh(ui, MD0="3")
    click(ui, 1423, 109)
    hold(ui, 1423, 109)
    assert ui.sent == ["ZI0", "CS1", "CS0"]


def test_spot_tone_stops_when_the_window_closes(ui):
    refresh(ui, MD0="3")
    ui.spot_on()
    ui.close()
    assert ui.sent == ["CS1", "CS0"]


def test_qmb_press_recalls_hold_stores(ui):
    hold(ui, 1519, 109)
    ui.tune(7100000)
    click(ui, 1519, 109)
    assert ui.sent == ["QI", "FA007100000", "QR"]
    assert ui.main_freq() == 7060000 and ui.memory()[0] == "3"
    click(ui, 1423, 175)                     # V/M goes back to the VFO
    assert ui.main_freq() == 7100000 and ui.memory()[0] == "0"


def test_memory_mode_step_knob_and_copy(ui):
    click(ui, 1423, 175)
    assert ui.memory() == ("1", "001") and ui.main_freq() == 14200000
    click(ui, 854, 340)                      # STEP is MCH now
    assert ui.dsp_name(0) == "MCH"
    wheel(ui, 871, 264, 1)
    wheel(ui, 871, 264, 1)
    wheel(ui, 871, 264, -1)
    assert ui.sent == ["VM", "CH0", "CH0", "CH1"] and ui.memory()[1] == "002"
    click(ui, 1519, 175)
    hold(ui, 1519, 175)
    assert ui.sent[4:] == ["MA", "MB"]


def slide(w, x0, x1, y):
    QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=pt(x0, y))
    for i in range(1, 21):
        QTest.mouseMove(w, pt(x0 + (x1 - x0) * i / 20, y))
        w.app.processEvents()
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=pt(x1, y))
    w.grab()


def test_af_slider_drags_and_never_jumps(ui):
    x = 1394 + 43 / 255 * 154
    slide(ui, x, x + 77, 460)
    assert abs(int(ui.radio.r["AG0"]) - 171) <= 2 and all(c.startswith("AG0") for c in ui.sent)
    slide(ui, 1500, 1200, 460)
    assert ui.radio.r["AG0"] == "000"
    ui.sent.clear()
    click(ui, 1545, 460)                     # far from the thumb: 5 %, not full volume
    assert ui.sent == ["AG0013"]


def test_rf_sql_slider_switch(ui):
    slide(ui, 1548, 1471, 310)
    assert abs(int(ui.radio.r["RG0"]) - 128) <= 2
    click(ui, 1519, 247)
    ui.sent.clear()
    wheel(ui, 1471, 310, 3)
    slide(ui, 1394 + 6 / 100 * 154, 1600, 310)
    assert ui.sent[0] == "SQ0006" and ui.sent[-1] == "SQ0100"


def test_slider_is_not_pulled_back_by_old_readings(ui):
    ui._send = lambda c: None                # slow radio
    ui.gain("AG0", 50, 255)
    ui.set_state(cat.State(ui.radio.r))
    assert ui.st["AG0"] == "093"
    ui.lead["AG0"] = ("093", 0)              # a second later the radio's value counts again
    ui.set_state(cat.State(ui.radio.r))
    assert ui.st["AG0"] == "043"


def test_switching_off_shows_at_once_after_a_level_change(ui):
    refresh(ui, SF1="3")
    wheel(ui, 871, 264, 1)                   # NOTCH turns on
    click(ui, 854, 382)                      # and off again
    assert ui.sent[-1] == "BP00000" and ui.st["BP00"] == "000"


@pytest.mark.parametrize("c", ["TX1", "MX1", "MW001", "AM", "BM", "CF00020000", "CF0000100", "CF001+10000", "CH2", "ZI1", "CS2"])
def test_new_keys_allow_nothing_else(c):
    with pytest.raises(cat.CatError):
        cat.check_set(c)


def test_channel_names():
    assert [controls.Controls.channel_name(c) for c in ("001", "501", "P1L")] == ["M-01", "5-01", "P1L"]


def test_a_pick_counts_at_once_on_a_slow_radio(ui):
    """Turning right after picking must never change the function picked before."""
    slow = []
    ui._send = slow.append                   # nothing takes effect on the radio yet
    names(ui)["RF POWER"][2]()
    ui.set_state(cat.State(ui.radio.r))      # an old answer still arrives
    ui.turn_func(-1)
    ui.pick_dsp(3)
    ui.set_state(cat.State(ui.radio.r))
    ui.turn_dsp(1)
    assert slow == ["SF0D", "PC099", "SF13", "BP00001", "BP01151"]

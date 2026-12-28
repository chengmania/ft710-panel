import time

import pytest

from ft710panel import cat, frame, sim
from ft710panel.scope import ScopeReader


def wait(cond, secs=5):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.mark.parametrize("c", ["TX1", "TX2", "TX0", "MX1", "AC001", "AC003", "KY21", "PB11", "VX1", "PS0", "PC101",
                               "EX0402021", "FA014250000;TX1", "FA999999999", "FA00000001", "FT1", "", "SS0590000X"])
def test_unsafe_commands_are_refused(c):
    with pytest.raises(cat.CatError):
        cat.check_set(c)


@pytest.mark.parametrize("c", ["FA014250000", "MD02", "BS05", "PA01", "RA03", "GT04", "SS04-05.5", "SS0590000",
                               "SS06A0000", "SV", "SH0019", "AG0043", "SQ0100"])
def test_receive_commands_are_allowed(c):
    assert cat.check_set(c) == c


def test_link_polls_sets_and_coalesces():
    radio, states, status = sim.SimRadio(), [], []
    link = cat.CatLink(lambda: sim.SimPort(radio), states.append, lambda *a: status.append(a), period=0.001)
    link.start()
    assert wait(lambda: states) and status[0] == (True, "")
    for f in range(7100000, 7100500, 10):
        link.send(f"FA{f:09d}")
    assert wait(lambda: states[-1]["FA"] == "007100490")
    link.send("MD02")
    link.send("RA02")
    assert wait(lambda: states[-1]["MD0"] == "2" and states[-1]["RA0"] == "2")
    link.stop()
    assert not link.is_alive()
    assert not any(c.startswith(("TX1", "MX", "AC0")) for c in radio.log)


def test_link_reports_and_recovers(monkeypatch):
    radio, status, n = sim.SimRadio(), [], []

    def opener():
        n.append(1)
        if len(n) == 1:
            raise OSError("no such port")
        return sim.SimPort(radio)
    link = cat.CatLink(opener, lambda s: None, lambda *a: status.append(a))
    monkeypatch.setattr(link.stop_flag, "wait", lambda t=None: time.sleep(0.001))
    link.start()
    assert wait(lambda: (True, "") in status)
    link.stop()
    assert status[0] == (False, "no such port")


def test_dead_radio_is_reported():
    class Dead(sim.SimPort):
        def read_until(self, _):
            return b""
    status = []
    link = cat.CatLink(lambda: Dead(sim.SimRadio()), lambda s: None, lambda *a: status.append(a))
    link.start()
    assert wait(lambda: status)
    link.stop()
    assert status[0][0] is False


def test_scope_reader():
    radio, frames, status = sim.SimRadio(), [], []
    rd = ScopeReader(lambda: sim.SimScope(radio, 0), frames.append, lambda *a: status.append(a))
    rd.start()
    assert wait(lambda: len(frames) > 5)
    rd.stop()
    f = frames[-1]
    assert (f.freq_a, f.freq_b, f.span, f.mode) == (7060000, 7015000, 200000, "1")
    assert status == [(True, "")]


def test_scope_reader_reopens_when_alignment_is_lost():
    radio, frames, status, opened = sim.SimRadio(), [], [], []

    class Slips(sim.SimScope):
        def __init__(self, bad_after):
            super().__init__(radio, 0)
            self.left = bad_after

        def read(self, n=2048):
            self.left -= 1
            d = super().read(n)
            return d if self.left > 0 else bytes(b >> 1 for b in d)

    def opener():
        opened.append(1)
        return Slips(10 if len(opened) == 1 else 10**9)
    rd = ScopeReader(opener, frames.append, lambda *a: status.append(a))
    rd.start()
    assert wait(lambda: len(opened) == 2 and len(frames) > 10)
    rd.stop()
    assert all(ok for ok, _ in status)          # recovered without an error on screen


def test_mode_tables_agree():
    assert set(frame.MODES) == set(cat.MODE_NAMES)
    assert cat.bandwidth("1", 19) == 2900 and cat.bandwidth("C", 19) == 3200 and cat.bandwidth("5", 0) == 9000


def test_tuning_reaches_the_radio_quickly():
    """While the dial turns, the radio gets many updates a second and ends on the last one."""
    radio, states = sim.SimRadio(), []
    link = cat.CatLink(lambda: sim.SimPort(radio), states.append, lambda *a: None)
    link.start()
    assert wait(lambda: states)
    for i in range(100):
        link.send(f"FA{7100000 + i * 20:09d}")
        time.sleep(0.01)
    assert wait(lambda: radio.r["FA"] == "007101980", 1)
    n = sum(c.startswith("FA0") for c in radio.log)
    link.stop()
    assert n >= 20


def test_every_channel_step_reaches_the_radio():
    radio, states = sim.SimRadio(), []
    link = cat.CatLink(lambda: sim.SimPort(radio), states.append, lambda *a: None)
    link.start()
    assert wait(lambda: states)
    for c in ("VM", "CH0", "CH0", "CF00010000", "CF001+0120"):
        link.send(c)
    assert wait(lambda: states[-1].get("IF", "")[:3] == "003", 2)
    assert wait(lambda: states[-1].get("CF001") == "+0120" and states[-1]["CF000"] == "10000", 2)
    link.send("CS0")
    link.stop()
    assert radio.log[-1] == "CS0"            # commands still waiting are delivered on closing


def test_no_stale_commands_after_a_reconnect():
    """A message key pressed while the link was down must not be sent later."""
    radio, up = sim.SimRadio(), []
    link = cat.CatLink(lambda: sim.SimPort(radio), lambda s: None, lambda ok, m: up.append(ok))
    link.send("KY01")
    link.start()
    assert wait(lambda: up)
    time.sleep(0.2)
    link.stop()
    assert "KY01" not in radio.log


def test_empty_message_memory_is_not_a_timeout():
    class Port:
        def reset_input_buffer(self): pass
        def write(self, d): pass
        def read_until(self, _): return b"KM;"
    link = cat.CatLink(None, None, None)
    assert link.query(Port(), "KM3") and link.state["KM3"] == "" and link.misses == 0

import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import xmlrpc.client

import pytest

from ft710panel import cat, share, sim
from test_cat import wait


@pytest.fixture
def rig():
    """A simulated radio with its link running, and both servers on free ports."""
    radio = sim.SimRadio()
    link = cat.CatLink(lambda: sim.SimPort(radio), lambda s: None, lambda ok, m: None, period=0.01)
    link.start()
    assert wait(lambda: link.connected, 5)
    s = share.Share(link, free(), free())
    s.link, s.radio = link, radio
    s.ports = [x.server_address[1] for x in s.servers]
    s.x = xmlrpc.client.ServerProxy(f"http://127.0.0.1:{s.ports[0]}")
    yield s
    s.stop()
    link.stop()


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ask(rig, *lines):
    with socket.create_connection(("127.0.0.1", rig.ports[1]), 3) as s:
        s.sendall(("\n".join(lines) + "\nq\n").encode())
        out = b""
        while d := s.recv(65536):
            out += d
    assert out.endswith(b"RPRT 0\n")
    return out.decode()[:-7].splitlines()


def test_only_this_computer_can_connect(rig):
    assert all(s.server_address[0] == "127.0.0.1" for s in rig.servers)


def test_flrig_reads(rig):
    x = rig.x
    assert x.rig.get_xcvr() == "FT-710" and x.rig.get_vfo() == "7060000" and x.rig.get_vfoB() == "7015000"
    assert x.rig.get_mode() == "LSB" and x.rig.get_sideband() == "L" and x.rig.get_AB() == "A"
    assert "DATA-U" in x.rig.get_modes() and x.rig.get_bws()[0][:3] == ["Bandwidth", "300", "400"]
    assert x.rig.get_bw() == ["2900", ""] and x.rig.get_ptt() == 0
    assert "rig.set_vfo" in x.system.listMethods()


def test_flrig_sets_and_reads_back_at_once(rig):
    x = rig.x
    x.rig.set_vfo(14070123.0)
    x.rig.set_mode("DATA-U")
    x.rig.set_bandwidth(2950)
    assert x.rig.get_vfo() == "14070123" and x.rig.get_mode() == "DATA-U" and x.rig.get_bw()[0] == "3000"
    assert wait(lambda: rig.radio.r["FA"] == "014070123" and rig.radio.r["MD0"] == "C", 3)
    assert wait(lambda: rig.link.state["SH0"][-2:] == "18", 3)
    x.rig.set_vfoB(7100000.0)
    assert wait(lambda: rig.radio.r["FB"] == "007100000", 3)


@pytest.mark.parametrize("call", [("rig.tune",),
                                  ("rig.cwio_text", "TEST"), ("rig.fskio_text", "TEST"), ("rig.cat_string", "TX1;"),
                                  ("rig.set_vfo", 99e6), ("rig.set_vfo", -1.0), ("rig.set_mode", "WFM"), ("rig.set_vfo",)])
def test_flrig_refuses(rig, call):
    before = dict(rig.radio.r)
    with pytest.raises(xmlrpc.client.Fault):
        getattr(rig.x, call[0])(*call[1:])
    time.sleep(0.1)
    assert rig.radio.r["TX"] == "0" and rig.radio.r["FA"] == before["FA"]
    assert rig.x.rig.get_vfo() == "7060000"


def test_hamlib(rig):
    assert ask(rig, "f", "m", "v", "t", "\\chk_vfo") == ["7060000", "LSB", "2900", "VFOA", "0", "0"]
    assert ask(rig, "F 14070000.000000", "f", "M PKTUSB 3000", "m") == ["RPRT 0", "14070000", "RPRT 0", "PKTUSB", "3000"]
    assert ask(rig, "S 1 VFOB", "s", "I 14076000", "i") == ["RPRT 0", "1", "VFOB", "RPRT 0", "14076000"]
    assert wait(lambda: rig.radio.r["FB"] == "014076000" and rig.radio.r["ST"] == "1", 3)
    assert ask(rig, "+f") == ["get_freq:", "Frequency: 14070000", "RPRT 0"]
    assert ask(rig, "\\dump_state")[-1] == "done"


def test_hamlib_refuses(rig):
    assert ask(rig, "F 99000000", "F x", "F", "M WFM 0", "w TX1;", "b TEST", "\\send_morse TEST", "G TUNE") == \
        ["RPRT -1"] * 4 + ["RPRT -4"] * 4
    assert rig.radio.r["TX"] == "0" and ask(rig, "f") == ["7060000"]


def test_web_pages_cannot_control_the_radio(rig):
    body = xmlrpc.client.dumps((14000000.0,), "rig.set_vfo").encode()
    url = f"http://127.0.0.1:{rig.ports[0]}/"
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(urllib.request.Request(url, body, {"Origin": "http://example.com"}))
    assert e.value.code == 403
    with socket.create_connection(("127.0.0.1", rig.ports[1]), 3) as s:
        s.sendall(b"POST / HTTP/1.1\r\nHost: x\r\n\r\nF 14000000\n")
        try:
            assert s.recv(100) == b""
        except ConnectionResetError:
            pass
    assert rig.x.rig.get_vfo() == "7060000"


def test_radio_off(rig):
    rig.link.connected = False
    with pytest.raises(xmlrpc.client.ProtocolError):
        rig.x.rig.get_vfo()
    assert ask(rig, "f", "F 14000000") == ["RPRT -6", "RPRT -6"]
    rig.link.connected = True
    assert rig.x.rig.get_vfo() == "7060000"


def test_port_in_use_is_reported(rig):
    s = share.Share(rig.link, rig.ports[0], 0)
    assert s.servers == [] and "in use" in s.status


def test_several_programs_at_once(rig):
    bad = []

    def work():
        x = xmlrpc.client.ServerProxy(f"http://127.0.0.1:{rig.ports[0]}")
        for _ in range(30):
            if x.rig.get_vfo() != "7060000" or ask(rig, "f") != ["7060000"]:
                bad.append(1)
    t = [threading.Thread(target=work) for _ in range(4)]
    [i.start() for i in t]
    [i.join(20) for i in t]
    assert not bad and not any(i.is_alive() for i in t)


@pytest.mark.skipif(not shutil.which("rigctl"), reason="Hamlib is not installed")
@pytest.mark.parametrize("model", ["2", "4"])          # Hamlib's rigctld client and its flrig client
def test_with_the_real_hamlib(rig, model):
    lines = "F 21070000\nf\nM PKTUSB 3000\nm\nt\nT 1\nt\n" + ("M USB 0\nm\n" if model == "2" else "")
    p = subprocess.run(["rigctl", "-m", model, "-r", f"127.0.0.1:{rig.ports[model == '2' and 1 or 0]}", "-"],
                       input=lines, capture_output=True, text=True, timeout=25)
    assert "21070000" in p.stdout and "PKTUSB\n3000" in p.stdout
    assert wait(lambda: rig.radio.r["FA"] == "021070000", 3)
    assert p.stdout.count("t 0") == 1 and "t 1" in p.stdout and rig.radio.r["TX"] == "1"
    rig.link.stop()                              # closing the program ends the transmission
    assert rig.radio.r["TX"] == "0"


@pytest.mark.parametrize("name", ["set_ptt", "set_ptt_fast", "set_verify_ptt"])
def test_flrig_clients_key_the_radio(rig, name):
    for on in (1, 0, 1, 0):
        t = time.time()
        getattr(rig.x.rig, name)(on)
        assert time.time() - t < 0.4
        assert rig.radio.r["TX"] == str(on)      # the radio has it when the call returns
        for _ in range(8):                       # fldigi drops out of transmit if this ever wavers
            assert rig.x.rig.get_ptt() == on
            time.sleep(0.02)


def test_transmission_lasts_until_the_client_ends_it(rig):
    rig.x.rig.set_ptt(1)
    time.sleep(3)
    assert rig.radio.r["TX"] == "1" and rig.x.rig.get_ptt() == 1
    assert ask(rig, "t", "T 0", "t", "T 1", "t", "T 0") == ["1", "RPRT 0", "0", "RPRT 0", "1", "RPRT 0"]
    assert rig.radio.r["TX"] == "0"


def test_a_broken_link_does_not_leave_the_radio_transmitting(rig):
    rig.x.rig.set_ptt(1)
    rig.link.misses = 6
    real = rig.link.query
    rig.link.query = lambda p, c: (_ for _ in ()).throw(cat.CatError("unplugged"))
    assert wait(lambda: not rig.link.connected, 3)
    rig.link.query = real
    assert wait(lambda: rig.link.connected and rig.radio.r["TX"] == "0", 5)


def test_the_panel_itself_cannot_send_tx():
    with pytest.raises(cat.CatError):
        cat.check_set("TX1")

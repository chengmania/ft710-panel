"""CAT link to the FT-710: polling, parsing and a guarded set path.

SPDX-License-Identifier: GPL-3.0-or-later
"""
import glob
import sys
import queue
import re
import threading
import time

BAUD = 38400
MODE_NAMES = {"1": "LSB", "2": "USB", "3": "CW-U", "4": "FM", "5": "AM", "6": "RTTY-L", "7": "CW-L",
              "8": "DATA-L", "9": "RTTY-U", "A": "DATA-FM", "B": "FM-N", "C": "DATA-U", "D": "AM-N",
              "E": "PSK", "F": "D-FM-N"}
_SSB = (0, 300, 400, 600, 850, 1100, 1200, 1500, 1650, 1800, 1950, 2100, 2250, 2400, 2450, 2500,
        2600, 2700, 2800, 2900, 3000, 3200, 3500, 4000)
_CW = (0, 50, 100, 150, 200, 250, 300, 350, 400, 450, 500, 600, 800, 1200, 1400, 1700, 2000,
       2400, 3000, 3200, 3500, 4000)

FAST = ("FA", "FB", "SM0", "TX")
SLOW = ("MD0", "MD1", "VS", "RI0", "SS05", "SS06", "SS00", "SS04", "SS07", "PA0", "RA0", "BC0", "GT0",
        "SH0", "IS0", "NB0", "NR0", "BP00", "BP01", "CO00", "CO01", "PR0", "KR", "ML0", "BI", "AC",
        "CT0", "OS0", "ST", "FT", "LK", "MS", "AG0", "RG0", "SQ0", "CF000", "CF001", "IF", "OI",
        "FN", "NA0", "RL0", "SF0", "SF1", "SS01", "SS03", "DA", "KP", "CO02", "CO03", "RM7", "RM8", "CS",
        "SS02", "MG", "PR1", "PL", "AO", "VG", "VD", "AV", "PC", "ML1", "KS", "SD", "AS1", "AS2", "TS", "LM1", "PB0", "MC")
RARE = ("KM1", "KM2", "KM3", "KM4", "KM5",               # CW message texts, and TEXT or MESSAGE memory in use
        "EX010419", "EX010515",                            # PSK tone and RTTY mark frequency
        "EX020206", "EX020207", "EX020208", "EX020209", "EX020210")
TX_METERS = ("RM3", "RM4", "RM5", "RM6", "RM7", "RM8")   # COMP ALC PO SWR ID VDD

# Only these may be sent as "set" commands from the panel. No TX, MX, AC (tuner), VX, PS or menu (EX) commands.
# TX is sent only by CatLink.key(), for a program such as fldigi that keys the radio.
# KY and PB play a stored message: with BK-IN on, that transmits. They are sent only by a press on a
# message key. Everything else here changes settings and cannot transmit.
# ST (split) and CF (clarifier) only prepare a transmit frequency; CS is the CW spot tone in the speaker.
ALLOWED = re.compile(
    r"F[AB]\d{9}|MD[01][1-9A-F]|BS(0\d|1[01])|PA0[0-2]|RA0[0-3]|BC0[01]|GT0[0-4]|NB0[01]|NR0[01]|"
    r"SH00\d\d|SV|AB|BA|LK[01]|AG0[0-2]\d\d|RG0[0-2]\d\d|SQ0(0\d\d|100)|"
    r"SS00[0-5]0000|SS04[+-][0-3]\d\.[05]|SS05\d0000|SS06[0-9A]0000|SS07[0-2][0-2][0-5]\d\d|"
    r"SS01[0-4]0000|SS03[0-9A]0000|SF0[1-9A-H]|SF1[1-5]|FN[0-2]|NA0[01]|RL0(0[1-9]|1[0-5])|"
    r"IS00[+-](0\d\d0|1[01]\d0|1200)|BP0000[01]|BP01[0-3]\d\d|CO00000[01]|CO01[0-3]\d\d\d|"
    r"CO02000[01]|CO0300([0-4]\d|50)|DA00([01]\d|20){3}|KP([0-6]\d|7[0-5])|"
    r"ST[01]|CF000[01][01]000|CF001[+-]\d{4}|ZI0|CS[01]|Q[IR]|VM|M[AB]|CH[01]|"
    r"MC(0\d\d|5\d\d|P[1-9][LU])|SS02[01]0000|MG(0\d\d|100)|PR[01][01]|PL(00[1-9]|0[1-9]\d|100)|(AO|VG|AV)(0\d\d|100)|VD([0-2]\d|3[0-3])|"
    r"PC(00[5-9]|0[1-9]\d|100)|ML000[01]|ML1(0\d\d|100)|KR[01]|BI[01]|KS0(0[4-9]|[1-5]\d|60)|SD([0-2]\d|3[0-3])|"
    r"AS1(0\d\d|100)|AS200[12]|TS[01]|LM1[01]|KY[01][0-5]|PB0[0-5]")
PRESSES = ("AB", "BA", "SV", "QI", "QR", "VM", "MA", "MB", "CH", "ZI", "KY", "PB")      # every single one counts
RECALLS = ("SV", "QR", "VM", "MA", "MB", "CH", "MC")        # may change frequency, mode and memory channel


class CatError(Exception):
    pass


def check_set(cmd: str) -> str:
    if not ALLOWED.fullmatch(cmd):
        raise CatError(f"command not allowed: {cmd!r}")
    if cmd[:2] in ("FA", "FB") and not 30000 <= int(cmd[2:]) <= 75000000:
        raise CatError("frequency outside 0.03-75 MHz")
    return cmd


def bandwidth(mode: str, code: int) -> int:
    """Filter width in Hz (CAT manual table 3); 0 when the radio uses its default."""
    if mode in ("5", "4", "A", "D", "B", "F"):
        return {"5": 9000, "4": 16000, "A": 16000, "D": 6000, "B": 9000, "F": 9000}[mode]
    t = _SSB if mode in "12" else _CW
    return t[code] if 0 <= code < len(t) else 0


def find_port() -> str | None:
    """The FT-710's 'Enhanced' port is interface 0 of its CP2105."""
    if sys.platform == "win32":
        from serial.tools.list_ports import comports
        hits = sorted(p.device for p in comports() if (p.vid, p.pid) == (0x10C4, 0xEA70) and "Enhanced" in (p.description or ""))
    else:
        hits = sorted(glob.glob("/dev/serial/by-id/*CP2105*-if00-port0"))
    return hits[0] if hits else None


def open_port(path: str):
    import serial
    s = serial.Serial(None, BAUD, timeout=0.3, write_timeout=1, exclusive=True)
    s.dtr = False
    s.port = path
    s.open()
    return s


class State(dict):
    """Latest answer per read command: state['MD0'] == '2'."""

    def num(self, key, default=0):
        try:
            return int(self.get(key, ""))
        except ValueError:
            return default

    @property
    def main_is_b(self):
        return self.get("VS") == "1"


class CatLink(threading.Thread):
    """Owns the serial port. Callbacks run on this thread."""

    def __init__(self, opener, on_state, on_status, period=0.05):
        super().__init__(daemon=True, name="cat")
        self.opener, self.on_state, self.on_status = opener, on_state, on_status
        self.period = period
        self.state = State()
        self.sets: queue.Queue = queue.Queue()
        self.stop_flag = threading.Event()
        self.wake = threading.Event()       # a set command is waiting
        self.misses = 0
        self.connected = False              # the state is current
        self.keyed = False                  # another program is transmitting through us

    def send(self, cmd: str):
        """Queue a set command. Raises CatError if it is not on the safe list."""
        self.sets.put(check_set(cmd))
        self.wake.set()

    def key(self, on: bool):
        """Transmit or receive, for another program. Returns once the radio has been told."""
        if not self.connected:
            raise CatError("the radio is not connected")
        self.keyed = on
        told = threading.Event()
        self.sets.put(("TX1" if on else "TX0", told))
        self.wake.set()
        if not told.wait(2):
            raise CatError("the radio did not take the command")

    def query(self, port, cmd: str) -> bool:
        port.reset_input_buffer()
        port.write(cmd.encode() + b";")
        for _ in range(3):                      # skip unsolicited answers
            ans = port.read_until(b";").decode("latin1")
            if not ans.endswith(";"):
                break
            if ans.startswith(cmd):
                self.state[cmd] = ans[len(cmd):-1]
                self.misses = 0
                return True
            if len(cmd) > 2 and ans == cmd[:2] + ";":
                self.state[cmd] = ""            # an empty message memory answers without its number
                self.misses = 0
                return True
            if ans == "?;":
                self.state.pop(cmd, None)       # not available in this mode
                self.misses = 0
                return False
        self.misses += 1
        if self.misses >= 6:
            raise CatError("the radio stopped answering")
        return False

    def _drain(self, port):
        last, told = {}, []
        while True:
            try:
                c = self.sets.get_nowait()
            except queue.Empty:
                break
            if isinstance(c, tuple):
                told.append(c[1])
                c = c[0]
            # keep only the newest of repeated tuning / level changes
            key = c[:5] if c[:2] == "CF" else c[:4] if c[:2] in ("SS", "BP", "CO") else c[:3] if c[:2] in ("AG", "RG", "SQ", "SF", "ML", "PR", "AS") else c[:2]
            if c[:2] in PRESSES:
                key = object()
            last.pop(key, None)
            last[key] = c
        for c in last.values():
            port.write(c.encode() + b";")
            time.sleep(0.02)
        for t in told:
            t.set()
        return list(last.values())

    def run(self):
        while not self.stop_flag.is_set():
            port = None
            try:
                port = self.opener()
                self.misses = 0
                if not self.query(port, "ID") or self.state["ID"] != "0800":
                    raise CatError("no FT-710 answering on this port")
                while not self.sets.empty():    # never deliver stale commands after a break
                    self.sets.get_nowait()
                if self.keyed:                  # the link broke during a transmission
                    self.keyed = False
                    port.write(b"TX0;")
                for c in FAST + SLOW + RARE:
                    self.query(port, c)
                self.connected = True
                self.on_status(True, "")
                i = j = 0
                while not self.stop_flag.is_set():
                    self.wake.clear()
                    done = self._drain(port)
                    if done:                    # show the change at once, then refresh the rest
                        hit = [k for k in FAST + SLOW if any(c.startswith(k) for c in done)]
                        recall = any(c[:2] in RECALLS for c in done)
                        for c in FAST + ("IF", "OI", "MD0", "MD1", "VS") if recall else hit or FAST:
                            self.query(port, c)
                        self.on_state(State(self.state))
                        if recall or any(c[:2] in ("MD", "BS", "AB", "BA", "SS", "NA", "SF", "SH") for c in done):
                            for c in SLOW:      # these change other settings too
                                if not self.sets.empty():
                                    break       # the user goes first; polling catches up
                                self.query(port, c)
                    if done and not self.sets.empty():
                        continue                # still being tuned: keep up with the user first
                    for c in FAST:
                        self.query(port, c)
                    if self.state.get("TX", "0") != "0":
                        for c in TX_METERS:
                            self.query(port, c)
                    else:
                        for c in TX_METERS[:4]:     # only meaningful while transmitting
                            self.state.pop(c, None)
                    for _ in range(5):
                        if not self.sets.empty():
                            break               # keying and tuning do not wait for the rest
                        self.query(port, SLOW[i % len(SLOW)])
                        i += 1
                    if i % 4 == 0:
                        self.query(port, RARE[j % len(RARE)])
                        j += 1
                    self.on_state(State(self.state))
                    self.wake.wait(self.period)
                self._drain(port)               # closing: deliver what is still waiting
                if self.keyed:
                    self.keyed = False
                    port.write(b"TX0;")         # never leave the radio transmitting
                    time.sleep(0.05)
            except Exception as e:              # unplugged, busy, powered off: report and retry
                self.connected = False
                self.on_status(False, str(e))
                self.stop_flag.wait(2)
            finally:
                if port is not None:
                    try:
                        port.close()
                    except Exception:
                        pass

    def stop(self):
        self.stop_flag.set()
        self.wake.set()
        if self.is_alive():
            self.join(3)

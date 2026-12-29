"""Lets other programs share the radio while this one owns its port.

It answers like flrig (XML-RPC, port 12345) and like Hamlib's rigctld (port 4532), on this computer only.
Programs can read and set frequency, mode, filter width and split, and switch between receive and transmit.

SPDX-License-Identifier: GPL-3.0-or-later
Method names and reply formats follow flrig 2.0.10 and Hamlib 4.6.
"""
import re
import socketserver
import sys
import threading
import time
import xmlrpc.client
from http.server import BaseHTTPRequestHandler
from xml.sax.saxutils import escape

import numpy as np

from . import cat

FLRIG_PORT, HAMLIB_PORT = 12345, 4532
FLRIG_MODES = {**cat.MODE_NAMES, "F": "DATA-FMN"}
FLRIG_CODES = {v: k for k, v in FLRIG_MODES.items()}
# mode code: (Hamlib name, bit in its mode masks)
HAMLIB_MODES = {"1": ("LSB", 3), "2": ("USB", 2), "3": ("CW", 1), "4": ("FM", 5), "5": ("AM", 0), "6": ("RTTY", 4),
                "7": ("CWR", 7), "8": ("PKTLSB", 10), "9": ("RTTYR", 8), "A": ("PKTFM", 12), "B": ("FMN", 21),
                "C": ("PKTUSB", 11), "D": ("AMN", 29), "E": ("PSK", 30), "F": ("PKTFMN", 34)}
HAMLIB_CODES = {name: k for k, (name, _) in HAMLIB_MODES.items()}
LOWER = "1678"
# raw S-meter reading: dB relative to S9
S_RAW = (0, 12, 27, 40, 55, 65, 80, 95, 112, 130, 150, 172, 190, 220, 240, 255)
S_DB = (-54, -48, -42, -36, -30, -24, -18, -12, -6, 0, 10, 20, 30, 40, 50, 60)


class Offline(Exception):
    """The radio is not answering."""


class Refused(Exception):
    pass


class Rig:
    """The radio as other programs see it. Used from the servers' threads."""
    HOLD = 1.5                                   # a new setting counts at once, until the radio reports it

    def __init__(self, link):
        self.link, self.lead, self.lock = link, {}, threading.Lock()

    def get(self, key, default=""):
        if not self.link.connected:
            raise Offline
        now = self.link.state.get(key, default)
        with self.lock:
            value, until = self.lead.get(key, (None, 0))
            if value is None:
                return now
            if value == now or time.monotonic() > until:
                del self.lead[key]
                return now
            return value

    def num(self, key):
        try:
            return int(self.get(key, "0"))
        except ValueError:
            return 0

    def put(self, key, value):
        if not self.link.connected:
            raise Offline
        self.link.send(key + value)              # raises CatError unless it is on the safe list
        with self.lock:
            self.lead[key] = (value, time.monotonic() + self.HOLD)

    @property
    def vfo(self):
        return "B" if self.get("VS") == "1" else "A"

    @property
    def other(self):
        return "A" if self.vfo == "B" else "B"

    def freq(self, vfo=None):
        return self.num("F" + (vfo or self.vfo))

    def set_freq(self, hz, vfo=None):
        hz = round(float(hz))
        if not 0 <= hz <= 999999999:
            raise cat.CatError("frequency out of range")
        self.put("F" + (vfo or self.vfo), f"{hz:09d}")

    def side(self, vfo):
        """MD0 and SH0 belong to the VFO in use, MD1 to the other."""
        return "MD0" if vfo in (None, self.vfo) else "MD1"

    def mode(self, vfo=None):
        return self.get(self.side(vfo), "2")

    def set_mode(self, code, vfo=None):
        if code != self.mode(vfo):
            self.put(self.side(vfo), code)

    def widths(self):
        """Filter widths in Hz; entry i is the radio's code i + 1. Empty where the width is fixed."""
        m = self.mode()
        return [] if m in "45ABDF" else list((cat._SSB if m in "12" else cat._CW)[1:])

    def width(self):
        return cat.bandwidth(self.mode(), self.num("SH0"))

    def set_width(self, hz):
        w = self.widths()
        if w and hz > 0:
            self.set_width_index(min(range(len(w)), key=lambda i: abs(w[i] - hz)))

    def set_width_index(self, i):
        if 0 <= i < len(self.widths()):
            self.put("SH0", f"0{i + 1:02d}")

    def ptt(self):
        return int(self.get("TX", "0") != "0")

    def set_ptt(self, on):
        on = bool(on)
        if not self.link.connected:
            raise Offline
        with self.lock:                          # the client asks for the state right after this
            self.lead["TX"] = ("1" if on else "0", time.monotonic() + self.HOLD)
        try:
            self.link.key(on)
        except cat.CatError:
            with self.lock:
                self.lead.pop("TX", None)
            raise

    def split(self):
        return int(self.get("ST", "0") != "0")

    def set_split(self, on):
        self.put("ST", "1" if on else "0")

    def strength(self):
        return round(float(np.interp(self.num("SM0"), S_RAW, S_DB)))


# ---- flrig ------------------------------------------------------------------------------
def flrig_methods(rig):
    def table():
        return [str(w) for w in rig.widths()] or [str(rig.width())]

    def bw():
        return [str(rig.width() or ""), ""]

    def set_mode(vfo=None):
        def f(name):
            if name not in FLRIG_CODES:
                raise cat.CatError(f"unknown mode {name!r}")
            rig.set_mode(FLRIG_CODES[name], vfo)
            return 1
        return f

    def set_freq(vfo=None):
        def f(hz):
            rig.set_freq(hz, vfo)
            return float(hz)
        return f

    def does(fn, conv=int):
        def f(v):
            fn(conv(v))
            return 1
        return f

    def set_ab(v):
        if v != rig.vfo:
            raise Refused("choose the VFO on the panel")
        return 1

    def set_bw_of(vfo):                          # in Hz; newer than flrig 2.0.10, used by Hamlib
        def f(hz):
            if vfo != rig.vfo:
                raise Refused("only the filter of the VFO in use can be set")
            rig.set_width(int(hz))
            return 1
        return f

    m = {
        "main.get_version": lambda: "2.0.10",
        "rig.get_xcvr": lambda: "FT-710",
        "rig.get_AB": lambda: rig.vfo, "rig.set_AB": set_ab,
        "rig.get_vfo": lambda: str(rig.freq()),
        "rig.get_vfoA": lambda: str(rig.freq("A")), "rig.get_vfoB": lambda: str(rig.freq("B")),
        "rig.get_modes": lambda: list(FLRIG_MODES.values()),
        "rig.get_mode": lambda: FLRIG_MODES[rig.mode()],
        "rig.get_modeA": lambda: FLRIG_MODES[rig.mode("A")], "rig.get_modeB": lambda: FLRIG_MODES[rig.mode("B")],
        "rig.get_sideband": lambda: "L" if rig.mode() in LOWER else "U",
        "rig.get_bws": lambda: [["Bandwidth"] + table()],
        "rig.get_bw": bw, "rig.get_bwA": bw, "rig.get_bwB": bw,
        "rig.set_bw": does(rig.set_width_index), "rig.set_bandwidth": does(rig.set_width),
        "rig.get_ptt": rig.ptt, "rig.set_ptt": does(rig.set_ptt),
        "rig.get_split": rig.split, "rig.set_split": does(rig.set_split),
        "rig.get_smeter": lambda: str(rig.num("SM0") * 100 // 256),
        "rig.get_DBM": lambda: str(rig.strength() - 73),
        "rig.get_pwrmeter": lambda: "0", "rig.get_pwrmeter_scale": lambda: "1", "rig.get_swrmeter": lambda: "0",
        "rig.get_power": lambda: rig.num("PC"), "rig.get_maxpwr": lambda: "100",
        "rig.get_notch": lambda: rig.num("BP01") * 10 if rig.num("BP00") else 0,
        "rig.cwio_get_wpm": lambda: rig.num("KS"),
    }
    for name in ("rig.set_vfo", "rig.set_frequency", "main.set_frequency", "rig.set_verify_vfo",
                 "rig.set_verify_frequency"):
        m[name] = set_freq()
    for v in "AB":
        for pre in ("rig.set_", "rig.set_verify_"):
            m[f"{pre}vfo{v}"], m[f"{pre}mode{v}"] = set_freq(v), set_mode(v)
        m[f"rig.set_vfo{v}_fast"], m[f"rig.set_bw{v}"] = set_freq(v), set_bw_of(v)
    m["rig.set_mode"] = m["rig.set_verify_mode"] = set_mode()
    for name in ("bw", "bandwidth", "ptt", "split", "AB"):
        m["rig.set_verify_" + name] = m["rig.set_" + name]
    m["rig.set_ptt_fast"] = m["rig.set_ptt"]
    m["rig.list_methods"] = m["system.listMethods"] = lambda: sorted(m)
    return m


class LocalServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"            # there it would let two programs take the same port

    def handle_error(self, request, client_address):
        pass                                     # a client that went away


def to_xml(v):
    """A value the way flrig writes it: its clients search the text for exactly this."""
    if isinstance(v, (list, tuple)):
        return "<value><array><data>" + "".join(map(to_xml, v)) + "</data></array></value>"
    if isinstance(v, int):
        return f"<value><i4>{int(v)}</i4></value>"
    if isinstance(v, float):
        return f"<value><double>{v:.6f}</double></value>"
    return f"<value>{escape(v)}</value>"


class FlrigServer(LocalServer):
    def __init__(self, rig, port):
        self.rig, self.methods = rig, flrig_methods(rig)
        super().__init__(("127.0.0.1", port), FlrigHandler)

    def call(self, body: bytes) -> str:
        """XML request to XML answer."""
        try:
            # Hamlib puts a line in front that is not valid XML
            args, name = xmlrpc.client.loads(re.sub(rb"<\?.*?\?>", b"", body, flags=re.S))
            if name not in self.methods:
                raise Refused(f"{name}: unknown method name")
            fn = self.methods[name]
            takes = fn.__code__.co_argcount - hasattr(fn, "__self__")
            if len(args) < takes:
                raise Refused(f"{name}: a value is missing")
            inner = f"<params><param>\r\n\t{to_xml(fn(*args[:takes]))}\r\n</param></params>"
        except Offline:
            raise
        except Exception as e:                   # refused, out of range or not understood: say so and carry on
            inner = ("<fault><value><struct><member><name>faultCode</name><value><i4>-1</i4></value></member>"
                     f"<member><name>faultString</name>{to_xml(str(e))}</member></struct></value></fault>")
        return f'<?xml version="1.0"?>\r\n<methodResponse>{inner}</methodResponse>\r\n'


class FlrigHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 600
    disable_nagle_algorithm = True

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        try:
            if self.headers.get("Origin") or not 0 < size <= 65536:
                raise PermissionError            # a web page in the browser must not control the radio
            out = self.server.call(self.rfile.read(size)).encode()
        except (Offline, PermissionError) as e:
            self.close_connection = True         # without the radio, clients wait for it as they do for flrig
            self.send_error(503 if isinstance(e, Offline) else 403)
            return
        self.wfile.write(b"HTTP/1.1 200 OK\r\nServer: XMLRPC++ 0.8\r\nContent-Type: text/xml\r\n"
                         b"Content-length: %d\r\n\r\n" % len(out) + out)

    def log_message(self, *a):
        pass


# ---- Hamlib's rigctld ----------------------------------------------------------------------
OK, EINVAL, EIO, ENIMPL, ENAVAIL = 0, -1, -6, -4, -11
LONG = {"set_freq": "F", "get_freq": "f", "set_mode": "M", "get_mode": "m", "set_vfo": "V", "get_vfo": "v",
        "set_ptt": "T", "get_ptt": "t", "set_split_vfo": "S", "get_split_vfo": "s", "set_split_freq": "I",
        "get_split_freq": "i", "set_split_mode": "X", "get_split_mode": "x", "get_level": "l", "set_level": "L",
        "get_info": "_", "quit": "q"}
NAMES = {v: k for k, v in LONG.items()}
GET_LEVELS = {"STRENGTH": 30, "RFPOWER": 12, "KEYSPD": 14}


def mask(codes):
    return hex(sum(1 << HAMLIB_MODES[c][1] for c in codes))


def dump_state():
    every = mask(HAMLIB_MODES)
    rows = ["1", "1049", "0",
            f"30000.000000 75000000.000000 {every} -1 -1 0x40000003 0x1", "0 0 0 0 0 0 0",
            f"1800000.000000 54000000.000000 {every} 5000 100000 0x40000003 0x1", "0 0 0 0 0 0 0",
            f"{every} 10", "0 0"]
    # the first width of a mode is its normal one, then narrow and wide
    for codes, widths in (("128C", (3000, 1800, 4000)), ("3769E", (500, 250, 2400)), ("5", (9000,)), ("D", (6000,)),
                          ("4A", (16000,)), ("BF", (9000,))):
        rows += [f"{mask(codes)} {w}" for w in widths]
    levels = hex(sum(1 << b for b in GET_LEVELS.values()))
    rows += ["0 0", "0", "0", "0", "0", "0", "0", "0x0", "0x0", levels, "0x0", "0x0", "0x0",
             "vfo_ops=0x0", "ptt_type=0x1", "targetable_vfo=0x0", "has_set_vfo=1", "has_get_vfo=1", "has_set_freq=1",
             "has_get_freq=1", "has_set_conf=0", "has_get_conf=0", "has_power2mW=0", "has_mW2power=0", "timeout=1000",
             "rig_model=1049", "rigctld_version=FT-710 Panel", "done"]
    return rows


class HamlibHandler(socketserver.StreamRequestHandler):
    def handle(self):
        while line := self.rfile.readline(512):
            text = line.decode("latin1").strip()
            if "HTTP/" in text or not line.endswith(b"\n"):
                return                           # a web page in the browser must not control the radio
            if not text or text[0] == "#":
                continue
            ext = text[0] == "+"
            words = text.lstrip("+").split()
            if not words:
                continue
            cmd, args = words[0], words[1:]
            if cmd[0] == "\\":
                cmd = LONG.get(cmd[1:], cmd[1:])
            elif len(cmd) > 1:                   # "F14070000"
                cmd, args = cmd[0], [cmd[1:], *args]
            if cmd in "qQ":
                self.wfile.write(b"RPRT 0\n")
                return
            try:
                code, rows = OK, self.answer(cmd, args)
            except Offline:
                code, rows = EIO, None
            except Refused:
                code, rows = ENAVAIL, None
            except (cat.CatError, ValueError, KeyError, IndexError):
                code, rows = EINVAL, None
            except NotImplementedError:
                code, rows = ENIMPL, None
            if ext:
                out = [" ".join([NAMES.get(cmd, cmd) + ":", *args])]
                out += [f"{k}: {v}" for k, v in rows or ()] + [f"RPRT {code}"]
            else:
                out = [str(v) for _, v in rows] if rows else [f"RPRT {code}"]
            self.wfile.write(("\n".join(out) + "\n").encode())

    def answer(self, c, a):
        """[(label, value)] for a question, None for a setting."""
        rig = self.server.rig
        if a and (a[0] == "currVFO" or a[0] in ("VFOA", "VFOB") and c in "fmtsilx"):
            if a[0] not in ("currVFO", "VFO" + rig.vfo):
                raise cat.CatError("only the VFO in use")
            a = a[1:]
        if c == "f":
            return [("Frequency", rig.freq())]
        if c == "m":
            return [("Mode", HAMLIB_MODES[rig.mode()][0]), ("Passband", rig.width())]
        if c == "v":
            return [("VFO", "VFO" + rig.vfo)]
        if c == "t":
            return [("PTT", rig.ptt())]
        if c == "s":
            return [("Split", rig.split()), ("TX VFO", "VFO" + (rig.other if rig.split() else rig.vfo))]
        if c == "i":
            return [("TX Frequency", rig.freq(rig.other if rig.split() else rig.vfo))]
        if c == "x":
            v = rig.other if rig.split() else rig.vfo
            return [("TX Mode", HAMLIB_MODES[rig.mode(v)][0]), ("TX Passband", rig.width())]
        if c == "l":
            if a[0] not in GET_LEVELS:
                raise NotImplementedError
            return [(a[0], {"STRENGTH": rig.strength, "RFPOWER": lambda: rig.num("PC") / 100,
                            "KEYSPD": lambda: rig.num("KS")}[a[0]]())]
        if c == "_":
            return [("Info", "FT-710 Panel")]
        if c == "chk_vfo":
            return [("ChkVFO", 0)]
        if c == "dump_state":
            return [("", r) for r in dump_state()]
        if c == "get_powerstat":
            return [("Power Status", int(self.server.rig.link.connected))]
        if c == "get_lock_mode":
            return [("Locked", 0), ("", "RPRT 0")]           # rigctld adds this line here
        if c == "get_vfo_info":
            v = a[0][-1:] if a and a[0] in ("VFOA", "VFOB") else rig.vfo
            return [("Freq", rig.freq(v)), ("Mode", HAMLIB_MODES[rig.mode(v)][0]), ("Width", rig.width()),
                    ("Split", rig.split()), ("SatMode", 0)]
        if c == "F":
            return rig.set_freq(a[0])
        if c == "M":
            rig.set_mode(HAMLIB_CODES[a[0]])
            return rig.set_width(int(a[1])) if len(a) > 1 else None
        if c == "V":
            if a[0] not in ("VFO", "Main", "VFO" + rig.vfo):
                raise Refused
            return None
        if c == "T":
            return rig.set_ptt(int(a[0]))
        if c == "S":
            return rig.set_split(int(a[0]))
        if c == "I":
            return rig.set_freq(a[0], rig.other)
        if c == "X":
            return rig.set_mode(HAMLIB_CODES[a[0]], rig.other)
        raise NotImplementedError


class HamlibServer(LocalServer):
    def __init__(self, rig, port):
        self.rig = rig
        super().__init__(("127.0.0.1", port), HamlibHandler)


class Share:
    """Both servers. A port of 0 leaves that one out."""

    def __init__(self, link, flrig=FLRIG_PORT, hamlib=HAMLIB_PORT):
        rig, self.servers, self.on, self.failed = Rig(link), [], [], []
        for name, cls, port in (("flrig", FlrigServer, flrig), ("Hamlib", HamlibServer, hamlib)):
            if not port:
                continue
            try:
                s = cls(rig, port)
            except OSError:                      # the real one is running
                self.failed.append(f"{name} port {port} is in use")
                continue
            self.servers.append(s)
            self.on.append(f"{name} {port}")
            threading.Thread(target=s.serve_forever, args=(0.2,), daemon=True, name=name).start()

    @property
    def status(self):
        return "  –  ".join((["shared: " + ", ".join(self.on)] if self.on else []) + self.failed)

    def stop(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()

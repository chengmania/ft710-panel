"""Minimal FT4222H SPI-master reader on top of the system libusb-1.0.

SPDX-License-Identifier: GPL-3.0-or-later
The vendor request numbers follow flashprog's ft4222_spi.c
(Copyright (C) 2024 Nico Huber, GPL-2.0-or-later). The SPI settings used by the
FT-710 (24 MHz / 64, clock idle high, leading edge) follow wfview (GPL-3.0).
"""
import ctypes as C
import sys
from concurrent.futures import ThreadPoolExecutor

VID, PID = 0x0403, 0x601C
IFACE, EP_IN, EP_OUT = 0, 0x81, 0x02
CTRL_INDEX = 1
TIMEOUT_MS = 1000

RESET, INFO, CONFIG = 0x00, 0x20, 0x21
SET_CLOCK, SET_MODE = 0x04, 0x05
SPI_LINES, SPI_CS_ACTIVE, SPI_CLK_DIV = 0x42, 0x43, 0x44
SPI_CLK_IDLE, SPI_CAPTURE, SPI_CS_MASK = 0x45, 0x46, 0x48
SPI_RESET_TRANSACTION, SPI_RESET = 0x49, 0x4A

ERR_ACCESS, ERR_NO_DEVICE, ERR_BUSY, ERR_TIMEOUT = -3, -4, -6, -7
ERR_NOT_FOUND, ERR_NOT_SUPPORTED = -5, -12


class ScopeUsbError(Exception):
    """USB problem, with a message meant for the user."""


def strip_status(raw: bytes, packet: int = 64) -> bytes:
    """Remove the two status bytes that start every USB packet."""
    return b"".join(raw[i + 2:i + packet] for i in range(0, len(raw), packet))


def _load():
    if sys.platform == "win32":
        try:
            import libusb_package
            lib = C.CDLL(str(libusb_package.get_library_path()))
        except (ImportError, OSError) as e:
            raise ScopeUsbError("libusb is missing (pip install libusb-package)") from e
    else:
        try:
            lib = C.CDLL("libusb-1.0.so.0")
        except OSError as e:
            raise ScopeUsbError("libusb-1.0 is missing (sudo apt install libusb-1.0-0)") from e
    P, u8, u16, u32, i = C.c_void_p, C.c_uint8, C.c_uint16, C.c_uint, C.c_int
    lib.libusb_init.argtypes = [C.POINTER(P)]
    lib.libusb_exit.argtypes = [P]
    lib.libusb_exit.restype = None
    lib.libusb_get_device_list.argtypes = [P, C.POINTER(C.POINTER(P))]
    lib.libusb_get_device_list.restype = C.c_ssize_t
    lib.libusb_free_device_list.argtypes = [C.POINTER(P), i]
    lib.libusb_free_device_list.restype = None
    lib.libusb_get_device_descriptor.argtypes = [P, P]
    lib.libusb_open.argtypes = [P, C.POINTER(P)]
    lib.libusb_close.argtypes = [P]
    lib.libusb_close.restype = None
    lib.libusb_get_max_packet_size.argtypes = [P, C.c_ubyte]
    lib.libusb_claim_interface.argtypes = [P, i]
    lib.libusb_release_interface.argtypes = [P, i]
    lib.libusb_control_transfer.argtypes = [P, u8, u8, u16, u16, P, u16, u32]
    lib.libusb_bulk_transfer.argtypes = [P, C.c_ubyte, P, i, C.POINTER(i), u32]
    lib.libusb_error_name.argtypes = [i]
    lib.libusb_error_name.restype = C.c_char_p
    return lib


class FT4222:
    """Opens the bridge and clocks bytes in from the radio."""

    def __init__(self):
        self.lib = _load()
        self.ctx, self.h = C.c_void_p(), C.c_void_p()
        self._claimed = False
        self._spare = b""
        self._writer = ThreadPoolExecutor(1, "ft4222-write")
        if self.lib.libusb_init(C.byref(self.ctx)) < 0:
            raise ScopeUsbError("libusb could not start")
        try:
            self._open()
            self._setup()
        except Exception:
            self.close()
            raise

    def _check(self, rc, what):
        if rc >= 0:
            return rc
        if rc == ERR_ACCESS:
            raise ScopeUsbError("No permission for the scope USB device: install the udev rule (see README)")
        if sys.platform == "win32" and rc in (ERR_NOT_FOUND, ERR_NOT_SUPPORTED):
            raise ScopeUsbError("The scope's USB device needs the WinUSB driver (see INSTALL)")
        if rc == ERR_BUSY:
            raise ScopeUsbError("Scope USB device is in use by another program")
        if rc == ERR_NO_DEVICE:
            raise ScopeUsbError("Scope USB device was disconnected")
        raise ScopeUsbError(f"{what}: {self.lib.libusb_error_name(rc).decode()}")

    def _open(self):
        lst = C.POINTER(C.c_void_p)()
        n = self._check(self.lib.libusb_get_device_list(self.ctx, C.byref(lst)), "USB list")
        try:
            desc = (C.c_uint8 * 18)()
            for k in range(n):
                if self.lib.libusb_get_device_descriptor(lst[k], desc) < 0:
                    continue
                if (desc[8] | desc[9] << 8, desc[10] | desc[11] << 8) == (VID, PID):
                    self._check(self.lib.libusb_open(lst[k], C.byref(self.h)), "USB open")
                    size = self.lib.libusb_get_max_packet_size(lst[k], EP_IN)
                    self.packet = size if size > 2 else 64
                    break
            else:
                raise ScopeUsbError("Scope not found on USB: set SCU-LAN10 to ON, then power-cycle the radio")
        finally:
            self.lib.libusb_free_device_list(lst, 1)
        self._check(self.lib.libusb_claim_interface(self.h, IFACE), "USB claim")
        self._claimed = True

    def _ctl(self, request, value, index=CTRL_INDEX):
        self._check(self.lib.libusb_control_transfer(
            self.h, 0x40, request, value, index, None, 0, TIMEOUT_MS), f"setup {request:#x}/{value:#x}")

    def _cfg(self, cmd, data):
        self._ctl(CONFIG, data << 8 | cmd)

    def _setup(self):
        buf = (C.c_uint8 * 12)()
        self._check(self.lib.libusb_control_transfer(
            self.h, 0xC0, INFO, 0, CTRL_INDEX, buf, 12, TIMEOUT_MS), "version")
        self.version = bytes(buf).hex()
        self._ctl(RESET, 0, 0)
        for _ in range(6):
            self._ctl(RESET, 1)
        self._ctl(RESET, 2)
        self._cfg(SET_CLOCK, 1)              # 24 MHz
        self._cfg(SPI_RESET_TRANSACTION, 0)
        self._cfg(SPI_LINES, 1)
        self._cfg(SPI_RESET, 1)
        self._cfg(SPI_CLK_DIV, 6)            # / 64 = 375 kHz
        self._cfg(SPI_CLK_IDLE, 1)
        self._cfg(SPI_CAPTURE, 0)
        self._cfg(SPI_CS_ACTIVE, 0)
        self._cfg(SPI_CS_MASK, 1)
        self._cfg(SET_MODE, 3)               # SPI master
        self._drain()

    def _drain(self):
        """Throw away bytes left in the chip by a program that was killed."""
        inbuf = (C.c_uint8 * 4096)()
        quiet = 0
        for _ in range(200):
            got = C.c_int()
            rc = self.lib.libusb_bulk_transfer(self.h, EP_IN, inbuf, 4096, C.byref(got), 50)
            if rc != ERR_TIMEOUT:
                self._check(rc, "USB drain")
            quiet = 0 if strip_status(bytes(inbuf[:got.value]), self.packet) else quiet + 1
            if quiet >= 3:
                return

    def _write_dummy(self, n):
        sent = C.c_int()
        out = (C.c_uint8 * n)(*(b"\xff" * n))
        rc = self.lib.libusb_bulk_transfer(self.h, EP_OUT, out, n, C.byref(sent), TIMEOUT_MS)
        return rc, sent.value

    def read(self, n: int = 2048) -> bytes:
        """Clock n bytes out of the radio. Chip select stays active.

        SPI is full duplex and the chip only buffers a few hundred bytes, so
        the dummy bytes are written on a second thread while we read.
        """
        job = self._writer.submit(self._write_dummy, n)
        data, idle = bytearray(self._spare), 0
        inbuf = (C.c_uint8 * 4096)()
        try:
            while len(data) < n:
                got = C.c_int()
                rc = self.lib.libusb_bulk_transfer(self.h, EP_IN, inbuf, 4096, C.byref(got), 200)
                if rc != ERR_TIMEOUT:
                    self._check(rc, "SPI read")
                part = strip_status(bytes(inbuf[:got.value]), self.packet)
                data += part
                idle = 0 if part else idle + 1
                if idle > 50 and job.done():
                    break
        finally:
            rc, sent = job.result()
        self._check(rc, "SPI write")
        self._spare = bytes(data[n:])
        if sent != n or len(data) < n:
            raise ScopeUsbError(f"Scope transfer incomplete ({sent} sent, {len(data)} of {n} received)")
        return bytes(data[:n])

    def close(self):
        self._writer.shutdown(wait=True)
        if self.h:
            if self._claimed:
                self.lib.libusb_release_interface(self.h, IFACE)
            self.lib.libusb_close(self.h)
            self.h = C.c_void_p()
        if self.ctx:
            self.lib.libusb_exit(self.ctx)
            self.ctx = C.c_void_p()

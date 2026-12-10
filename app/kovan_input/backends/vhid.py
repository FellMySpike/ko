# -*- coding: utf-8 -*-
r"""Sanal HID istemcisi: raporları \\.\pipe\KovanVHid üzerinden yardımcı servise gönderir.

Çerçeve (5 byte, little-endian):
    [0] MAGIC  = 0xA5
    [1] cmd    = 1 press | 2 release | 3 tap | 4 release_all | 5 ping
    [2] scan   = set-1 scan code
    [3] flags  = bit0 extended (E0)
    [4] hold   = tap süresi (ms, 0-255)
"""
import ctypes
import struct

from ..base import InputBackend

PIPE_NAME = r"\\.\pipe\KovanVHid"
MAGIC = 0xA5
CMD_PRESS, CMD_RELEASE, CMD_TAP, CMD_RELEASE_ALL, CMD_PING = 1, 2, 3, 4, 5

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID = ctypes.c_void_p(-1).value


def frame(cmd, scan=0, extended=False, hold_ms=0):
    flags = 0x01 if extended else 0x00
    return struct.pack("<BBBBB", MAGIC, cmd, scan & 0xFF, flags, min(255, int(hold_ms)))


class VirtualHidBackend(InputBackend):
    name = "vhid"
    hardware_level = True
    needs_foreground = True

    def __init__(self, pipe_name=None):
        self.pipe_name = pipe_name or PIPE_NAME
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint,
                                    ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                    ctypes.c_void_p]
        k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint,
                                  ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
        self._h = k32.CreateFileW(
            self.pipe_name, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if not self._h or self._h == INVALID:
            raise RuntimeError(
                "Sanal HID servisi bulunamadı (%s). kovan_input\\tools\\vhid_service.py "
                "prosesini başlatın." % self.pipe_name)
        self._pressed = {}

    def describe(self):
        return "%s:%s" % (self.name, self.pipe_name)

    def _write(self, data):
        n = ctypes.c_ulong(0)
        ok = ctypes.windll.kernel32.WriteFile(
            self._h, data, len(data), ctypes.byref(n), None)
        if not ok or n.value != len(data):
            raise RuntimeError("HID çerçevesi yazılamadı (%s)" % self.pipe_name)

    def send(self, ev):
        cmd = CMD_PRESS if ev.down else CMD_RELEASE
        self._write(frame(cmd, ev.scan, ev.extended))
        if ev.down:
            self._pressed[ev.vk] = (ev.scan, ev.extended)
        else:
            self._pressed.pop(ev.vk, None)

    def tap(self, ev, hold_ms=40):
        """Tek çerçevede press+release (servis aralığı uygular)."""
        self._write(frame(CMD_TAP, ev.scan, ev.extended, hold_ms))

    def release_all(self):
        self._write(frame(CMD_RELEASE_ALL))
        self._pressed.clear()

    def ping(self):
        self._write(frame(CMD_PING))

    def close(self):
        try:
            self.release_all()
        except Exception:
            pass
        try:
            ctypes.windll.kernel32.CloseHandle(self._h)
        except Exception:
            pass
        self._h = None

# -*- coding: utf-8 -*-
"""Donanım HID backend'i: COM port üzerinden bir microcontroller'e rapor gönderir.
Cihaz USB HID klavye olarak enum olur; pyserial varsa onu, yoksa ham Win32 kullanır.

Protokol (2 byte):
    byte0 = scan code (0xFF = tüm tuşları bırak)
    byte1 = bit0: 1=basış 0=bırakış, bit7: 1=extended (E0)

Firmware ayrıca 1.5 sn veri gelmezse kendi kendine release_all yapar.
"""
import ctypes

from ..base import InputBackend

GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID = ctypes.c_void_p(-1).value


class HardwareBackend(InputBackend):
    name = "hardware"
    hardware_level = True
    needs_foreground = True

    def __init__(self, port="COM3", baud=115200):
        self.port = str(port)
        self._pressed = {}
        self._ser = None
        self._fh = None

        try:
            import serial
            self._ser = serial.Serial(self.port, int(baud), timeout=1)
            self._write_raw = self._ser.write
        except ImportError:
            k32 = ctypes.windll.kernel32
            k32.CreateFileW.restype = ctypes.c_void_p
            k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint,
                                        ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                        ctypes.c_void_p]
            k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint,
                                      ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
            self._fh = k32.CreateFileW("\\\\.\\" + self.port, GENERIC_WRITE, 0, None,
                                       OPEN_EXISTING, 0, None)
            if not self._fh or self._fh == INVALID:
                raise RuntimeError("Seri port açılamadı: %s" % self.port)
            self._write_raw = self._write_win

    def describe(self):
        return "%s:%s" % (self.name, self.port)

    def _write_win(self, data):
        n = ctypes.c_ulong(0)
        ok = ctypes.windll.kernel32.WriteFile(self._fh, data, len(data),
                                              ctypes.byref(n), None)
        if not ok or n.value != len(data):
            raise RuntimeError("Seri yazma hatası: %s" % self.port)

    def _write(self, scan, down, extended):
        b1 = (1 if down else 0) | (0x80 if extended else 0)
        self._write_raw(bytes((int(scan) & 0xFF, b1)))

    def send(self, ev):
        self._write(ev.scan, ev.down, ev.extended)
        if ev.down:
            self._pressed[ev.vk] = (ev.scan, ev.extended)
        else:
            self._pressed.pop(ev.vk, None)

    def release_all(self):
        # Cihaz tarafındaki watchdog ile aynı davranış: tek komutla hepsini bırak.
        try:
            self._write_raw(bytes((0xFF, 0x00)))
        except Exception:
            for vk, (scan, ext) in list(self._pressed.items()):
                try:
                    self._write(scan, False, ext)
                except Exception:
                    pass
        self._pressed.clear()

    def close(self):
        self.release_all()
        try:
            if self._ser:
                self._ser.close()
            elif self._fh:
                ctypes.windll.kernel32.CloseHandle(self._fh)
        except Exception:
            pass
        self._ser = None
        self._fh = None

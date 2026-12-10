# -*- coding: utf-8 -*-
"""Mevcut davranış: hedef pencereye WM_KEYDOWN / WM_KEYUP gönderir."""
import win32con
import win32gui

from ..base import InputBackend


class PostMessageBackend(InputBackend):
    name = "post"
    hardware_level = False
    needs_foreground = False

    def __init__(self, hwnd):
        self.hwnd = int(hwnd)
        self._pressed = {}   # vk -> (scan, extended)

    @staticmethod
    def _lp(scan, extended, up):
        lp = 1 | (int(scan) << 16)
        if extended:
            lp |= 1 << 24
        if up:
            lp |= (1 << 30) | (1 << 31)
        return lp

    def send(self, ev):
        up = not ev.down
        msg = win32con.WM_KEYUP if up else win32con.WM_KEYDOWN
        try:
            win32gui.PostMessage(self.hwnd, msg, ev.vk, self._lp(ev.scan, ev.extended, up))
        except Exception as exc:
            if getattr(exc, "winerror", None) in (5, 0x5):
                raise RuntimeError(
                    "PostMessage erişim engellendi (UIPI): hedef pencere bu işlemden "
                    "daha yüksek yetkide çalışıyor. Tuş katmanını 'HID / sürücü' "
                    "(Interception) yapın veya Kovan'ı yönetici olarak başlatın."
                ) from exc
            raise
        if ev.down:
            self._pressed[ev.vk] = (ev.scan, ev.extended)
        else:
            self._pressed.pop(ev.vk, None)

    def release_all(self):
        for vk, (scan, ext) in list(self._pressed.items()):
            win32gui.PostMessage(self.hwnd, win32con.WM_KEYUP, vk, self._lp(scan, ext, True))
        self._pressed.clear()

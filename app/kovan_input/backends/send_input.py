# -*- coding: utf-8 -*-
"""Mevcut ön plan davranışı: Win32 keybd_event (Windows girdi yığını)."""
import win32api
import win32con

from ..base import InputBackend


class SendInputBackend(InputBackend):
    name = "sendinput"
    hardware_level = False
    needs_foreground = True

    def __init__(self):
        self._pressed = {}   # vk -> (scan, extended)

    def send(self, ev):
        fl = 0
        if ev.extended:
            fl |= win32con.KEYEVENTF_EXTENDEDKEY
        if not ev.down:
            fl |= win32con.KEYEVENTF_KEYUP
        win32api.keybd_event(ev.vk, ev.scan, fl, 0)

        if ev.down:
            self._pressed[ev.vk] = (ev.scan, ev.extended)
        else:
            self._pressed.pop(ev.vk, None)

    def release_all(self):
        for vk, (scan, ext) in list(self._pressed.items()):
            fl = win32con.KEYEVENTF_KEYUP | (win32con.KEYEVENTF_EXTENDEDKEY if ext else 0)
            win32api.keybd_event(vk, scan, fl, 0)
        self._pressed.clear()

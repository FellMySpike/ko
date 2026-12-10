# -*- coding: utf-8 -*-
"""Ortak tuş olayı ve backend sözleşmesi."""


class KeyEvent:
    __slots__ = ("vk", "scan", "down", "extended")

    def __init__(self, vk, scan, down, extended=False):
        self.vk = vk              # sanal tuş kodu (panel ayarlarındaki değer)
        self.scan = scan          # set-1 scan code (HID tarafında kullanılır)
        self.down = down          # True = basış, False = bırakış
        self.extended = extended  # E0 prefix gerekiyorsa True

    def __repr__(self):
        return "KeyEvent(vk=0x%02X, scan=0x%02X, %s, ext=%s)" % (
            self.vk, self.scan, "down" if self.down else "up", self.extended)


class InputBackend:
    name = "base"
    hardware_level = False   # HID/sürücü katmanı mı?
    needs_foreground = False  # girdi odaktaki pencereye mi gidiyor?

    def send(self, event):
        raise NotImplementedError

    def release_all(self):
        """Basılı kalan tuşları bırak (cleanup için kritik)."""
        return None

    def close(self):
        self.release_all()

    def describe(self):
        return self.name

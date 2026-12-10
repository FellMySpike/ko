# -*- coding: utf-8 -*-
r"""Donanım-benzeri girdi katmanı (Interception sürücüsü).

Kurulum gerekir: install-interception.exe /install (yönetici), ardından reboot; DLL: library\x64\interception.dll
interception.dll dosyasını bu klasöre veya PATH üzerine kopyalayın.

Bu backend tuşları bir cihaz sürücüsü üzerinden gönderir; Windows girdi
yığınında "enjekte edilmiş" damgası taşımaz ve Raw Input tarafından gerçek
bir klavye olarak görünür.
"""
import ctypes
import os

from ..base import InputBackend

# interception.h enum InterceptionKeyState -- birebir:
# DOWN=0x00, UP=0x01. (Ters tanımlamak tuşları tersine çevirir!)
KEY_DOWN = 0x00
KEY_UP = 0x01
KEY_E0 = 0x02
KEY_E1 = 0x04

_DLL_NAME = "interception.dll"
# kovan_input/backends/interception.py -> uygulama dizini (app\)
_APP_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _dll_paths(path=None):
    """DLL'yi önce uygulama yanında, sonra System32/PATH içinde dene."""
    if path:
        return [path]
    winsys = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32")
    return [os.path.join(_APP_DIR, _DLL_NAME),
            os.path.join(winsys, _DLL_NAME),
            _DLL_NAME]


class InterceptionStroke(ctypes.Structure):
    # interception.h: typedef char InterceptionStroke[sizeof(InterceptionMouseStroke)]
    # MouseStroke = state(2)+flags(2)+rolling(2)+x(4)+y(4)+information(4) -> 20 byte.
    # Klavye alanları ilk 8 byte; geri kalanı tampon boyutu için doldurulur.
    _fields_ = [
        ("code", ctypes.c_ushort),
        ("state", ctypes.c_ushort),
        ("information", ctypes.c_uint),
        ("_pad", ctypes.c_byte * 12),
    ]


_PREDICATE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_ushort)


def _is_keyboard(device):
    # Interception: klavyeler 1..10, fareler 11..20.
    return 1 if 1 <= device <= 10 else 0


class InterceptionBackend(InputBackend):
    name = "interception"
    hardware_level = True
    needs_foreground = True

    def __init__(self, device_id=1, dll_path=None):
        errors = []
        for candidate in _dll_paths(dll_path):
            try:
                self.dll = ctypes.CDLL(candidate)
                self.dll_path = candidate
                break
            except OSError as exc:
                errors.append("%s -> %s" % (candidate, exc))
        else:
            raise RuntimeError(
                "Interception DLL'si yüklenemedi. Denenen yollar: %s. "
                "install-interception.exe /install ile kurup "
                "library\\x64\\interception.dll dosyasını %s yanına koyun (64-bit)."
                % ("; ".join(errors), _APP_DIR)
            )

        self.device = max(1, int(device_id))
        self._pred = _PREDICATE(_is_keyboard)   # GC için referans tut
        self._pressed = {}

        d = self.dll
        d.interception_create_context.restype = ctypes.c_void_p
        d.interception_create_context.argtypes = []
        d.interception_destroy_context.argtypes = [ctypes.c_void_p]
        d.interception_set_filter.argtypes = [ctypes.c_void_p, _PREDICATE, ctypes.c_ushort]
        d.interception_set_filter.restype = ctypes.c_ushort
        d.interception_send.argtypes = [
            ctypes.c_void_p, ctypes.c_int,   # InterceptionDevice = int
            ctypes.POINTER(InterceptionStroke), ctypes.c_uint,
        ]
        d.interception_send.restype = ctypes.c_int

        self.ctx = d.interception_create_context()
        if not self.ctx:
            raise RuntimeError("Interception context oluşturulamadı (sürücü yüklü mü?)")

        # set_filter parametresi CIHAZ seçimi değil, olay durumu bitmask'idir
        # (INTERCEPTION_FILTER_KEY_*). Sadece gönderim yaptığımız için filtre
        # koymuyoruz; aksi hâlde fiziksel klavyenin tuş basışları yutulur.
        d.interception_set_filter(self.ctx, self._pred, 0)  # FILTER_NONE

    def describe(self):
        return "%s#%d" % (self.name, self.device)

    def send(self, ev):
        stroke = InterceptionStroke()
        stroke.code = int(ev.scan) & 0xFF
        state = KEY_DOWN if ev.down else KEY_UP
        if ev.extended:
            state |= KEY_E0
        stroke.state = state
        stroke.information = 0

        sent = self.dll.interception_send(
            self.ctx, self.device, ctypes.byref(stroke), 1)
        if sent != 1:
            raise RuntimeError("Interception gönderimi başarısız (device=%d)" % self.device)

        key = (ev.scan, ev.extended)
        if ev.down:
            self._pressed[ev.vk] = key
        else:
            self._pressed.pop(ev.vk, None)

    def release_all(self):
        for vk, (scan, ext) in list(self._pressed.items()):
            stroke = InterceptionStroke()
            stroke.code = int(scan) & 0xFF
            stroke.state = KEY_UP | (KEY_E0 if ext else 0)
            stroke.information = 0
            try:
                self.dll.interception_send(self.ctx, self.device, ctypes.byref(stroke), 1)
            except Exception:
                pass
        self._pressed.clear()

    def close(self):
        self.release_all()
        try:
            self.dll.interception_destroy_context(self.ctx)
        except Exception:
            pass
        self.ctx = None

    @staticmethod
    def available(dll_path=None):
        """Panelin 'HID hazır mı?' kontrolü için."""
        for candidate in _dll_paths(dll_path):
            try:
                ctypes.CDLL(candidate)
                return True
            except OSError:
                continue
        return False

# -*- coding: utf-8 -*-
"""Ayarlara göre girdi backend'ini seçer (tek bağlantı noktası)."""
from .backends.post_message import PostMessageBackend
from .backends.send_input import SendInputBackend


def build_backend(hwnd, focus_mode, input_cfg=None):
    """input_cfg: {'mode': 'post'|'sendinput'|'hid',
                  'backend': 'interception', 'device': '1'}"""
    cfg = input_cfg or {}
    mode = str(cfg.get("mode", "post")).lower()

    if mode == "hid":
        kind = str(cfg.get("backend", "interception")).lower()
        if kind == "interception":
            from .backends.interception import InterceptionBackend
            return InterceptionBackend(device_id=int(cfg.get("device", 1) or 1))
        if kind == "vhid":
            from .backends.vhid import VirtualHidBackend
            return VirtualHidBackend(cfg.get("pipe"))
        if kind == "hardware":
            from .backends.hardware import HardwareBackend
            return HardwareBackend(port=cfg.get("port") or "COM3")
        raise ValueError("Bilinmeyen HID backend'i: %s" % kind)

    if mode == "sendinput":
        return SendInputBackend()

    return PostMessageBackend(hwnd)


def effective_mode(input_cfg):
    """HID girdisi odaktaki pencereye gittiği için odak modunu zorlar."""
    mode = str((input_cfg or {}).get("mode", "post")).lower()
    return "fg" if mode in ("hid", "sendinput") else "post"

# -*- coding: utf-8 -*-
"""VK -> set-1 scan code dönüşümü (Win32 MapVirtualKey)."""
import ctypes

_u32 = ctypes.windll.user32
_u32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
_u32.MapVirtualKeyW.restype = ctypes.c_uint
MAPVK_VK_TO_VSC = 0


def scan_of(vk):
    return int(_u32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC)) & 0xFF

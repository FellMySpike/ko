# -*- coding: utf-8 -*-
"""Uçtan uca gerçek klavye girdisi testi.

Kullanım:
    python test_hid.py                 # config.json'daki katmanı kullanır
    python test_hid.py --mode sendinput
    python test_hid.py --mode hid --backend interception --device 1
    python test_hid.py --mode hid --backend hardware --port COM3

Low-level WH_KEYBOARD_LL hook ile olayları yakalar, LLMHF_INJECTED bitini
raporlar ve sonucu logs\\hid_test.log yazar.
"""
import argparse
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes

APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, APP)

from kovan_input import build_backend, KeyEvent
from kovan_input.keys import scan_of
import kovan_core as K

ROOT = K.ROOT
REPORT = os.path.join(ROOT, "logs", "hid_test.log")

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
LLMHF_INJECTED = 0x1
HC_ACTION = 0
PM_REMOVE = 0x0001

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
# 64-bit HHOOK değerinin kırpılmasını önle; yanlış imza hook'u NULL gösterir.
k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
k32.GetModuleHandleW.restype = wintypes.HANDLE
u32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
u32.SetWindowsHookExW.restype = wintypes.HANDLE
u32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
u32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
u32.CallNextHookEx.restype = ctypes.c_int
EVENTS = []


def hook_proc(code, wparam, lparam):
    if code == HC_ACTION and wparam in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
        s = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        EVENTS.append({
            "msg": "down" if wparam in (WM_KEYDOWN, WM_SYSKEYDOWN) else "up",
            "vk": s.vkCode, "scan": s.scanCode,
            "injected": bool(s.flags & LLMHF_INJECTED),
            "flags": s.flags,
        })
    return u32.CallNextHookEx(0, code, wparam, lparam)


def pump(seconds):
    msg = wintypes.MSG()
    end = time.time() + seconds
    while time.time() < end:
        while u32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, PM_REMOVE):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.005)


def make_event(vk, down):
    return KeyEvent(vk=vk, scan=scan_of(vk), down=down, extended=vk in K.EXTENDED)


def run(args):
    if args.mode == "hid":
        cfg = {"mode": "hid", "backend": args.backend,
               "device": args.device, "port": args.port}
    else:
        cfg = {"mode": args.mode}

    print("Backend kuruluyor:", cfg)
    backend = build_backend(0, "fg", cfg)
    print("  ->", backend.describe(), "hardware_level=", backend.hardware_level)

    proc = HOOKPROC(hook_proc)
    hook = u32.SetWindowsHookExW(WH_KEYBOARD_LL, proc,
                                 k32.GetModuleHandleW(None), 0)
    if not hook:
        raise RuntimeError("Low-level hook kurulamadı (GetLastError=%s, hook=%r)" %
                           (ctypes.get_last_error(), hook))

    report = {"time": time.time(), "config": cfg, "backend": backend.describe(),
              "hardware_level": backend.hardware_level, "events": []}
    try:
        pump(0.3)
        EVENTS.clear()
        for vk in (0x41, 0x4B):          # A ve K
            backend.send(make_event(vk, True))
            pump(0.10)                   # hook geri çağrılarını sırayla teslim et
            backend.send(make_event(vk, False))
            pump(0.15)
        pump(0.5)
    finally:
        backend.release_all()
        backend.close()
        u32.UnhookWindowsHookEx(hook)

    report["events"] = list(EVENTS)
    report["injected_count"] = sum(1 for e in EVENTS if e["injected"])
    seen = {(e["msg"], e["vk"]) for e in EVENTS}
    expected = {("down", 0x41), ("up", 0x41), ("down", 0x4B), ("up", 0x4B)}
    report["ok"] = expected.issubset(seen) and report["injected_count"] == 0
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    with open(REPORT, "a", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False) + "\n")

    print("\nYakalanan olaylar:")
    for e in EVENTS:
        print("  %-4s vk=0x%02X scan=0x%02X injected=%s flags=0x%08X" %
              (e["msg"], e["vk"], e["scan"], e["injected"], e["flags"]))
    print("\nSonuç: %s | olay=%d injected=%d | rapor=%s" %
          ("OK" if report["ok"] else "BAŞARISIZ",
           len(EVENTS), report["injected_count"], REPORT))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="post", choices=["post", "sendinput", "hid"])
    ap.add_argument("--backend", default="interception",
                    choices=["interception", "vhid", "hardware"])
    ap.add_argument("--device", default="1")
    ap.add_argument("--port", default="COM3")
    sys.exit(run(ap.parse_args()))

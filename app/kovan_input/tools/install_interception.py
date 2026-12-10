# -*- coding: utf-8 -*-
"""Interception sürücü/DLL durum kontrolü ve kurulum yardımcısı.

Kullanım:
    python install_interception.py            # durum (JSON)
    python install_interception.py --install <installer_yolu>  # yönetici olarak kur
"""
import ctypes
import json
import os
import sys
import winreg

DLL = "interception.dll"
SERVICES = ("keyboard", "mouse")
CLASS_KEYS = {
    "keyboard": r"SYSTEM\CurrentControlSet\Control\Class\{4d36e96b-e325-11ce-bfc1-08002be10318}",
    "mouse": r"SYSTEM\CurrentControlSet\Control\Class\{4d36e96f-e325-11ce-bfc1-08002be10318}",
}
APP_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def dll_candidates():
    winsys = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32")
    paths = [
        os.path.join(APP_DIR, DLL),                 # uygulama yanında (önerilen)
        os.path.join(winsys, DLL),                  # installer buraya kopyalar
        os.path.join(os.path.dirname(winsys), "SysWOW64", DLL),
    ]
    for p in os.environ.get("PATH", "").split(os.pathsep):
        if p:
            paths.append(os.path.join(p, DLL))
    seen, out = set(), []
    for p in paths:
        k = p.lower()
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def find_dll():
    for p in dll_candidates():
        if os.path.isfile(p):
            try:
                ctypes.CDLL(p)
                return p, None
            except OSError as exc:
                return p, "DLL yüklendi ama bağımlılığı eksik/yanlış mimari: %s" % exc
    return None, "DLL bulunamadı"


class SERVICE_STATUS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulong) for n in (
        "dwServiceType", "dwCurrentState", "dwControlsAccepted",
        "dwWin32ExitCode", "dwServiceSpecificExitCode", "dwCheckPoint", "dwWaitHint")]


def _scm_state(name):
    """SCM'den sürücü servisinin çalışıp çalışmadığını sorar."""
    adv = ctypes.windll.advapi32
    adv.OpenSCManagerW.restype = ctypes.c_void_p
    adv.OpenSCManagerW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong]
    adv.OpenServiceW.restype = ctypes.c_void_p
    adv.OpenServiceW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong]
    adv.QueryServiceStatus.argtypes = [ctypes.c_void_p, ctypes.POINTER(SERVICE_STATUS)]
    adv.QueryServiceStatus.restype = ctypes.c_int
    adv.CloseServiceHandle.argtypes = [ctypes.c_void_p]
    adv.CloseServiceHandle.restype = ctypes.c_int
    scm = adv.OpenSCManagerW(None, None, 0x0001)  # SC_MANAGER_CONNECT
    if not scm:
        return None
    try:
        svc = adv.OpenServiceW(scm, name, 0x0004)  # SERVICE_QUERY_STATUS
        if not svc:
            return None
        try:
            st = SERVICE_STATUS()
            if adv.QueryServiceStatus(svc, ctypes.byref(st)):
                return {"state": st.dwCurrentState, "running": st.dwCurrentState == 4}
        finally:
            adv.CloseServiceHandle(svc)
    finally:
        adv.CloseServiceHandle(scm)
    return None


def driver_status():
    """Interception 'keyboard' ve 'mouse' filtre sürücülerini kontrol eder.

    Kurulum sonrası filtre kayıtları yazılır ama sürücüler reboot'ta yüklenir;
    bu yüzden 'installed' reboot öncesinde de true, 'running' ancak reboot
    sonrasında true olur.
    """
    result = {}
    for name in SERVICES:
        filtered = False
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, CLASS_KEYS[name]) as k:
                vals, _ = winreg.QueryValueEx(k, "UpperFilters")
                filtered = name in [str(v).lower() for v in vals]
        except OSError:
            pass
        scm = _scm_state(name)
        result[name] = {
            "filter_registered": filtered,
            "scm": scm,
            "running": bool(scm and scm["running"]),
        }
    installed = all(result[n]["filter_registered"] for n in SERVICES)
    running = all(result[n]["running"] for n in SERVICES)
    out = {"installed": installed, "running": running, "details": result}
    if installed and not running:
        out["error"] = "Filtreler kayıtlı; sürücüler reboot sonrası yüklenecek."
    elif not installed:
        out["error"] = "keyboard/mouse filtreleri bulunamadı; installer /install çalıştır."
    return out


def check():
    dll, dll_error = find_dll()
    drv = driver_status()
    bits = ctypes.sizeof(ctypes.c_void_p) * 8
    ready = bool(dll and not dll_error and drv["installed"] and drv["running"])
    if ready:
        hint = None
    elif drv.get("installed") and not drv.get("running"):
        hint = "Kurulum tamam — bilgisayarı yeniden başlatman yeterli."
    else:
        hint = ("install-interception.exe /install komutunu yönetici olarak çalıştır "
                "ve library\\x64\\interception.dll dosyasını %s yanına koy "
                "(mimari %d-bit olmalı)." % (APP_DIR, bits))
    return {"ready": ready, "python_bits": bits, "dll": dll,
            "dll_error": dll_error, "driver": drv, "hint": hint}


def install(installer, args="/install"):
    if not os.path.isfile(installer):
        raise SystemExit("Installer bulunamadı: %s" % installer)
    rc = ctypes.windll.shell32.ShellExecuteW(
        0, "runas", os.path.abspath(installer), args,
        os.path.dirname(os.path.abspath(installer)), 1)  # SW_SHOWNORMAL
    if int(rc) <= 32:
        raise SystemExit("Yükseltme başarısız (ShellExecute rc=%s)" % rc)
    return "Installer yönetici olarak başlatıldı. Kurulum sonrası yeniden başlat gerekir."


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--install":
        if len(sys.argv) < 3:
            raise SystemExit("Kullanım: install_interception.py --install <install-interception.exe yolu>")
        print(install(sys.argv[2]))
    else:
        print(json.dumps(check(), ensure_ascii=False, indent=2))

# -*- coding: utf-8 -*-
"""Panel + worker'ları temiz biçimde yeniden başlatır.

Sıra: worker'ları cmd.json ile durdur -> state.json/pid doğrula -> panel /api/quit
-> panel pid bitişini bekle -> start.exe ile paneli yeniden başlat -> panel_url.json
ve /api/state doğrulaması. Panel kapalıysa sadece başlatır.
"""
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.join(os.environ.get("LOCALAPPDATA", "."), "Kovan")
APP = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
START_EXE = os.path.join(os.path.dirname(APP), "start.exe")
URL_FILE = os.path.join(ROOT, "panel_url.json")

# Oturum sayısını kovan_core'den al (NUM_SESSIONS = 1); sabit 1..8 döngüsü yok.
sys.path.insert(0, APP)
import kovan_core as K  # noqa: E402


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def pid_alive(pid):
    if not pid:
        return False
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        return code.value == 259
    finally:
        k.CloseHandle(h)


def api(d, path, data=None):
    base = d["url"].split("?")[0].rstrip("/") + "/"
    req = urllib.request.Request(
        base + path,
        data=json.dumps(data or {}).encode(),
        headers={"X-Token": d["token"], "Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read() or b"{}")


def state_get(d):
    base = d["url"].split("?")[0].rstrip("/") + "/"
    req = urllib.request.Request(base + "api/state", headers={"X-Token": d["token"]})
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read())


def main():
    d = read_json(URL_FILE)
    if d and pid_alive(d.get("pid")):
        print("[1] Panel ayakta, worker'lar durduruluyor...")
        try:
            for s in state_get(d).get("sessions", []):
                st = read_json(os.path.join(ROOT, "sessions", str(s["n"]), "state.json"), {}) or {}
                if st.get("running") and pid_alive(st.get("pid")):
                    api(d, "api/session/%s/stop" % s["n"])
                    print("    oturum %s -> stop" % s["n"])
        except Exception as e:
            print("    state okuma hatası (devam):", e)

        print("[2] worker pid'lerinin bitmesi bekleniyor...")
        for n in range(1, K.NUM_SESSIONS + 1):
            p = os.path.join(ROOT, "sessions", str(n), "state.json")
            for _ in range(40):
                st = read_json(p, {}) or {}
                if not (st.get("running") and pid_alive(st.get("pid"))):
                    break
                time.sleep(0.25)
            st = read_json(p, {}) or {}
            print("    oturum %s: running=%s input=%s" %
                  (n, st.get("running"), st.get("input")))

        print("[3] Panel kapatılıyor...")
        try:
            api(d, "api/quit", {"stop_sessions": False})
        except Exception as e:
            print("    quit hatası (devam):", e)
        for _ in range(40):
            if not pid_alive(d.get("pid")):
                break
            time.sleep(0.25)
        print("    panel pid=%s alive=%s" % (d.get("pid"), pid_alive(d.get("pid"))))
    else:
        print("[0] Panel kapalı (yeniden başlatılacak).")

    try:
        os.remove(URL_FILE)
    except OSError:
        pass

    print("[4] Panel başlatılıyor: %s" % START_EXE)
    subprocess.Popen([START_EXE], cwd=os.path.dirname(START_EXE))

    print("[5] panel_url.json + /api/state bekleniyor...")
    for _ in range(80):
        d = read_json(URL_FILE)
        if d and pid_alive(d.get("pid")):
            try:
                st = state_get(d)
                print("    hazır: %d oturum, filter=%r" %
                      (len(st.get("sessions", [])), st.get("filter")))
                return 0
            except Exception:
                pass
        time.sleep(0.25)
    print("    HATA: panel 20 sn içinde hazır olmadı; logs\\panel.log içine bakın.")
    return 1


if __name__ == "__main__":
    sys.exit(main())

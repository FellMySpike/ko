# -*- coding: utf-8 -*-
"""
Kovan - ortak çekirdek.

* Parola / hesap bilgisi hiçbir yerde istenmez, okunmaz veya saklanmaz.
* Her oturumun kendi klasörü vardır:  %LOCALAPPDATA%\\Kovan\\sessions\\<n>\\
      config.json  panelin yazdığı ayarlar
      state.json   oturum işleminin yazdığı bağımsız durum kaydı
      cmd.json     panelden oturuma komut (stop)
      session.log  zaman damgalı işlem günlüğü (oturum yazar)
      events.log   panelin tespit ettiği olaylar (çökme, pencere kapanması...)
"""
import ctypes
import json
import logging
import os
import time
from logging.handlers import RotatingFileHandler

import win32con
import win32gui
import win32process

APP = "Kovan"
NUM_SESSIONS = 1
NUM_SKILLS = 8

ROOT = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP)
SESS_DIR = os.path.join(ROOT, "sessions")
LOG_DIR = os.path.join(ROOT, "logs")
PANEL_FILE = os.path.join(ROOT, "panel.json")
PANEL_LOG = os.path.join(LOG_DIR, "panel.log")
GENIE_FILE = os.path.join(ROOT, "genie.json")   # Knight Genie ayarları (mevcut panel.json'dan ayrı)

DEFAULTS = {
    "filter": "",
    "mode": "post",              # post = arka plan, fg = ön plan (sırayla odak)
    "input_mode": "post",        # post | sendinput | hid  (tuşların gönderim katmanı)
    "input_backend": "interception",  # hid modunda: interception
    "input_device": "1",         # interception klavye cihaz numarası
    "input_port": "COM3",        # hardware backend seri portu
    "k_up": "W", "k_down": "S", "k_left": "A", "k_right": "D",
    "target_key": "Z",
    "target_repeat": True,       # hedef tuşuna sürekli bas (canavarı sürekli seç)
    "target_interval": "0.3",    # sn, hedef tuşu basma aralığı
    "skill_delay": "900",        # ms
    "attack_max": "8",           # sn
    "loot_wait": "0.8",          # sn
    "loot_points": "0,40; -40,40; 40,40; 0,0",   # ekran merkezine göre px
    "loot_key": "",
    "return_on": True,           # loot sonrası yaklaşık konuma dön
    "return_wait": "1.5",        # sn
    "jitter": "3",               # dönüş noktasına eklenen sapma (px) - başlangıç noktasına yakın, farklı ama dipdibe değil
    "chest_on": True,            # kutu toplama açık/kapalı
    "chest_mode": "open",        # open = sadece aç, all = hepsini al, gold = sadece para
    "chest_key": "F",            # kutuyu açmak için basılacak tuş (varsayılan F)
    "chest_take_all": True,      # True = kutudaki her şeyi al; False = sadece para
    "chest_clicks": "3",         # kutu açıldıktan sonra yapılacak tıklama sayısı
    "chest_wait": "0.6",         # sn, kutu açılma bekleme
    "chest_points": "0,0",       # kutu için ekran merkezine göre px (loot noktalarından ayrı)
    "spread_min": "0.4", "spread_max": "1.0",
    "px_on": False,
    "px_x": "0", "px_y": "0", "px_color": "#C80000", "px_tol": "60",
    "win_w": "0", "win_h": "0",  # 0 = ekrana sığdır (döşeme)
}

def default_skill(i):
    return {"name": f"Skill {i + 1}", "key": "", "type": "attack", "on": False,
            "delay": "", "interval": "60", "unit": "sn", "pre": ""}


def default_pot(color):
    return {"on": False, "key": "", "below": "50", "cd": "3",
            "x1": "0", "x2": "0", "y": "0", "color": color, "tol": "40"}


def default_global():
    return {
        "plain_key": "R",
        "plain_only": False,      # yalnızca düz vuruş (skill atma)
        "skill_only": False,      # yalnızca skill at (düz vuruş karışmaz)
        "plain_mix": False,       # skillerin arasına düz vuruş sıkıştır
        "plain_hits": "1",        # her skillden sonra kaç düz vuruş
        "plain_delay": "0.5",     # sn, düz vuruşlar arası (0.5 = yarım saniye, 1 = 1 saniye, 0.1 = 0.1 saniye)
        "no_repeat": False,       # üst üste aynı skilli tekrar etme
        "skills": [default_skill(i) for i in range(NUM_SKILLS)],
        "pots": {"check": "500", "hp": default_pot("#C81E1E"), "mp": default_pot("#1E5AC8")},
        "chest_on": True,
        "chest_mode": "open",
        "chest_key": "F",
        "chest_take_all": True,
        "chest_clicks": "3",
        "chest_wait": "0.6",
        "chest_points": "0,0",
    }


SPECIAL = {"TAB": 0x09, "ENTER": 0x0D, "SPACE": 0x20, "ESC": 0x1B,
           "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28,
           "CTRL": 0x11, "SHIFT": 0x10, "ALT": 0x12}
EXTENDED = {0x25, 0x26, 0x27, 0x28}

DIRS = [("up",), ("up", "right"), ("right",), ("down", "right"),
        ("down",), ("down", "left"), ("left",), ("up", "left")]

k32 = ctypes.windll.kernel32 if hasattr(ctypes, "windll") else None
user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
try:  # 64-bit HANDLE değerleri kesilmesin
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
except Exception:
    pass


# ------------------------------------------------------------------ dosya / günlük
def session_dir(n):
    return os.path.join(SESS_DIR, str(n))


def sp(n, name):
    return os.path.join(session_dir(n), name)


def ensure_dirs():
    os.makedirs(LOG_DIR, exist_ok=True)
    for i in range(1, NUM_SESSIONS + 1):
        os.makedirs(session_dir(i), exist_ok=True)


def ts():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def read_json(path, default=None):
    for _ in range(3):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default
        except Exception:
            time.sleep(0.03)
    return default


def append_line(path, text):
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{ts()} {text}\n")
    except Exception:
        pass


def make_logger(name, path):
    lg = logging.getLogger(name)
    lg.setLevel(logging.INFO)
    if not lg.handlers:
        h = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
        lg.addHandler(h)
    return lg


def tail(path, max_bytes=40000):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


# ------------------------------------------------------------------ işlem / pencere
def set_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def pid_alive(pid):
    if not pid:
        return False
    h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def kill_pid(pid):
    h = k32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
    if h:
        k32.TerminateProcess(h, 1)
        k32.CloseHandle(h)


def window_info(hwnd):
    """Pencerenin açık/kapalı, donmuş, boyut ve konum bilgisi."""
    try:
        if not hwnd or not win32gui.IsWindow(hwnd):
            return {"open": False}
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        return {
            "open": True,
            "visible": bool(win32gui.IsWindowVisible(hwnd)),
            "minimized": bool(win32gui.IsIconic(hwnd)),
            "hung": bool(user32.IsHungAppWindow(hwnd)),
            "x": l, "y": t, "w": r - l, "h": b - t,
            "title": win32gui.GetWindowText(hwnd),
            "pid": win32process.GetWindowThreadProcessId(hwnd)[1],
        }
    except Exception:
        return {"open": False}


def find_windows(title_filter):
    found = []
    flt = title_filter.lower()

    def cb(h, _):
        if win32gui.IsWindowVisible(h) and flt in win32gui.GetWindowText(h).lower():
            found.append(h)

    win32gui.EnumWindows(cb, None)
    found.sort()
    return found


def focus(hwnd):
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        user32.keybd_event(0x12, 0, 0, 0)
        win32gui.SetForegroundWindow(hwnd)
        user32.keybd_event(0x12, 0, 2, 0)
        time.sleep(0.06)
    except Exception:
        pass


def pixel_screen(sx, sy):
    dc = win32gui.GetDC(0)
    try:
        c = win32gui.GetPixel(dc, sx, sy)
    finally:
        win32gui.ReleaseDC(0, dc)
    if c == -1:
        return None
    return (c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF)


def pixels_screen(points):
    dc = win32gui.GetDC(0)
    out = []
    try:
        for sx, sy in points:
            c = win32gui.GetPixel(dc, sx, sy)
            out.append(None if c == -1 else (c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF))
    finally:
        win32gui.ReleaseDC(0, dc)
    return out


def read_bar(hwnd, x1, x2, y, color, tol, n=24):
    """Bar boyunca n nokta örnekler; renk tutan noktaların oranı = doluluk yüzdesi.
    Hiç nokta tutmuyorsa (kalibrasyon yanlış / pencere örtülü / karakter ölü) None döner."""
    if x2 <= x1:
        return None
    pts = [win32gui.ClientToScreen(hwnd, (x1 + (x2 - x1) * i // (n - 1), y)) for i in range(n)]
    hits = sum(1 for px in pixels_screen(pts)
               if px and all(abs(a - b) <= tol for a, b in zip(px, color)))
    return round(hits * 100 / n) if hits else None


# ------------------------------------------------------------------ ayrıştırma
def vk_of(name):
    n = str(name).strip().upper()
    if n in SPECIAL:
        return SPECIAL[n]
    if n.startswith("F") and n[1:].isdigit():
        return 0x70 + int(n[1:]) - 1
    if len(n) == 1:
        return ord(n)
    raise ValueError(f"Geçersiz tuş: '{name}'")


def parse_color(s):
    s = str(s).strip().lstrip("#")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))

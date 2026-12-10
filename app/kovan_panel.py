# -*- coding: utf-8 -*-
"""
Kovan yönetim paneli = yalnızca 127.0.0.1'e bağlı küçük bir yerel sunucu + web arayüzü (web/index.html).
* Panel oyuna hiçbir giriş göndermez; oturum işlemlerini başlatır/izler ve pencereleri düzenler.
* Panel çökse veya kapansa oturum işlemleri bağımsız çalışmaya devam eder; panel yeniden açılınca bağlanır.
* Tüm API çağrıları rastgele oturum anahtarı (token) ister; yalnızca yerel makineden erişilir.
"""
import copy
import ctypes
from ctypes import wintypes
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import win32api
import win32con
import win32gui

import kovan_core as K

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
URL_FILE = os.path.join(K.ROOT, "panel_url.json")
EDGE_PROFILE = os.path.join(K.ROOT, "edge-profile")

STATUS_LABELS = {
    "idle": "Hazır", "starting": "Başlıyor", "running": "Çalışıyor", "stopped": "Durdu",
    "error": "Hata", "window_closed": "Pencere kapandı", "crashed": "Çöktü", "no_response": "Yanıt yok",
}

SESSION_KEYS = [k for k in K.DEFAULTS if k not in ("filter", "win_w", "win_h")]


def default_session():
    return {
        "hwnd": 0,
        "settings": {k: copy.deepcopy(K.DEFAULTS[k]) for k in SESSION_KEYS},
        "mask": [True] * K.NUM_SKILLS,     # bu oturumda hangi (global) skiller açık
    }


def norm_global(src, base=None):
    """Gelen global ayarı varsayılan şemaya oturtur (bilinmeyen anahtarlar atılır, skill listesi 8'e tamamlanır)."""
    out = copy.deepcopy(base if base is not None else K.default_global())
    if not isinstance(src, dict):
        return out
    for k in ("plain_key", "plain_hits", "plain_delay"):
        if k in src:
            out[k] = str(src[k])
    for k in ("plain_only", "skill_only", "plain_mix", "no_repeat", "chest_on", "chest_take_all"):
        if k in src:
            out[k] = bool(src[k])
    for i, sk in enumerate((src.get("skills") or [])[:K.NUM_SKILLS]):
        if isinstance(sk, dict):
            for a in out["skills"][i]:
                if a in sk:
                    out["skills"][i][a] = sk[a] if a == "on" else str(sk[a])
            out["skills"][i]["on"] = bool(out["skills"][i]["on"])
            if out["skills"][i]["type"] not in ("attack", "buff"):
                out["skills"][i]["type"] = "attack"
            if out["skills"][i]["unit"] not in ("sn", "dk"):
                out["skills"][i]["unit"] = "sn"
    pots = src.get("pots")
    if isinstance(pots, dict):
        if "check" in pots:
            out["pots"]["check"] = str(pots["check"])
        for kind in ("hp", "mp"):
            d = pots.get(kind)
            if isinstance(d, dict):
                for a in out["pots"][kind]:
                    if a in d:
                        out["pots"][kind][a] = bool(d[a]) if a == "on" else str(d[a])
    for k in ("chest_key", "chest_clicks", "chest_wait", "chest_points"):
        if k in src:
            out[k] = str(src[k])
    if "chest_mode" in src:
        out["chest_mode"] = str(src["chest_mode"])
    return out


class Hub:
    def __init__(self):
        K.ensure_dirs()
        self.lock = threading.RLock()
        self.plog = K.make_logger("kovan.panel", K.PANEL_LOG)
        self.filter = K.DEFAULTS["filter"]
        self.cfg = {n: default_session() for n in range(1, K.NUM_SESSIONS + 1)}
        self.glob = K.default_global()
        self.flags = {n: set() for n in self.cfg}
        self.last_poll = time.time()
        self.stop_srv = threading.Event()
        self.genie = K.read_json(K.GENIE_FILE, {}) or {}   # Genie ayarları (ayrı dosya)
        self.load()

    # ---------------------------------------------------------------- kalıcılık
    def load(self):
        d = K.read_json(K.PANEL_FILE, {}) or {}
        self.filter = d.get("filter", self.filter)
        for k, sd in (d.get("sessions") or {}).items():
            n = int(k)
            if n not in self.cfg:
                continue
            c = self.cfg[n]
            c["hwnd"] = int(sd.get("hwnd", 0))
            c["settings"].update({a: b for a, b in (sd.get("settings") or {}).items() if a in SESSION_KEYS})
            for i, v in enumerate((sd.get("mask") or [])[:K.NUM_SKILLS]):
                c["mask"][i] = bool(v)
        self.glob = norm_global(d.get("global"))
        for n in self.cfg:
            self.write_config(n)

    def save(self):
        with self.lock:
            try:
                K.write_json(K.PANEL_FILE, {"filter": self.filter, "global": self.glob,
                                            "sessions": {str(n): c for n, c in self.cfg.items()}})
            except Exception as e:
                self.plog.error("Panel ayarı kaydedilemedi: %s", e)

    def save_genie(self, data):
        """Genie ayarlarını kendi dosyasına yazar; mevcut panel.json'a dokunmaz."""
        with self.lock:
            try:
                merged = dict(self.genie or {})
                if isinstance(data, dict):
                    merged.update(data)
                self.genie = merged
                K.write_json(K.GENIE_FILE, merged)
            except Exception as e:
                self.plog.error("Genie ayarı kaydedilemedi: %s", e)
        return self.genie

    def write_config(self, n):
        c = self.cfg[n]
        try:
            K.write_json(K.sp(n, "config.json"), {"hwnd": c["hwnd"], "settings": c["settings"],
                                                  "mask": c["mask"], "global": self.glob})
        except Exception as e:
            self.plog.error("Config yazılamadı (oturum %s): %s", n, e)

    def event(self, n, msg):
        self.plog.warning("[Oturum %s] %s", n, msg)
        K.append_line(K.sp(n, "events.log"), msg)

    # ---------------------------------------------------------------- durum
    def is_running(self, n):
        st = K.read_json(K.sp(n, "state.json"), {}) or {}
        return bool(st.get("running")) and K.pid_alive(st.get("pid"))

    def evaluate(self, n):
        """state.json'u okur; çökme / yanıtsızlık tespiti yapar. Bu işlev izleme iş parçacığından çağrılır."""
        with self.lock:
            return self._evaluate(n)

    def _evaluate(self, n):
        st = K.read_json(K.sp(n, "state.json"), {}) or {}
        status = st.get("status", "idle")
        if st.get("running"):
            pid, age = st.get("pid"), time.time() - st.get("heartbeat", 0)
            if not K.pid_alive(pid):
                last = time.strftime("%H:%M:%S", time.localtime(st.get("heartbeat", time.time())))
                msg = (f"Beklenmedik kapanma: oturum işlemi (pid={pid}) sonlanmış; son sinyal {last}, "
                       f"son evre '{st.get('phase', '')}'")
                st.update(running=False, status="crashed", last_error=msg)
                K.write_json(K.sp(n, "state.json"), st)
                self.event(n, msg)
                status = "crashed"
            elif age > 10:
                status = "no_response"
                if "nr" not in self.flags[n]:
                    self.flags[n].add("nr")
                    self.event(n, f"Oturum işlemi {int(age)} sn'dir durum yazmıyor (yanıt yok)")
            else:
                self.flags[n].discard("nr")
        return st, status

    def snapshot(self):
        out = []
        for n in sorted(self.cfg):
            c = self.cfg[n]
            st, status = self.evaluate(n)
            out.append({
                "n": n, "status": status, "status_label": STATUS_LABELS.get(status, status),
                "running": bool(st.get("running")), "phase": st.get("phase", "") if st.get("running") else "",
                "kills": st.get("kills", 0), "started": st.get("started", 0), "pid": st.get("pid", 0),
                "last_error": st.get("last_error", "") if not st.get("running") else "",
                "hwnd": c["hwnd"], "window": K.window_info(c["hwnd"]),
                "skills": [{"i": i, "name": sk["name"] or f"Skill {i + 1}", "key": sk["key"], "type": sk["type"],
                            "on": bool(c["mask"][i])}
                           for i, sk in enumerate(self.glob["skills"]) if sk["on"] and sk["key"].strip()],
                "mode": c["settings"].get("mode", "post"), "input": st.get("input", ""),
                "genie": st.get("genie", ""),
                "hp": st.get("hp"), "mp": st.get("mp"),
                "plain": ("skill" if self.glob.get("skill_only") else "only" if self.glob["plain_only"] else "mix" if self.glob["plain_mix"] else ""),
            })
        return {"now": time.time(), "filter": self.filter, "sessions": out}

    def windows(self):
        res = []
        for h in K.find_windows(self.filter):
            wi = K.window_info(h)
            res.append({"hwnd": h, "title": wi.get("title", ""), "pid": wi.get("pid", 0)})
        return res

    def monitor_loop(self):
        while not self.stop_srv.is_set():
            try:
                for n in self.cfg:
                    self.evaluate(n)
                    self.watch_window(n)
            except Exception:
                self.plog.exception("İzleme hatası")
            self.stop_srv.wait(1.0)

    def hotkey_loop(self):
        """Global F11 kısayolu: çalışıyorsa durdur, durmuşsa başlat."""
        u32 = ctypes.windll.user32
        HOTKEY_ID = 1
        MOD_NOREPEAT = 0x4000
        VK_F11 = 0x7A
        WM_HOTKEY = 0x0312
        PM_REMOVE = 0x0001
        if not u32.RegisterHotKey(None, HOTKEY_ID, MOD_NOREPEAT, VK_F11):
            self.plog.warning("F11 global kısayolu kaydedilemedi (başka uygulama kullanıyor olabilir)")
            return
        self.plog.info("F11 global kısayolu aktif (başlat/durdur)")
        msg = wintypes.MSG()
        try:
            while not self.stop_srv.is_set():
                while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                        any_running = any(self.is_running(n) for n in self.cfg)
                        if any_running:
                            self.plog.info("[Hotkey F11] oturumlar durduruluyor")
                            self.stop_all()
                        else:
                            self.plog.info("[Hotkey F11] oturumlar başlatılıyor")
                            self.start_all()
                self.stop_srv.wait(0.05)
        finally:
            u32.UnregisterHotKey(None, HOTKEY_ID)

    def watch_window(self, n):
        """Panel arka planda da pencerenin açık/kapalı geçişini günlüğe yazar."""
        h = self.cfg[n]["hwnd"]
        if not h:
            return
        wi = K.window_info(h)
        if not wi.get("open"):
            if "wclosed" not in self.flags[n]:
                self.flags[n].add("wclosed")
                self.event(n, f"Pencere kapalı (hwnd={h})")
        else:
            self.flags[n].discard("wclosed")

    # ---------------------------------------------------------------- pencereler
    def scan(self):
        wins = self.windows()
        found = {w["hwnd"] for w in wins}
        with self.lock:
            used = {c["hwnd"] for c in self.cfg.values() if c["hwnd"] in found}
            free = [w["hwnd"] for w in wins if w["hwnd"] not in used]
            for n, c in self.cfg.items():
                if self.is_running(n) or c["hwnd"] in found:
                    continue
                c["hwnd"] = free.pop(0) if free else 0
                self.write_config(n)
            self.save()
        self.plog.info("Tarama: %d pencere bulundu", len(wins))
        return wins

    def pick(self, n, hwnd):
        hwnd = int(hwnd or 0)
        with self.lock:
            if hwnd and any(m != n and c["hwnd"] == hwnd for m, c in self.cfg.items()):
                return "Bu pencere başka bir oturuma bağlı."
            if self.is_running(n):
                return "Çalışan oturumun penceresi değiştirilemez; önce durdur."
            self.cfg[n]["hwnd"] = hwnd
            self.write_config(n)
            self.save()
        return None

    def set_window(self, n, x, y, w, h):
        hw = self.cfg[n]["hwnd"]
        if hw and win32gui.IsWindow(hw):
            if win32gui.IsIconic(hw):
                win32gui.ShowWindow(hw, win32con.SW_RESTORE)
            win32gui.SetWindowPos(hw, 0, int(x), int(y), int(w), int(h), win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
            self.plog.info("[Oturum %s] pencere ayarlandı: %s,%s %sx%s", n, x, y, w, h)

    def tile(self, cols=4, rows=2):
        sw, sh = win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1)
        cw, ch = sw // cols, sh // rows
        for n in sorted(self.cfg):
            hw = self.cfg[n]["hwnd"]
            if hw and win32gui.IsWindow(hw):
                i = n - 1
                self.set_window(n, (i % cols) * cw, (i // cols) * ch, cw, ch)

    def minimize(self, n, mini):
        hw = self.cfg[n]["hwnd"]
        if hw and win32gui.IsWindow(hw):
            win32gui.ShowWindow(hw, win32con.SW_MINIMIZE if mini else win32con.SW_RESTORE)

    def show(self, n):
        hw = self.cfg[n]["hwnd"]
        if hw and win32gui.IsWindow(hw):
            K.focus(hw)

    # ---------------------------------------------------------------- ayar
    def set_config(self, n, data, copy_all=False):
        with self.lock:
            targets = [m for m in self.cfg if m != n] if copy_all else [n]
            for m in ([n] + targets if copy_all else [n]):
                c = self.cfg[m]
                for k, v in (data.get("settings") or {}).items():
                    if k in SESSION_KEYS:
                        c["settings"][k] = v
                self.write_config(m)
            self.save()

    def toggle_skill(self, n, i, on):
        with self.lock:
            self.cfg[n]["mask"][i] = bool(on)
            self.write_config(n)
            self.save()

    def set_global(self, data):
        with self.lock:
            self.glob = norm_global(data, self.glob)
            for n in self.cfg:
                self.write_config(n)
            self.save()

    def read_bars(self, n):
        hw = self.cfg[n]["hwnd"]
        if not hw or not win32gui.IsWindow(hw):
            return {"hp": None, "mp": None, "error": "Pencere yok"}
        out = {}
        for kind in ("hp", "mp"):
            c = self.glob["pots"][kind]
            try:
                out[kind] = K.read_bar(hw, int(c["x1"]), int(c["x2"]), int(c["y"]), K.parse_color(c["color"]), int(c["tol"]))
            except Exception:
                out[kind] = None
        return out

    # ---------------------------------------------------------------- oturum işlemleri
    def spawn(self, n):
        cmd = [sys.executable, os.path.join(HERE, "start.py"), "--worker", str(n)]
        return subprocess.Popen(cmd, cwd=HERE, creationflags=0x00000008 | 0x00000200,  # DETACHED | NEW_PROCESS_GROUP
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, close_fds=True)

    def start(self, n):
        h = self.cfg[n]["hwnd"]
        if not h or not win32gui.IsWindow(h):
            return "Önce geçerli bir pencere seç."
        if self.is_running(n):
            return None
        with self.lock:
            self.write_config(n)
            try:
                os.remove(K.sp(n, "cmd.json"))
            except OSError:
                pass
            self.flags[n] = set()
            try:
                p = self.spawn(n)
            except Exception as e:
                self.event(n, f"İşlem başlatılamadı: {e}")
                return f"İşlem başlatılamadı: {e}"
            K.write_json(K.sp(n, "state.json"), {"session": n, "pid": p.pid, "running": True, "status": "starting",
                                                 "phase": "", "kills": 0, "started": time.time(),
                                                 "heartbeat": time.time(), "hwnd": h, "window": {}, "last_error": ""})
        self.plog.info("[Oturum %s] başlatıldı (pid=%s, hwnd=%s)", n, p.pid, h)
        return None

    def stop(self, n):
        st = K.read_json(K.sp(n, "state.json"), {}) or {}
        pid = st.get("pid")
        if not (st.get("running") and K.pid_alive(pid)):
            return
        K.write_json(K.sp(n, "cmd.json"), {"cmd": "stop", "t": time.time()})
        self.plog.info("[Oturum %s] durdurma komutu gönderildi", n)
        threading.Timer(6.0, self.force_stop, (n, pid)).start()

    def force_stop(self, n, pid):
        st = K.read_json(K.sp(n, "state.json"), {}) or {}
        if st.get("pid") == pid and K.pid_alive(pid):
            K.kill_pid(pid)
            st.update(running=False, status="stopped", phase="")
            K.write_json(K.sp(n, "state.json"), st)
            self.event(n, f"Oturum 6 sn içinde durmadı, işlem sonlandırıldı (pid={pid})")

    def start_all(self):
        def run():
            for n in sorted(self.cfg):
                self.start(n)
                time.sleep(0.35)
        threading.Thread(target=run, daemon=True).start()

    def stop_all(self):
        for n in self.cfg:
            self.stop(n)

    # ---------------------------------------------------------------- günlük
    def logs(self, src):
        if src == "panel":
            return K.tail(K.PANEL_LOG)
        n = int(src)
        text = K.tail(K.sp(n, "session.log"))
        ev = K.tail(K.sp(n, "events.log"), 8000)
        return text + ("\n--- panel olayları ---\n" + ev if ev else "")

    def sample(self):
        time.sleep(3)
        x, y = win32gui.GetCursorPos()
        top = win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), 2)
        cx, cy = win32gui.ScreenToClient(top, (x, y))
        p = K.pixel_screen(x, y) or (200, 0, 0)
        return {"x": cx, "y": cy, "color": "#%02X%02X%02X" % p}


# ---------------------------------------------------------------- HTTP
def make_handler(hub, token, origin):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _ok(self):
            host_ok = self.headers.get("Host", "") == origin.split("//")[1]
            org = self.headers.get("Origin")
            return host_ok and (org is None or org == origin)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if not self._ok():
                return self._send(403, {"error": "forbidden"})
            if u.path == "/":
                if q.get("t", [""])[0] != token:
                    return self._send(403, b"Gecersiz oturum anahtari. Kovan'i start.exe ile acin.", "text/plain; charset=utf-8")
                with open(os.path.join(WEB, "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if self.headers.get("X-Token") != token:
                return self._send(403, {"error": "token"})
            try:
                if u.path == "/api/state":
                    hub.last_poll = time.time()
                    return self._send(200, hub.snapshot())
                if u.path == "/api/windows":
                    return self._send(200, hub.windows())
                if u.path == "/api/hid":
                    # Interception DLL + filtre sürücüsü durumunu panel üstünde göster.
                    from kovan_input.tools.install_interception import check as hid_check
                    return self._send(200, hid_check())
                if u.path == "/api/config":
                    n = int(q["n"][0])
                    return self._send(200, hub.cfg[n])
                if u.path == "/api/global":
                    return self._send(200, hub.glob)
                if u.path == "/api/genie":
                    return self._send(200, hub.genie or {})
                if u.path == "/api/logs":
                    return self._send(200, {"text": hub.logs(q["src"][0])})
            except Exception as e:
                hub.plog.exception("API GET hatası")
                return self._send(500, {"error": str(e)})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._ok() or self.headers.get("X-Token") != token:
                return self._send(403, {"error": "forbidden"})
            try:
                ln = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(ln) or b"{}") if ln else {}
                p = urlparse(self.path).path.strip("/").split("/")  # api/<a>/<b>...
                err = None
                if p[1] == "scan":
                    return self._send(200, {"windows": hub.scan()})
                if p[1] == "sample":
                    return self._send(200, hub.sample())
                if p[1] == "global":
                    hub.set_global(data)
                    return self._send(200, {"ok": True, "global": hub.glob})
                if p[1] == "genie":
                    return self._send(200, {"ok": True, "genie": hub.save_genie(data)})
                if p[1] == "all":
                    {"start": hub.start_all, "stop": hub.stop_all, "tile": hub.tile,
                     "minimize": lambda: [hub.minimize(n, True) for n in hub.cfg],
                     "restore": lambda: [hub.minimize(n, False) for n in hub.cfg]}[p[2]]()
                elif p[1] == "quit":
                    if data.get("stop_sessions"):
                        hub.stop_all()
                    self._send(200, {"ok": True})
                    hub.stop_srv.set()
                    return
                elif p[1] == "filter":
                    hub.filter = str(data.get("filter", hub.filter))
                    hub.save()
                elif p[1] == "session":
                    n, act = int(p[2]), p[3]
                    if act == "start":
                        err = hub.start(n)
                    elif act == "stop":
                        hub.stop(n)
                    elif act == "pick":
                        err = hub.pick(n, data.get("hwnd"))
                    elif act == "show":
                        hub.show(n)
                    elif act == "minimize":
                        hub.minimize(n, True)
                    elif act == "restore":
                        hub.minimize(n, False)
                    elif act == "window":
                        hub.set_window(n, data["x"], data["y"], data["w"], data["h"])
                    elif act == "skill":
                        hub.toggle_skill(n, int(data["i"]), data["on"])
                    elif act == "bars":
                        return self._send(200, hub.read_bars(n))
                    elif act == "config":
                        hub.set_config(n, data, copy_all=bool(data.get("copy_all")))
                    else:
                        return self._send(404, {"error": "not found"})
                else:
                    return self._send(404, {"error": "not found"})
                self._send(200, {"ok": err is None, "error": err})
            except Exception as e:
                hub.plog.exception("API POST hatası")
                self._send(500, {"ok": False, "error": str(e)})

    return H


# ---------------------------------------------------------------- tarayıcı penceresi
def find_browser():
    pf = [os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "")]
    cands = []
    for base in pf:
        cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for base in pf:
        cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def open_window(url):
    exe = find_browser()
    if exe:
        try:
            return subprocess.Popen([exe, f"--app={url}", "--window-size=1360,900", f"--user-data-dir={EDGE_PROFILE}",
                                     "--no-first-run", "--no-default-browser-check"])
        except Exception:
            pass
    import webbrowser
    webbrowser.open(url)
    return None


def existing_instance():
    d = K.read_json(URL_FILE, None)
    if not d or not K.pid_alive(d.get("pid")):
        return None
    try:
        req = urllib.request.Request(d["url"].split("?")[0] + "api/state", headers={"X-Token": d["token"]})
        urllib.request.urlopen(req, timeout=2).read()
        return d["url"]
    except Exception:
        return None


def main():
    K.ensure_dirs()
    K.set_dpi_aware()
    url = existing_instance()
    if url:                       # panel zaten çalışıyor -> yalnızca pencereyi aç
        open_window(url)
        return
    hub = Hub()
    token = secrets.token_hex(16)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    origin = f"http://127.0.0.1:{srv.server_address[1]}"
    srv.RequestHandlerClass = make_handler(hub, token, origin)
    srv.daemon_threads = True
    url = f"{origin}/?t={token}"
    K.write_json(URL_FILE, {"url": url, "token": token, "pid": os.getpid()})
    hub.plog.info("Panel açıldı: %s", origin)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=hub.monitor_loop, daemon=True).start()
    threading.Thread(target=hub.hotkey_loop, daemon=True).start()
    proc = open_window(url)

    closed_at = None
    while not hub.stop_srv.is_set():
        time.sleep(1)
        idle = time.time() - hub.last_poll
        if proc is not None:
            if proc.poll() is not None:                 # arayüz penceresi (X) kapatıldı
                closed_at = closed_at or time.time()
                if time.time() - closed_at > 10 and idle > 10:
                    hub.stop_all()                      # X ile kapanınca oturumları da durdur
                    time.sleep(1.0)                     # stop komutunun işlenmesi için kısa bekleme
                    break
            else:
                closed_at = None
        elif idle > 600:                                # varsayılan tarayıcı: 10 dk istek yoksa çık
            break
    hub.stop_srv.set()
    if proc is not None and proc.poll() is None:
        proc.terminate()
    hub.plog.info("Panel kapandı (oturum işlemleri çalışmaya devam eder)")
    try:
        os.remove(URL_FILE)
    except OSError:
        pass
    srv.shutdown()

# -*- coding: utf-8 -*-
"""
Kovan oturum işçisi. Her oturum ayrı bir işlemdir; panel çökse bile çalışmaya devam eder.
Oyun belleğine dokunmaz: yalnızca seçili pencerenin (hwnd) tuş/fare mesajlarını kullanır.
"""
import os
import random
import sys
import time
from contextlib import contextmanager

import win32api
import win32con
import win32event
import win32gui

import kovan_core as K
from kovan_input import KeyEvent, build_backend
from kovan_input.keys import scan_of


class StopRequested(Exception):
    pass


class WindowGone(Exception):
    pass


# ------------------------------------------------------------------ giriş
class Sender:
    """Klavye: seçilebilir backend. Fare: eski Win32 yolunda kalır."""

    def __init__(self, hwnd, mode, mutex, input_cfg=None):
        self.hwnd, self.mutex = hwnd, mutex
        self.mode = mode
        self.input_cfg = dict(input_cfg or {})
        self.backend = build_backend(self.hwnd, self.mode, self.input_cfg)
        if self.backend.needs_foreground:
            # HID / SendInput odaktaki pencereye gider.
            self.mode = "fg"

    def reconfigure(self, mode, input_cfg):
        cfg = dict(input_cfg or {})
        if mode == self.mode and cfg == self.input_cfg:
            return
        self.backend.close()
        self.input_cfg = cfg
        self.backend = build_backend(self.hwnd, mode, cfg)
        self.mode = "fg" if self.backend.needs_foreground else mode

    @contextmanager
    def session(self):
        """Ön plan modunda 8 işlem arasında ortak kilit (aynı anda tek pencere odakta)."""
        if self.mode == "fg":
            got = win32event.WaitForSingleObject(self.mutex, 15000) in (0, 0x80)
            try:
                K.focus(self.hwnd)
                yield
            finally:
                if got:
                    win32event.ReleaseMutex(self.mutex)
        else:
            yield

    def _event(self, vk, down):
        return KeyEvent(vk=int(vk), scan=scan_of(vk), down=down,
                        extended=int(vk) in K.EXTENDED)

    def down(self, vk):
        self.backend.send(self._event(vk, True))

    def up(self, vk):
        self.backend.send(self._event(vk, False))

    def release_all(self):
        self.backend.release_all()

    def close(self):
        self.backend.close()

    def describe(self):
        return self.backend.describe()

    def tap(self, vk, hold=0.05):
        self.down(vk)
        time.sleep(hold)
        self.up(vk)

    def hold(self, vks, seconds, sleep_fn):
        for v in vks:
            self.down(v)
        try:
            sleep_fn(seconds)
        finally:
            for v in vks:
                self.up(v)

    def click(self, x, y, right=True):
        x, y = max(0, int(x)), max(0, int(y))
        if self.mode == "post":
            lp = win32api.MAKELONG(x, y)
            d, u, mk = ((win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.MK_RBUTTON) if right
                        else (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON))
            win32gui.PostMessage(self.hwnd, win32con.WM_MOUSEMOVE, 0, lp)
            win32gui.PostMessage(self.hwnd, d, mk, lp)
            time.sleep(0.05)
            win32gui.PostMessage(self.hwnd, u, 0, lp)
        else:
            sx, sy = win32gui.ClientToScreen(self.hwnd, (x, y))
            win32api.SetCursorPos((sx, sy))
            time.sleep(0.05)
            d, u = ((win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP) if right
                    else (win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP))
            win32api.mouse_event(d, 0, 0, 0, 0)
            time.sleep(0.05)
            win32api.mouse_event(u, 0, 0, 0, 0)


# ------------------------------------------------------------------ işçi
class Worker:
    def __init__(self, n):
        K.ensure_dirs()
        self.n = n
        self.log = K.make_logger(f"kovan.s{n}", K.sp(n, "session.log"))
        self.cfg, self.cfg_mtime, self.p = {}, 0, None
        self.genie = {}          # Knight Genie ayarları (genie.json; yoksa mevcut davranış)
        self.next_support = 0.0
        self.next_support_timers = {}   # support zamanlayıcıları (wolf ikili/tekli vb.)
        self.support_timer_sig = {}     # ayar değişince sayacı yenilemek için
        self.next_recovery = 0.0        # attack > recovery tuşu
        self.next_hp = 0.0
        self.next_mp = 0.0
        self.hwnd, self.kills, self.s = 0, 0, None
        self.last_tick, self.hung_logged = 0.0, False
        self.buff_last, self.next_pot = {}, 0.0
        self.next_target = 0.0
        self.pot_until = {"hp": 0.0, "mp": 0.0}
        self.pot_warned = {"hp": False, "mp": False}
        self.last_skill = None
        self.home = None   # başlangıç konumu (loot sonrası buraya yakın dönülür)
        self.mutex = win32event.CreateMutex(None, False, "Local\\KovanFg")
        self.state = {"session": n, "pid": os.getpid(), "running": True, "status": "starting",
                      "phase": "", "kills": 0, "started": time.time(), "heartbeat": time.time(),
                      "hwnd": 0, "window": {}, "last_error": "", "hp": None, "mp": None,
                       "input": ""}

    # ---- durum
    def save(self):
        self.state["heartbeat"] = time.time()
        self.state["kills"] = self.kills
        try:
            g = self.genie
            if not g or not g.get("genie_enabled", True):
                self.state["genie"] = "Genie kapalı"
            else:
                n = len(self.genie_keys("attack")) if g.get("attack_mode") else 0
                self.state["genie"] = "Genie aktif · %d attack tuşu" % n
        except Exception:
            self.state["genie"] = ""
        try:
            K.write_json(K.sp(self.n, "state.json"), self.state)
        except Exception:
            pass

    def set(self, status=None, phase=None, **kw):
        if status:
            self.state["status"] = status
        if phase is not None:
            self.state["phase"] = phase
        self.state.update(kw)
        self.save()

    # ---- ayar
    def load_cfg(self):
        path = K.sp(self.n, "config.json")
        try:
            m = os.path.getmtime(path)
        except OSError:
            return
        if m == self.cfg_mtime:
            return
        c = K.read_json(path)
        if not c:
            return
        try:
            self.cfg = c
            self.p = self.parse(c)
            self.cfg_mtime = m
            if self.s:
                self.s.reconfigure(self.p["mode"], self.p["input"])
                self.state["input"] = self.s.describe()
        except Exception as e:
            self.cfg_mtime = m
            self.log.error("Ayar hatası (önceki ayar kullanılıyor): %s", e)

    @staticmethod
    def _opt_vk(v):
        return K.vk_of(v) if str(v).strip() else None

    @staticmethod
    def parse(c):
        s = dict(K.DEFAULTS)
        s.update(c.get("settings", {}))
        inp = {
            "mode": str(s.get("input_mode", "post")).strip().lower(),
            "backend": str(s.get("input_backend", "interception")).strip().lower(),
            "device": str(s.get("input_device", "1")).strip(),
            "port": str(s.get("input_port", "COM3")).strip(),
        }
        focus = "fg" if (inp["mode"] in ("hid", "sendinput") or s.get("mode") == "fg") else "post"
        g = c.get("global") or K.default_global()
        mask = c.get("mask") or [True] * K.NUM_SKILLS
        pts = []
        for part in str(s["loot_points"]).split(";"):
            if part.strip():
                a, b = part.split(",")
                pts.append((int(a), int(b)))
        pts_chest = []
        for part in str(s.get("chest_points", "0,0")).split(";"):
            if part.strip():
                a, b = part.split(",")
                pts_chest.append((int(a), int(b)))

        attack, buffs = [], []
        for i, x in enumerate(g.get("skills", [])):
            if not x.get("on") or not str(x.get("key", "")).strip():
                continue
            if i < len(mask) and not mask[i]:
                continue
            item = {"i": i, "name": x.get("name") or f"Skill {i + 1}", "vk": K.vk_of(x["key"]),
                    "delay": float(x["delay"]) / 1000.0 if str(x.get("delay", "")).strip() else None,
                    "pre": Worker._opt_vk(x.get("pre", ""))}
            if x.get("type") == "buff":
                iv = float(x.get("interval") or 60) * (60.0 if x.get("unit") == "dk" else 1.0)
                item["interval"] = max(1.0, iv)
                buffs.append(item)
            else:
                attack.append(item)

        pots = g.get("pots", {})
        def pot(k):
            d = pots.get(k, {})
            return {"on": bool(d.get("on")) and bool(str(d.get("key", "")).strip()),
                    "key": Worker._opt_vk(d.get("key", "")), "below": int(d.get("below", 50)),
                    "cd": float(d.get("cd", 3)), "x1": int(d.get("x1", 0)), "x2": int(d.get("x2", 0)),
                    "y": int(d.get("y", 0)), "color": K.parse_color(d.get("color", "#C81E1E")),
                    "tol": int(d.get("tol", 40))}

        return {
            "mode": focus,
            "input": inp,
            "move": {"up": K.vk_of(s["k_up"]), "down": K.vk_of(s["k_down"]),
                     "left": K.vk_of(s["k_left"]), "right": K.vk_of(s["k_right"])},
            "target": Worker._opt_vk(s["target_key"]),
            "target_repeat": bool(s.get("target_repeat", True)),
            "target_interval": max(0.05, float(s.get("target_interval", 0.3))),
            "delay": float(s["skill_delay"]) / 1000.0,
            "attack_max": float(s["attack_max"]),
            "loot_wait": float(s["loot_wait"]),
            "points": pts,
            "loot_key": Worker._opt_vk(s["loot_key"]),
            "return_on": bool(s.get("return_on")),
            "return_wait": float(s["return_wait"]),
            "jitter": max(0, int(s["jitter"])),
            "smin": float(s["spread_min"]), "smax": float(s["spread_max"]),
            "px_on": bool(s.get("px_on")),
            "px": (int(s["px_x"]), int(s["px_y"])),
            "px_color": K.parse_color(s["px_color"]),
            "px_tol": int(s["px_tol"]),
            "attack": attack, "buffs": buffs,
            "plain_key": Worker._opt_vk(g.get("plain_key", "R")),
            "plain_only": bool(g.get("plain_only")),
            "skill_only": bool(g.get("skill_only")),
            "plain_mix": bool(g.get("plain_mix")),
            "plain_hits": max(1, int(g.get("plain_hits", 1))),
            "plain_delay": max(0.0, float(g.get("plain_delay", 0.5))),  # saniye (0.5 = yarım sn)
            "no_repeat": bool(g.get("no_repeat")),
            "pot_check": max(0.2, float(pots.get("check", 500)) / 1000.0),
            "hp": pot("hp"), "mp": pot("mp"),
            "chest_on": bool(s.get("chest_on")),
            "chest_mode": str(g.get("chest_mode", "open")),
            "chest_key": Worker._opt_vk(g.get("chest_key", "F")),
            "chest_take_all": bool(g.get("chest_take_all")),
            "chest_clicks": max(0, int(g.get("chest_clicks", 3))),
            "chest_wait": max(0.0, float(g.get("chest_wait", 0.6))),
            "chest_points": pts_chest,
        }

    # ---- zamanlama / kontrol noktası
    def tick(self):
        now = time.time()
        if now - self.last_tick < 0.5:
            return
        self.last_tick = now
        cmd = K.read_json(K.sp(self.n, "cmd.json"), {}) or {}
        if cmd.get("cmd") == "stop":
            raise StopRequested()
        self.load_cfg()
        # Genie ayarları her 0.5 saniyede bir yeniden okunur (panelde anında değişsin).
        try:
            g = K.read_json(K.GENIE_FILE, {})
            if isinstance(g, dict):
                self.genie = g
        except Exception:
            pass
        info = K.window_info(self.hwnd)
        self.state["window"] = info
        if not info.get("open"):
            raise WindowGone()
        if info.get("hung") and not self.hung_logged:
            self.hung_logged = True
            self.log.warning("Oyun penceresi yanıt vermiyor (hwnd=%s)", self.hwnd)
        elif not info.get("hung") and self.hung_logged:
            self.hung_logged = False
            self.log.info("Oyun penceresi tekrar yanıt veriyor")
        self.save()

    def sleep(self, sec):
        end = time.time() + sec
        while time.time() < end:
            self.tick()
            time.sleep(max(0.0, min(0.05, end - time.time())))

    def tap(self, vk):
        with self.s.session():
            self.s.tap(vk)

    def genie_keys(self, group):
        """Genie slotlarından açık olan tuşları VK listesi olarak döndürür."""
        out = []
        for s in (self.genie.get(group + "_slots") or []):
            if not isinstance(s, dict) or not s.get("on"):
                continue
            k = str(s.get("key", "")).strip().upper()
            if not k:
                continue
            try:
                out.append(K.vk_of(k))
            except ValueError:
                continue
        return out

    def genie_potion(self, kind):
        """HP/MP pot tuşu: seçilen saniyede bir (veya aralıkta rastgele) basar.

        Yüzde barı entegrasyonu için altyapı hazır: bar okunabilirse eşik
        altına inince de basar (bar işlevi ileride tamamlanacak).
        """
        d = self.genie.get(kind + "_potion") or {}
        k = str(d.get("key", "")).strip().upper()
        if not k:
            return
        try:
            vk = K.vk_of(k)
        except ValueError:
            return
        now = time.time()
        attr = "next_" + kind
        interval = int(d.get("interval", 0) or 0)
        due = False
        if interval > 0 and now >= getattr(self, attr, 0):
            if d.get("random"):
                bits = str(d.get("range", "5-7")).split("-")
                try:
                    lo, hi = int(bits[0]), int(bits[1])
                except (ValueError, IndexError):
                    lo, hi = 5, 7
                lo, hi = max(1, lo), max(lo, hi)
                setattr(self, attr, now + interval + random.uniform(lo, hi))
            else:
                setattr(self, attr, now + interval)
            due = True
        if due:
            self.tap(vk)
            return
        # Bar entegrasyonu (gelecek): yüzde okunabiliyorsa eşik altında bas.
        pct = self.state.get("hp" if kind == "hp" else "mp")
        default = 75 if kind == "hp" else 30
        threshold = float(self.genie.get(kind + "_potion_at", default) or default)
        if pct is not None and pct <= threshold and now >= getattr(self, attr, 0):
            setattr(self, attr, now + max(1.0, interval or 1.0))
            self.tap(vk)

    def genie_recovery(self):
        """Attack > Recovery mode yanındaki tuş.

        "Use recovery skill at %" eşiği ve mevcut HP yüzdesi kullanılır.
        Barın kendisini okuma işlevi ileride tamamlanacak; şimdi mevcut
        HP verisi (check_pots / state['hp']) varsa ona göre basılır.
        """
        k = str(self.genie.get("recovery_key", "") or "").strip().upper()
        if not k:
            return
        try:
            vk = K.vk_of(k)
        except ValueError:
            return
        pct = self.state.get("hp")
        if pct is None:
            return                      # bar okunamıyorsa basma (işlev sonra)
        try:
            threshold = float(self.genie.get("use_recovery_skill_at", 65) or 65)
        except (TypeError, ValueError):
            threshold = 65.0
        if pct > threshold:
            return
        now = time.time()
        if now < self.next_recovery:
            return
        self.next_recovery = now + 3.0   # aynı eşik altında 3 sn'de bir
        self.tap(vk)
        self.log.info("Recovery tuşu basıldı (%s, HP %%%d <= %%%d)", k, pct, threshold)

    def genie_support_timers(self):
        """Support: wolf ikili/tekli defans + ek tuş için dakika/saniye zamanlayıcı."""
        now = time.time()
        for i, d in enumerate(self.genie.get("support_timers") or []):
            if not isinstance(d, dict) or not d.get("on"):
                continue
            k = str(d.get("key", "") or "").strip().upper()
            if not k:
                continue
            try:
                vk = K.vk_of(k)
            except ValueError:
                continue
            try:
                minutes = max(0, min(3, int(d.get("minute", 0) or 0)))
                seconds = max(0, min(59, int(d.get("second", 0) or 0)))
            except (TypeError, ValueError):
                minutes = seconds = 0
            sig = (k, minutes, seconds, bool(d.get("random")), str(d.get("range", "5-7")))
            if self.support_timer_sig.get(i) != sig:
                self.support_timer_sig[i] = sig
                self.next_support_timers.pop(i, None)
            base = float(minutes * 60 + seconds)
            delay = None
            if d.get("random"):
                bits = str(d.get("range", "5-7")).split("-")
                try:
                    lo, hi = int(bits[0]), int(bits[1])
                except (ValueError, IndexError):
                    lo, hi = 5, 7
                lo, hi = max(1, lo), max(lo, hi)
                delay = base + random.uniform(lo, hi)
            elif base > 0:
                delay = base
            if delay is None or now < self.next_support_timers.get(i, 0):
                continue
            self.next_support_timers[i] = now + delay
            self.tap(vk)
            self.log.info("Support tuşu %d basıldı (%s, %.1f sn)", i + 1, k, delay)

    def genie_duties(self):
        """Genie recovery / support tuşları. Kapalıysa hiçbir şey yapmaz."""
        g = self.genie
        if not g or not g.get("genie_enabled", True):
            return
        if g.get("recovery_mode"):
            self.genie_potion("hp")
            self.genie_potion("mp")
            self.genie_recovery()

        # Support: 2. skill otomatik kullanımı (açık slotlar, 60 sn aralıkla).
        if g.get("support_2nd_skill"):
            skeys = self.genie_keys("support")
            now = time.time()
            if skeys and now >= self.next_support:
                self.next_support = now + 60.0
                for vk in skeys:
                    self.tap(vk)
        # Wolf ikili/tekli defans ve ek destek tuşları (kendi dakika/saniye aralıkları).
        self.genie_support_timers()

    def move(self, dirs, sec):
        vks = [self.p["move"][d] for d in dirs]
        with self.s.session():
            self.s.hold(vks, sec, self.sleep)

    def has_target(self):
        p = self.p
        sx, sy = win32gui.ClientToScreen(self.hwnd, p["px"])
        px = K.pixel_screen(sx, sy)
        if px is None:
            return True
        return all(abs(a - b) <= p["px_tol"] for a, b in zip(px, p["px_color"]))

    # ---- arka plan görevleri: buff zamanlayıcıları ve can/mana pot (güvenli noktalarda çağrılır)
    def duties(self):
        p = self.p
        now = time.time()
        self.genie_duties()
        if p["target_repeat"] and p["target"] and now >= self.next_target:
            self.next_target = now + p["target_interval"]
            self.tap(p["target"])
        if now >= self.next_pot and (p["hp"]["on"] or p["mp"]["on"]):
            self.next_pot = now + p["pot_check"]
            self.check_pots()
        for b in p["buffs"]:
            last = self.buff_last.get(b["i"])
            if last is None or time.time() - last >= b["interval"]:
                self.cast_buff(b)

    def cast_buff(self, b):
        self.set(phase=f"buff: {b['name']}")
        with self.s.session():
            if b["pre"]:
                self.s.tap(b["pre"])
                time.sleep(0.15)
            self.s.tap(b["vk"])
        self.buff_last[b["i"]] = time.time()
        self.log.info("Buff basıldı: %s", b["name"])
        self.sleep(b["delay"] if b["delay"] is not None else max(self.p["delay"], 0.8))

    def check_pots(self):
        for kind in ("hp", "mp"):
            c = self.p[kind]
            if not c["on"]:
                self.state[kind] = None
                continue
            pct = K.read_bar(self.hwnd, c["x1"], c["x2"], c["y"], c["color"], c["tol"])
            self.state[kind] = pct
            if pct is None:
                if not self.pot_warned[kind]:
                    self.pot_warned[kind] = True
                    self.log.warning("%s barı okunamadı (kalibrasyon / pencere örtülü / karakter ölü?) - pot basılmıyor", kind.upper())
                continue
            self.pot_warned[kind] = False
            if pct <= c["below"] and time.time() >= self.pot_until[kind]:
                self.tap(c["key"])
                self.pot_until[kind] = time.time() + c["cd"]
                self.log.info("%s %%%d <= %%%d -> pot basıldı", kind.upper(), pct, c["below"])

    # ---- saldırı
    def pick_skill(self):
        pool = self.p["attack"]
        if not pool:
            return None
        if self.p["no_repeat"] and len(pool) > 1 and self.last_skill is not None:
            pool = [x for x in pool if x["i"] != self.last_skill] or pool
        sk = random.choice(pool)          # tam rastgele: her seferinde bağımsız seçim
        self.last_skill = sk["i"]
        return sk

    def plain_hits(self, count):
        p = self.p
        for _ in range(count):
            self.tap(p["plain_key"])
            self.sleep(p["plain_delay"])

    def attack(self):
        self.set(phase="saldırıyor")
        end = time.time() + self.p["attack_max"]
        while time.time() < end:
            self.duties()
            p = self.p
            # GENIE: açık attack slotları varsa mevcut skill havuzu yerine onlar kullanılır.
            # Genie kapalıysa veya slot boşsa aşağıdaki mevcut mantık birebir çalışır.
            genie_on = self.genie.get("genie_enabled", True)
            gkeys = self.genie_keys("attack") if genie_on and self.genie.get("attack_mode") else []
            if gkeys:
                self.tap(random.choice(gkeys))
                self.sleep(p["delay"])
            # R Attack Mode: attack slot'u açık olmasa da, Attack mode kapalıyken de R basılır.
            if genie_on and self.genie.get("r_attack_mode") and p["plain_key"]:
                self.plain_hits(p["plain_hits"])   # "düz vuruş yap" ile aynı tuş/sayı/aralık
            if gkeys:
                continue
            # Öncelik: skill_only > plain_only. "Sadece skill" tikliyse plain_only
            # arkada kalmış olsa bile skill atılır (tikler otomatik kaydedilirken
            # eski plain_only değeri kalabiliyor).
            if p["plain_only"] and not p["skill_only"]:
                if p["plain_key"]:
                    self.plain_hits(1)
                else:
                    self.sleep(0.3)
            else:
                sk = self.pick_skill()
                if sk is None:
                    self.sleep(0.3)
                else:
                    if sk["pre"]:
                        self.tap(sk["pre"])
                        self.sleep(0.1)
                    self.tap(sk["vk"])
                    self.sleep(p["delay"] if sk["delay"] is None else sk["delay"])
                    if p["plain_mix"] and not p["skill_only"] and p["plain_key"]:
                        self.plain_hits(p["plain_hits"])

    def farm_loop(self):
        """Sadeleştirilmiş döngü: Z sürekli hedef seçer (duties içinde),
        skill'ler rastgele atılır, arada R düz vuruş girer. Yürüme/loot/kutu YOK.
        Bot başlatıldığı yerde sabit kalır."""
        while True:
            self.duties()
            self.set("running", "saldırıyor")
            self.attack()
            self.kills += 1
            self.log.info("Tur tamamlandı (toplam %d)", self.kills)

    def window_gone(self):
        msg = f"Beklenmedik kapanma: oyun penceresi (hwnd={self.hwnd}) kayboldu"
        self.log.error(msg)
        self.state.update(status="window_closed", last_error=msg)

    # ---- ana akış
    def run(self):
        code = 0
        self.log.info("Oturum işlemi başladı (pid=%s)", os.getpid())
        try:
            self.load_cfg()
            if not self.p:
                raise RuntimeError("Ayarlar okunamadı veya geçersiz")
            self.hwnd = int(self.cfg.get("hwnd", 0))
            self.state["hwnd"] = self.hwnd
            if not win32gui.IsWindow(self.hwnd):
                raise WindowGone()
            self.s = Sender(self.hwnd, self.p["mode"], self.mutex, self.p["input"])
            self.state["input"] = self.s.describe()
            self.log.info("Pencere bağlandı: hwnd=%s başlık='%s' mod=%s giriş=%s", self.hwnd,
                          win32gui.GetWindowText(self.hwnd), self.p["mode"], self.state["input"])
            self.set("running", "saldırıyor")
            self.farm_loop()
        except StopRequested:
            self.log.info("Durdurma komutu alındı")
            self.state["status"] = "stopped"
        except WindowGone:
            self.window_gone()
            code = 3
        except Exception as e:  # noqa
            if self.hwnd and not win32gui.IsWindow(self.hwnd):
                # Pencere tam o sırada kapandı; giriş gönderimi hata verdi -> kapanma olarak kaydet
                self.window_gone()
                code = 3
            else:
                self.log.exception("Oturum hatası")
                self.state.update(status="error", last_error=repr(e))
                code = 1
        finally:
            # Basılı kalan tuşları bırak, sürücü/context'i kapat.
            if self.s:
                try:
                    self.s.close()
                except Exception:
                    self.log.exception("Giriş katmanı kapatılamadı")
            self.state["running"] = False
            self.state["phase"] = ""
            self.save()
            self.log.info("Oturum işlemi sonlandı (durum=%s)", self.state["status"])
        return code


def main(n):
    K.set_dpi_aware()
    sys.exit(Worker(n).run())

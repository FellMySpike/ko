# -*- coding: utf-8 -*-
r"""\\.\pipe\KovanVHid sunucusu + HID rapor katmanı.

Gelen 5 byte'lık çerçeveleri HID raporlarına çevirir:
    1 press      -> (scan, 1, ext)
    2 release    -> (scan, 0, ext)
    3 tap        -> press, hold ms bekle, release
    4 release_all-> takip edilen tüm tuşları bırak
    5 ping       -> durum yanıtı (status dosyasına yazılır)

Gerçek HID cihazı için `DeviceSink` bir KMDF vHid mini-sürücüsüne
DeviceIoControl gönderir. Sürücü yokken `LogSink` ile uçtan uca protokol
testi yapılabilir (--sink log).
"""
import ctypes
import json
import os
import struct
import sys
import threading
import time
from ctypes import wintypes

PIPE_NAME = r"\\.\pipe\KovanVHid"
DEVICE_PATH = r"\\.\KovanVHid"
IOCTL_VHID_REPORT = 0x222000   # CTL_CODE(FILE_DEVICE_UNKNOWN, 0x800, METHOD_BUFFERED, ANY)
MAGIC = 0xA5
CMD_PRESS, CMD_RELEASE, CMD_TAP, CMD_RELEASE_ALL, CMD_PING = 1, 2, 3, 4, 5
STATUS = os.path.join(os.environ.get("LOCALAPPDATA", "."), "Kovan", "vhid_service.json")

k32 = ctypes.windll.kernel32
k32.CreateNamedPipeW.restype = wintypes.HANDLE
k32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.LPVOID]
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                         ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                          ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]

PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_MESSAGE = 0x00000004
PIPE_READMODE_MESSAGE = 0x00000002
PIPE_WAIT = 0x00000000
PIPE_UNLIMITED_INSTANCES = 255
BUFSIZE = 256
WATCHDOG_SEC = 2.0


# ------------------------------------------------------------------ HID sink
class LogSink:
    """Sürücü yokken: raporları günlüğe yazar."""
    name = "log"

    def __init__(self, path=None):
        self.path = path or os.path.join(
            os.environ.get("LOCALAPPDATA", "."), "Kovan", "logs", "vhid.log")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)

    def emit(self, scan, down, ext):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("%.3f %02X %s%s\n" % (
                time.time(), scan, "down" if down else "up", " E0" if ext else ""))


class DeviceSink:
    """KMDF vHid sürücüsüne 3 byte'lık rapor gönderir."""
    name = "device"

    def __init__(self, path=DEVICE_PATH):
        self.h = k32.CreateFileW(path, 0x40000000, 0, None, 3, 0, None)
        if not self.h or self.h == wintypes.HANDLE(-1).value:
            raise RuntimeError("HID cihazı açılamadı: %s" % path)

    def emit(self, scan, down, ext):
        report = bytes((scan & 0xFF, 1 if down else 0, 0x80 if ext else 0))
        n = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(self.h, IOCTL_VHID_REPORT, report, len(report),
                                 None, 0, ctypes.byref(n), None)
        if not ok:
            raise RuntimeError("DeviceIoControl başarısız: %s" % ctypes.get_last_error())


# ------------------------------------------------------------------ tuş takibi
class Tracker:
    def __init__(self, sink):
        self.sink = sink
        self.down = {}          # (scan, ext) -> zaman
        self.last_activity = time.time()
        self.lock = threading.Lock()

    def emit(self, scan, down, ext):
        with self.lock:
            self.sink.emit(scan, down, ext)
            key = (scan, ext)
            if down:
                self.down[key] = time.time()
            else:
                self.down.pop(key, None)
            self.last_activity = time.time()

    def release_all(self):
        with self.lock:
            for (scan, ext) in list(self.down):
                try:
                    self.sink.emit(scan, False, ext)
                except Exception:
                    pass
            self.down.clear()
            self.last_activity = time.time()

    def watchdog(self):
        """Bağlantı koparsa veya 2 sn sessizlik olursa tuşları bırak."""
        while True:
            time.sleep(0.25)
            with self.lock:
                if self.down and time.time() - self.last_activity > WATCHDOG_SEC:
                    self.release_all()


# ------------------------------------------------------------------ protokol
def parse_frames(buf):
    out, i = [], 0
    while i + 5 <= len(buf):
        magic, cmd, scan, flags, hold = struct.unpack_from("<BBBBB", buf, i)
        i += 5
        if magic != MAGIC:
            continue
        out.append((cmd, scan, bool(flags & 1), hold))
    return out


def dispatch(tracker, cmd, scan, ext, hold):
    if cmd == CMD_PRESS:
        tracker.emit(scan, True, ext)
    elif cmd == CMD_RELEASE:
        tracker.emit(scan, False, ext)
    elif cmd == CMD_TAP:
        tracker.emit(scan, True, ext)
        time.sleep(max(0, hold) / 1000.0)
        tracker.emit(scan, False, ext)
    elif cmd == CMD_RELEASE_ALL:
        tracker.release_all()
    elif cmd == CMD_PING:
        pass
    tracker.last_activity = time.time()


def write_status(**kw):
    os.makedirs(os.path.dirname(STATUS), exist_ok=True)
    d = {"running": True, "pid": os.getpid(), "pipe": PIPE_NAME,
         "updated": time.time()}
    d.update(kw)
    tmp = STATUS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATUS)


def serve(sink):
    tracker = Tracker(sink)
    threading.Thread(target=tracker.watchdog, daemon=True).start()
    write_status(sink=sink.name, clients=0)
    while True:
        h = k32.CreateNamedPipeW(
            PIPE_NAME, PIPE_ACCESS_DUPLEX,
            PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT,
            PIPE_UNLIMITED_INSTANCES, BUFSIZE, BUFSIZE, 0, None)
        if h == wintypes.HANDLE(-1).value:
            raise RuntimeError("Named pipe oluşturulamadı")
        k32.ConnectNamedPipe(h, None)     # bloklar
        write_status(sink=sink.name, clients=1)
        try:
            buf = ctypes.create_string_buffer(BUFSIZE)
            while True:
                n = wintypes.DWORD(0)
                ok = k32.ReadFile(h, buf, BUFSIZE, ctypes.byref(n), None)
                if not ok or n.value == 0:
                    break
                for frame in parse_frames(buf.raw[:n.value]):
                    dispatch(tracker, *frame)
                write_status(sink=sink.name, clients=1,
                             held=len(tracker.down), last_frame=time.time())
        finally:
            tracker.release_all()         # kopan istemcinin tuşları kalmasın
            k32.DisconnectNamedPipe(h)
            k32.CloseHandle(h)
            write_status(sink=sink.name, clients=0)


if __name__ == "__main__":
    sink = LogSink() if "--sink" in sys.argv and sys.argv[sys.argv.index("--sink") + 1] == "log" else DeviceSink()
    print("vhid_service: pipe=%s sink=%s" % (PIPE_NAME, sink.name), flush=True)
    serve(sink)

# -*- coding: utf-8 -*-
"""Kovan giriş noktası (start.exe tarafından çalıştırılır).
   start.py              -> yönetim paneli (yerel sunucu + web arayüzü)
   start.py --worker N   -> N. oturum işlemi (panel tarafından bağımsız işlem olarak başlatılır)"""
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":
        import kovan_worker
        kovan_worker.main(int(sys.argv[2]))
    else:
        import kovan_panel
        kovan_panel.main()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        d = os.path.join(os.environ.get("LOCALAPPDATA", "."), "Kovan", "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "baslatma_hatasi.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + " ".join(sys.argv) + "\n" + traceback.format_exc() + "\n")
        raise

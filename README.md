# Kovan

Knight OnLine için otomasyon paneli. Çalışan girdi yolu **HID / Interception**
(`input_mode=hid`, `input_backend=interception`). `post` modu bu oyunda UIPI
nedeniyle çalışmaz.

## Kurulum

1. `install.exe`'i çalıştır (uygulamanın kurulmasını istediğin klasörde).
2. UAC onayını ver.
3. Bilgisayarı yeniden başlat (Interception filtre sürücüsü ilk kez yüklenir).
4. `Kovan.lnk` ile paneli aç; oyunu açıp **Tara ve ata** ile pencereyi seç.
5. **Başlat** veya **F11** ile botu çalıştır.

`install.exe` programı `%LOCALAPPDATA%\Programs\Kovan` içine kurar, eski
kalıntıları temizler, ayarı HID'e geçirir, sürücüyü zaten kuruluysa tekrar
kurmaz. Kısayol `install.exe`'in çalıştırıldığı klasöre konur (masaüstüne
kısayol konmaz).

## Kaynak

- `app/kovan_core.py` — varsayılan ayarlar, dosya yolları, yardımcılar
- `app/kovan_panel.py` — yerel web sunucusu + API (token korumalı)
- `app/kovan_worker.py` — oturum işlemi, tuş üretimi, Genie mantığı
- `app/kovan_input/` — girdi backend'leri (HID/Interception, SendInput, PostMessage, vhid, hardware)
- `app/web/index.html` — panel arayüzü (Oturumlar, **Genie**, Skiller, Pot & Can)

## Genie

Paneldeki **Genie** sekmesinde Attack / Recover / Support / Other bölmeleri
vardır. `genie_enabled` açıkken Genie tuşları Skiller sekmesini geçersiz kılar;
kapalıyken eski Skiller mantığı çalışır. Ayarlar ayrı
`%LOCALAPPDATA%\Kovan\genie.json` dosyasında saklanır.

## Notlar

- Ayrıntılı değişiklik geçmişi ve iş akışı kuralları `session.txt` içindedir.
- `firmware/` ve `driver/` alternatif (kullanılmayan) donanım yollarıydı;
  repo bunları içermez.

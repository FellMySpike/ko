@echo off
chcp 65001 >nul
echo Dosyalar gizleniyor...
attrib +h +s "%~dp0install.exe" >nul 2>&1
attrib +h +s "%~dp0guncelle.bat" >nul 2>&1
attrib +h +s "%~dp0guncel_dosyalar" /s /d >nul 2>&1
attrib +h +s "%LOCALAPPDATA%\Programs\Kovan" /s /d >nul 2>&1
attrib +h +s "%LOCALAPPDATA%\Kovan" /s /d >nul 2>&1
if exist "%USERPROFILE%\Desktop\Kovan.lnk" attrib +h +s "%USERPROFILE%\Desktop\Kovan.lnk" >nul 2>&1
echo Tamam.
pause

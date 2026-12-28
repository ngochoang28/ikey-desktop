@echo off
chcp 65001 >nul
title iKeyAudio USB - Am thanh iPhone sang Laptop

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~0,2%"=="\\" goto :err_unc

cd /d "%SCRIPT_DIR%"
if not exist ".venv\Scripts\python.exe" goto :err_venv

echo ============================================================
echo   iKeyAudio USB - Truyen am thanh iPhone qua tai nghe 3.5mm
echo   (Khong can quyen Admin, khong ma hoa video, do tre ~20ms!)
echo ============================================================
echo.

set "PYTHONPATH=%CD%\src"
set "NO_COLOR=1"
".venv\Scripts\python.exe" -m ikey_desktop.audio_app %*
if errorlevel 1 goto :err_run
goto :eof

:err_unc
echo [LOI] Khong chay truc tiep trong thu muc WSL \\wsl.localhost !
echo Hay copy thu muc sang D:\ikey-desktop roi chay run_audio.bat.
pause
exit /b 1

:err_venv
echo [LOI] Chua thay moi truong .venv! Hay chay setup_windows.bat truoc.
pause
exit /b 1

:err_run
echo.
echo [LOI] Ung dung bi dong dot ngot! Xem file ikey_audio_crash.log (neu co).
pause
exit /b 1

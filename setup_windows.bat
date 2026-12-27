@echo off
chcp 65001 >nul
echo ====================================================
echo   Cai dat moi truong Python cho iKeyDesktop - Win 11
echo ====================================================

echo "%~dp0" | findstr /i "wsl.localhost" >nul
if not errorlevel 1 goto :wsl_warn

cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto :install_deps
echo [1/3] Dang tao moi truong ao .venv ...
python -m venv .venv
if errorlevel 1 goto :no_python

:install_deps
echo [2/3] Dang nang cap pip va cai PySide6, pymobiledevice3, requests...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\pip.exe" install -r requirements.txt
".venv\Scripts\pip.exe" install -e .
if errorlevel 1 goto :install_err

echo.
echo [3/3] Hoan tat! Ban co the bam dup run_windows.bat de mo phan mem.
pause
exit /b 0

:wsl_warn
echo.
echo [CANH BAO] Hay COPY thu muc ikey-desktop ra o dia C: hoac D: roi chay lai!
pause
exit /b 1

:no_python
echo.
echo LOI: Khong tim thay lenh python. Hay cai Python 3.10+ va tick Add Python to PATH.
pause
exit /b 1

:install_err
echo.
echo LOI khi cai thu vien Python. Hay xem thong bao loi o phia tren.
pause
exit /b 1

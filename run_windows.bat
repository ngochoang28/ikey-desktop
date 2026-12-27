@echo off
chcp 65001 >nul
cd /d "%~dp0"

:: Kiem tra quyen Administrator (bat buoc cho RemoteXPC tunnel tren iOS 17-26.5.2)
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Dang yeu cau quyen Administrator de mo ket noi USB tunnel cho iOS 26.5.2...
    powershell -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
    exit /b
)

if exist ".venv\Scripts\python.exe" (
    set "PY_EXE=.venv\Scripts\python.exe"
) else (
    set "PY_EXE=python"
)

set "PYTHONPATH=%~dp0src"
"%PY_EXE%" -m ikey_desktop.main %*
if errorlevel 1 (
    echo.
    echo Phan mem dung voi ma loi %errorlevel%. Hay chay setup_windows.bat neu chua cai thu vien.
    pause
)

@echo off
chcp 65001 >nul
echo ====================================================
echo   Cai dat moi truong Python cho iKeyDesktop (Win 11)
echo ====================================================
cd /d "%~dp0"

if not exist ".venv" (
    echo [1/3] Dang tao virtual environment (.venv)...
    python -m venv .venv
    if errorlevel 1 (
        echo LOI: Khong tim thay lenh 'python'. Hay cai Python 3.10+ va tick "Add Python to PATH".
        pause
        exit /b 1
    )
)

echo [2/3] Dang nang cap pip va cai PySide6, pymobiledevice3, requests...
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\pip.exe install -r requirements.txt
.venv\Scripts\pip.exe install -e .

echo [3/3] Hoan tat! Ban co the bam dup run_windows.bat de mo phan mem.
pause

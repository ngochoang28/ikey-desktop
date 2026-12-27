@echo off
chcp 65001 >nul

echo "%~dp0" | findstr /i "wsl.localhost" >nul
if not errorlevel 1 goto :wsl_warn

cd /d "%~dp0"

net session >nul 2>&1
if %errorlevel% neq 0 goto :elevate

if exist ".venv\Scripts\python.exe" goto :use_venv
set "PY_EXE=python"
goto :launch

:use_venv
set "PY_EXE=%~dp0.venv\Scripts\python.exe"

:launch
set "PYTHONPATH=%~dp0src"
"%PY_EXE%" -m ikey_desktop.main %*
if errorlevel 1 goto :run_err
exit /b 0

:elevate
echo Dang yeu cau quyen Administrator de mo ket noi USB tunnel iOS 26.5.2...
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
exit /b 0

:wsl_warn
echo.
echo [CANH BAO] Hay COPY thu muc ikey-desktop ra o dia C: hoac D: roi chay lai!
pause
exit /b 1

:run_err
echo.
echo Phan mem dung voi ma loi %errorlevel%. Hay chay setup_windows.bat truoc.
pause
exit /b 1

@echo off
setlocal
title Smart Parking - Waitress and Cloudflare
pushd "%~dp0" || exit /b 1
if not exist "venv\Scripts\python.exe" (
  echo [ERROR] Missing venv. Follow the Windows setup instructions in README.md.
  pause
  popd
  exit /b 1
)
if /i "%~1"=="console" goto console
"venv\Scripts\python.exe" -c "import qrcode, PySide6.QtWidgets"
if errorlevel 1 (
  echo [ERROR] Install the panel packages from this folder with:
  echo .\venv\Scripts\python.exe -m pip install -r requirements-panel.txt
  echo Use launch.cmd console for the original launcher.
  pause
  popd
  exit /b 1
)
start "" "venv\Scripts\pythonw.exe" "%~dp0control_panel.py"
popd
exit /b 0

:console
"venv\Scripts\python.exe" -u "launch_parking.py"
set "result=%errorlevel%"
if not "%result%"=="0" pause
popd
exit /b %result%

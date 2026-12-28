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
"venv\Scripts\python.exe" -u "launch_parking.py"
set "result=%errorlevel%"
if not "%result%"=="0" pause
popd
exit /b %result%

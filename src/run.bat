@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist "bin\python\python.exe" (
  "bin\python\python.exe" -X faulthandler server.py
) else (
  python -X faulthandler server.py
)

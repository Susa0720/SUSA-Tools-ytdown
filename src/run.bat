@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist "bin\python\python.exe" (
  "bin\python\python.exe" server.py
) else (
  python server.py
)

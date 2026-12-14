@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo 找不到 Python，請先安裝 Python 3.11，再執行 setup.bat。
  pause
  exit /b 1
)
python start.py %*
if errorlevel 1 pause

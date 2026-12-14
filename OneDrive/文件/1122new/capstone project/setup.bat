@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo 找不到 Python。請先安裝 Python 3.11（安裝時勾選 Add python.exe to PATH）：https://www.python.org/downloads/
  pause
  exit /b 1
)
python setup.py %*
echo.
pause

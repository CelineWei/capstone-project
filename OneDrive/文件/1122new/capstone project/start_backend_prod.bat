@echo off
rem Production: no --reload, auto-restart on crash
cd /d "%~dp0"
if exist venv\Scripts\activate.bat call venv\Scripts\activate.bat
:loop
python -m uvicorn app:app --host 0.0.0.0 --port 8000
echo Backend stopped. Restarting in 5 seconds (close this window to quit)
timeout /t 5 /nobreak >nul
goto loop

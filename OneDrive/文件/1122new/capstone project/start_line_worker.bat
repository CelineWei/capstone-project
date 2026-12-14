@echo off
rem LINE notification worker; restarts if the whole process exits
cd /d "%~dp0"
if exist venv\Scripts\activate.bat call venv\Scripts\activate.bat
:loop
python line_worker.py
echo LINE worker stopped. Restarting in 5 seconds (close this window to quit)
timeout /t 5 /nobreak >nul
goto loop

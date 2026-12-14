@echo off
rem Run every test_*.py once and summarize
cd /d "%~dp0"
if exist venv\Scripts\activate.bat call venv\Scripts\activate.bat
set FAILED=
for %%f in (test_*.py) do (
  echo ===== %%f =====
  python "%%f"
  if errorlevel 1 set FAILED=%FAILED% %%f
)
echo.
if defined FAILED (echo FAILED: %FAILED%) else (echo ALL TESTS PASSED)
pause

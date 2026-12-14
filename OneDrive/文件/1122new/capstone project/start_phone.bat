@echo off
chcp 65001 >nul
cd /d "%~dp0"
where ngrok >nul 2>nul
if errorlevel 1 (
  echo 找不到 ngrok。請先到 https://ngrok.com/download 安裝，並執行一次：
  echo   ngrok config add-authtoken 你的authtoken
  pause
  exit /b
)
echo [1/2] 啟動後端（另開一個視窗，請不要關掉；LINE 通知排程會跟著後端一起啟動）...
start "醫語搞定後端" cmd /k "if exist venv\Scripts\activate.bat call venv\Scripts\activate.bat & python -m uvicorn app:app --reload"
timeout /t 8 >nul
echo.
echo [2/2] 開啟 ngrok。下面 Forwarding 那一行的 https://....ngrok-free.app 網址，用手機開啟即可。
echo       第一次開會出現 ngrok 提示頁，按 Visit Site 繼續。
echo       同一個網址也要填到 LINE Developers 的 Webhook（後面加 /api/line/webhook）。
echo.
ngrok http 8000
pause

@echo off
chcp 65001 >nul
pushd "%~dp0.."
if not exist "app.py" (
  echo 請把 speech_speed_update 整個資料夾放在 app.py 旁邊，再執行。
  goto failed
)
echo 請先在原後端視窗按 Ctrl+C 停止後端。
python "%~dp0apply_speech_speed.py" --project .
if errorlevel 1 goto failed
echo 安裝完成。請以原本指令啟動後端，再到 /speech-check 檢查語音狀態。
pause
popd
exit /b 0
:failed
echo 更新未完成，請保留上方錯誤訊息。
pause
popd
exit /b 1

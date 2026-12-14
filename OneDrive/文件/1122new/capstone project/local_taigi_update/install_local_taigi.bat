@echo off
chcp 65001 >nul
pushd "%~dp0.."
if not exist "app.py" (
  echo 請把整個 local_taigi_update 資料夾放進 1108 專案，再執行此檔。
  goto failed
)
echo 請先確認原本後端已按 Ctrl+C 停止。
python "%~dp0apply_local_taigi.py" --project .
if errorlevel 1 goto failed
python "%~dp0setup_local_tts.py" --project .
if errorlevel 1 goto failed
echo.
echo 安裝完成！請用原本指令啟動後端，再開啟 http://127.0.0.1:8000/speech-check
pause
popd
exit /b 0
:failed
echo.
echo 安裝沒有完成。請把上方錯誤訊息貼回來，原本後端套件不會被更動。
pause
popd
exit /b 1

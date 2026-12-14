"""一鍵啟動：檢查必要項目後啟動後端，並用瀏覽器開啟首頁。

用法：點 start.bat，或  python start.py [--host 127.0.0.1] [--port 8000] [--lan] [--no-browser] [--reload]
  --lan   讓同網路的手機也能連（監聽 0.0.0.0；請確認網路可信任）
"""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
ROOT = Path(__file__).resolve().parent


def need_setup():
    missing = [m for m in ("fastapi", "uvicorn", "faster_whisper", "av", "sklearn", "supabase", "dotenv", "rapidocr_onnxruntime")
               if importlib.util.find_spec(m) is None]
    return missing


def port_in_use(host, port):
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host if host != "0.0.0.0" else "127.0.0.1", port)) == 0


def open_when_ready(url, health):
    for _ in range(120):
        try:
            urllib.request.urlopen(health, timeout=2).read(1)
            webbrowser.open(url)
            return
        except Exception:  # noqa: BLE001
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--lan", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.lan:
        args.host = "0.0.0.0"
    missing = need_setup()
    if missing:
        print("缺少套件：" + "、".join(missing) + "\n請先執行 setup.bat（或 python setup.py）。")
        return 1
    if not (ROOT / ".env").is_file():
        print("找不到 .env，請先執行 setup.bat，並填入 Supabase 等設定。")
        return 1
    if port_in_use(args.host, args.port):
        print(f"{args.port} 埠已被使用，後端可能已經在執行：http://127.0.0.1:{args.port}/")
        if not args.no_browser:
            webbrowser.open(f"http://127.0.0.1:{args.port}/")
        return 0
    if not (ROOT / "dist" / "index.html").is_file():
        print("提示：尚未預先編譯前端，網頁會改用較慢的原始版（setup.bat 可安裝並編譯）。")
    url = f"http://127.0.0.1:{args.port}/"
    print(f"啟動後端：{url}（關閉此視窗即停止）")
    if args.host == "0.0.0.0":
        print("已開放區域網路連線，手機請用 http://<這台電腦的 IP>:%d/" % args.port)
    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url, url + "api/speech/status"), daemon=True).start()
    command = [sys.executable, "-m", "uvicorn", "app:app", "--host", args.host, "--port", str(args.port)]
    if args.reload:
        command.append("--reload")
    try:
        return subprocess.call(command)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())

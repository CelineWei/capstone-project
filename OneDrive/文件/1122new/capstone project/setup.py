"""一鍵安裝：後端套件、台語朗讀環境與模型、語音辨識模型、前端預先編譯、.env 範本。

用法（在專案資料夾，或直接點 setup.bat）：
    python setup.py                 # 完整安裝（可重複執行，已完成的步驟會跳過）
    python setup.py --check         # 只檢查各項狀態，不安裝任何東西
    python setup.py --skip-models   # 不下載語音辨識模型（約 2～3 GB，第一次使用語音時才會自動下載）
    python setup.py --prebuild-audio  # 安裝後順便預先合成台語固定題目語音

不會修改 .env 內容；.env 不存在時才會從 .env.example 複製一份。
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
ROOT = Path(__file__).resolve().parent
TTS_ENV = ROOT / "_speech_tts_env"
TTS_PY = TTS_ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
TTS_MODEL = ROOT / "_speech_models" / "mms-tts-nan"
TTS_REVISION = "f28526a6caaf9dc55e030da83008c933f6a1978b"
TTS_FILES = ("config.json", "model.safetensors", "vocab.json", "tokenizer_config.json")
BUILD = ROOT / "_frontend_build"
results = []


def say(message):
    print(message, flush=True)


def step(name, state, detail=""):
    results.append((name, state, detail))
    mark = {"ok": "✅", "skip": "➖", "warn": "⚠️", "fail": "❌"}[state]
    say(f"  {mark} {name}" + (f"：{detail}" if detail else ""))


def run(command, **kwargs):
    say("     $ " + " ".join(str(c) for c in command))
    return subprocess.run([str(c) for c in command], **kwargs)


def import_ok(python, module):
    return subprocess.run([str(python), "-c", f"import {module}"], capture_output=True).returncode == 0


def load_env_value(name, default):
    """讀 .env 的非機密設定（模型名稱）；不會印出或使用其他內容。"""
    value = os.getenv(name)
    env = ROOT / ".env"
    if value is None and env.is_file():
        for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith(name + "="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
    return value or default


def check_python():
    v = sys.version_info
    if v < (3, 10):
        step("Python 版本", "fail", f"{v.major}.{v.minor} 太舊，請安裝 Python 3.11")
        return False
    if v >= (3, 13):
        step("Python 版本", "warn", f"{v.major}.{v.minor}：台語朗讀需要的 torch 可能尚無對應版本，建議使用 Python 3.11")
    else:
        step("Python 版本", "ok", f"{v.major}.{v.minor}.{v.micro}")
    return True


def backend_packages(check):
    required = ["fastapi", "uvicorn", "faster_whisper", "av", "sklearn", "supabase", "dotenv", "bcrypt", "jwt", "rapidocr_onnxruntime"]
    missing = [m for m in required if not import_ok(sys.executable, m)]
    if check:
        step("後端套件", "ok" if not missing else "fail", "齊全" if not missing else "缺少：" + "、".join(missing))
        return
    if not missing:
        step("後端套件", "ok", "已齊全")
        return
    say("  安裝後端套件（requirements.txt）…")
    r = run([sys.executable, "-m", "pip", "install", "-r", ROOT / "requirements.txt"])
    step("後端套件", "ok" if r.returncode == 0 else "fail", "" if r.returncode == 0 else "pip 安裝失敗，請看上方訊息")


def tts_ready():
    return TTS_PY.is_file() and all(import_ok(TTS_PY, m) for m in ("torch", "transformers", "taibun")) \
        and all((TTS_MODEL / n).is_file() for n in TTS_FILES)


def tts_env(check):
    if tts_ready():
        step("台語朗讀環境與模型", "ok", "已就緒")
        return
    if check:
        step("台語朗讀環境與模型", "fail", "尚未安裝（執行 setup.bat 會安裝，約 1～2 GB）")
        return
    say("  建立台語朗讀專用環境（torch CPU 版，約 200 MB；模型約 145 MB，授權 CC-BY-NC-4.0，僅限非商業用途）…")
    try:
        if TTS_PY.is_file() and not import_ok(TTS_PY, "pip"):
            shutil.rmtree(TTS_ENV)
        if not TTS_PY.is_file():
            venv.EnvBuilder(with_pip=True).create(TTS_ENV)
        run([TTS_PY, "-m", "pip", "install", "--upgrade", "pip"], check=True)
        run([TTS_PY, "-m", "pip", "install", "torch>=2.9,<3", "--index-url", "https://download.pytorch.org/whl/cpu"], check=True)
        run([TTS_PY, "-m", "pip", "install", "-r", ROOT / "requirements_local_tts.txt"], check=True)
        code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
                "snapshot_download('facebook/mms-tts-nan', revision=sys.argv[2], local_dir=sys.argv[1], token=False,"
                " allow_patterns=['config.json','model.safetensors','vocab.json','tokenizer_config.json',"
                "'special_tokens_map.json','README.md'])\n")
        run([TTS_PY, "-c", code, TTS_MODEL, TTS_REVISION], check=True,
            env=dict(os.environ, HF_HUB_DISABLE_TELEMETRY="1", PYTHONUTF8="1"))
        run([TTS_PY, ROOT / "local_taigi_worker.py", "--test"], check=True,
            env=dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1"))
        step("台語朗讀環境與模型", "ok", "安裝並測試成功")
    except (subprocess.CalledProcessError, OSError) as exc:
        hint = ""
        if os.name == "nt" and len(str(ROOT)) > 60:
            hint = "；專案路徑偏長，Windows 可能因路徑過長失敗，請把專案移到較短的資料夾（例如 C:\\ortho）再重跑"
        step("台語朗讀環境與模型", "fail", f"安裝未完成（{type(exc).__name__}）；其他功能不受影響，修正後可重跑 setup" + hint)


def asr_models(check, skip):
    names = [load_env_value("MANDARIN_ASR_MODEL", "Systran/faster-whisper-large-v3"),
             load_env_value("TAIGI_ASR_MODEL", "WizardForest/faster-whisper-Breeze-ASR-26-int8")]
    if not import_ok(sys.executable, "huggingface_hub"):
        step("語音辨識模型", "skip", "需先安裝後端套件")
        return
    missing = []
    for name in names:
        probe = ("from huggingface_hub import snapshot_download\n"
                 f"snapshot_download({name!r}, local_files_only=True)\n")
        if subprocess.run([sys.executable, "-c", probe], capture_output=True).returncode != 0:
            missing.append(name)
    if not missing:
        step("語音辨識模型", "ok", "已下載：" + "、".join(names))
        return
    if check or skip:
        step("語音辨識模型", "warn", "尚未下載：" + "、".join(missing) + "（第一次使用語音時會自動下載，需網路）")
        return
    say("  下載語音辨識模型（需網路，合計約 2～3 GB）…")
    failed = []
    for name in missing:
        code = f"from huggingface_hub import snapshot_download\nsnapshot_download({name!r})\n"
        if run([sys.executable, "-c", code], env=dict(os.environ, HF_HUB_DISABLE_TELEMETRY="1")).returncode != 0:
            failed.append(name)
    step("語音辨識模型", "ok" if not failed else "fail", "已下載" if not failed else "下載失敗：" + "、".join(failed))


def frontend(check):
    built = (ROOT / "dist" / "index.html").is_file() and (ROOT / "dist" / "app.js").is_file()
    fresh = built and (ROOT / "dist" / "index.html").stat().st_mtime >= (ROOT / "index.html").stat().st_mtime
    if fresh:
        step("前端預先編譯", "ok", "dist/ 是最新的")
        return
    node, npm = shutil.which("node"), shutil.which("npm")
    if check or not (node and npm):
        why = "dist/ 過期" if built else "dist/ 不存在"
        tip = "" if (node and npm) else "（沒有 Node.js，網頁會改用較慢的原始版，需連網載入 React/Babel；可到 nodejs.org 安裝）"
        step("前端預先編譯", "warn", why + tip)
        return
    try:
        if not (BUILD / "node_modules" / "esbuild").is_dir():
            run([npm, "install", "--no-audit", "--no-fund"], cwd=BUILD, check=True, shell=(os.name == "nt"))
        run([node, "build.js"], cwd=BUILD, check=True)
        step("前端預先編譯", "ok", "已產生 dist/")
    except (subprocess.CalledProcessError, OSError) as exc:
        step("前端預先編譯", "warn", f"編譯失敗（{type(exc).__name__}），網頁會改用原始版")


def env_file(check):
    env, example = ROOT / ".env", ROOT / ".env.example"
    if env.is_file():
        step(".env 設定檔", "ok", "已存在（內容不會被修改）")
    elif check:
        step(".env 設定檔", "fail", "不存在，請由 .env.example 複製並填入金鑰")
    elif example.is_file():
        shutil.copyfile(example, env)
        step(".env 設定檔", "warn", "已由 .env.example 複製一份，請填入 Supabase 等金鑰後再啟動")
    else:
        step(".env 設定檔", "fail", "找不到 .env 與 .env.example")


def prebuild_audio(check, wanted):
    if not wanted or check:
        return
    if not tts_ready():
        step("台語固定題目語音", "skip", "台語朗讀尚未就緒")
        return
    r = run([sys.executable, ROOT / "prebuild_taigi_audio.py"], env=dict(os.environ, PYTHONUTF8="1"))
    step("台語固定題目語音", "ok" if r.returncode == 0 else "warn",
         "" if r.returncode == 0 else "部分句子無法合成（缺發音字典或含英文字母），其餘已完成")


def main():
    parser = argparse.ArgumentParser(description="醫語搞定：一鍵安裝")
    parser.add_argument("--check", action="store_true", help="只檢查，不安裝")
    parser.add_argument("--skip-models", action="store_true", help="不預先下載語音辨識模型")
    parser.add_argument("--prebuild-audio", action="store_true", help="預先合成台語固定題目語音")
    args = parser.parse_args()
    os.chdir(ROOT)
    say("=" * 56)
    say(" 醫語搞定：" + ("環境檢查" if args.check else "一鍵安裝"))
    say("=" * 56)
    if not check_python():
        return 1
    backend_packages(args.check)
    tts_env(args.check)
    asr_models(args.check, args.skip_models)
    frontend(args.check)
    env_file(args.check)
    prebuild_audio(args.check, args.prebuild_audio)
    failed = [r for r in results if r[1] == "fail"]
    say("")
    if failed:
        say("有項目未完成（❌），請依上方訊息處理後重新執行。")
        return 1
    say("完成。啟動請點 start.bat（或執行 python start.py）。" if not args.check else "檢查完成。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)

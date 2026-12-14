"""Install local TTS in its OWN environment; do not alter backend dependencies."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import venv

REVISION = "f28526a6caaf9dc55e030da83008c933f6a1978b"


def run(command, **kwargs):
    print("執行：" + " ".join(map(str, command)), flush=True)
    subprocess.run([str(value) for value in command], check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description="安裝免費本機閩南語合成（模型限非商業用途）")
    parser.add_argument("--project", default=".")
    args = parser.parse_args()
    project = Path(args.project).resolve()
    if not (project / "app.py").is_file() or not (project / "local_taigi_worker.py").is_file():
        raise RuntimeError("請先在 1108 專案目錄執行 apply_local_taigi.py，再安裝本機模型。")
    if sys.version_info < (3, 10):
        raise RuntimeError("需要 Python 3.10 或以上。")
    print("台語合成將在本機 CPU 執行，不需要雅婷金鑰。", flush=True)
    print("模型 CC-BY-NC-4.0：僅供非商業用途；腔口與醫療詞需人工試聽。", flush=True)
    environment = project / "_speech_tts_env"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        print("建立語音專用環境（不更動原後端套件）…", flush=True)
        venv.EnvBuilder(with_pip=True).create(environment)
    run([python, "-m", "pip", "install", "--upgrade", "pip"])
    run([python, "-m", "pip", "install", "torch>=2.9,<3", "--index-url", "https://download.pytorch.org/whl/cpu"])
    run([python, "-m", "pip", "install", "-r", Path(__file__).with_name("requirements_local_tts.txt")])
    model = project / "_speech_models" / "mms-tts-nan"
    code = """import sys
from huggingface_hub import snapshot_download
snapshot_download('facebook/mms-tts-nan', revision=sys.argv[2], local_dir=sys.argv[1], token=False,
 allow_patterns=['config.json','model.safetensors','vocab.json','tokenizer_config.json','special_tokens_map.json','README.md'])
"""
    print("下載官方模型（約 145 MB，另有安裝套件容量），完成後合成不需要連網…", flush=True)
    run([python, "-c", code, model, REVISION], env=dict(os.environ, HF_HUB_DISABLE_TELEMETRY="1", PYTHONUTF8="1"))
    run([python, project / "local_taigi_worker.py", "--test"], env=dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1"))
    print("安裝完成！請重啟原本後端，開啟 /speech-check 測試台語。", flush=True)
    print("沒有新增排程或額外伺服器；台語程序會隨後端使用自動啟動。", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        print("本機語音安裝未完成：" + str(error), file=sys.stderr)
        print("原後端套件、.env、資料庫均未修改。請保留錯誤訊息；修正後可重跑安裝。", file=sys.stderr)
        sys.exit(1)

"""Apply only four speech-related files, with version checks and rollback."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys

FILES = ('taigi_asr.py', 'speech_engine.js', 'speech_check.html', 'local_taigi_tts.py', 'local_taigi_worker.py', 'taigi_text.py', 'taigi_pronunciations.json')
SOURCE_HASHES = {'taigi_asr.py': '1e193d5aff09f14226b2509d7232ab35d0a1baf44aa1eaeb27150c4107463cb1', 'speech_engine.js': '0f3353c29af76f15d6a6b831361a260c9f070674d1e60ac3e643d03060cd4429', 'speech_check.html': '18af077dc458a2c1d825ec6c96726c14fcbe5185ccffe0669de550092673332d'}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def restore(project, backup):
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    if sorted(manifest) != sorted(FILES):
        raise ValueError("Invalid speech backup manifest")
    for name in FILES:
        target = project / name
        if manifest[name]:
            shutil.copy2(backup / name, target)
        else:
            target.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="只更新台語本機朗讀；其他程式、.env 與資料庫不變。")
    parser.add_argument("--project", default=".", help="現有 app.py 所在目錄")
    parser.add_argument("--restore", help="還原指定的 local_taigi_backup_... 目錄")
    args = parser.parse_args()
    project = Path(args.project).resolve()
    if not (project / "app.py").is_file():
        raise ValueError("找不到 app.py，請用 --project 指定原本的 0930 資料夾。")
    if args.restore:
        backup = Path(args.restore).resolve()
        restore(project, backup)
        print("已還原語音檔案，請重啟後端並重新整理網頁。")
        return
    source = Path(__file__).resolve().parent
    for name in FILES:
        if not (source / name).is_file():
            raise ValueError("更新包缺少 " + name)
        if source == project:
            raise ValueError("請保留更新包的 local_taigi_update 子資料夾，再從原專案目錄執行。")
        target = project / name
        if name in SOURCE_HASHES:
            if not target.is_file() or digest(target) not in {SOURCE_HASHES[name], digest(source / name)}:
                raise ValueError(name + " 與這次提供的版本不同；已停止更新，沒有覆蓋。請提供目前版本，以免覆蓋其他改動。")
    backup = project / ("local_taigi_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    backup.mkdir()
    manifest = {}
    for name in FILES:
        target = project / name
        manifest[name] = target.exists()
        if target.exists():
            shutil.copy2(target, backup / name)
    (backup / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    try:
        for name in FILES:
            shutil.copy2(source / name, project / name)
    except Exception:
        restore(project, backup)
        raise
    print("已更新：" + "、".join(FILES))
    print("原檔備份：" + str(backup))
    print("index.html、app.py、國台語辨識、掛號／問診／RAG／帳號／LINE、.env 與資料庫均未修改。")
    print("接著執行：python local_taigi_update\\setup_local_tts.py --project .")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("更新未完成：" + str(error), file=sys.stderr)
        sys.exit(1)

"""Apply only five speech-related files, with version checks and rollback."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys

FILES = ('speech_runtime.py', 'taigi_asr.py', 'local_taigi_tts.py', 'speech_engine.js', 'speech_check.html')
SOURCE_HASHES = {'taigi_asr.py': '6ade9a274740cf035d9c26da0b0b4287576c76fccb1e04df405abc2785df14b6', 'local_taigi_tts.py': '1de09c831af38855129d1a060990daddfaa572fda62a2bdf049b108c89c87570', 'speech_engine.js': 'f0f88185e7576e1a2108d6e7cf4fdde6fc10021e06d861b26224dec3aef1147a', 'speech_check.html': '2a4390ac911a52725f73827d651635fe95126992ecc77b2ef7111220589ec6c5'}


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
    parser = argparse.ArgumentParser(description="只更新語音效能；其他程式、.env 與資料庫不變。")
    parser.add_argument("--project", default=".", help="現有 app.py 所在目錄")
    parser.add_argument("--restore", help="還原指定的 speech_speed_backup_... 目錄")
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
            raise ValueError("請保留更新包的 speech_speed_update 子資料夾，再從原專案目錄執行。")
        target = project / name
        if name not in SOURCE_HASHES and target.exists() and digest(target) != digest(source / name):
            raise ValueError(name + " 已有不同版本，已停止，沒有覆蓋。")
        if name in SOURCE_HASHES:
            if not target.is_file() or digest(target) not in {SOURCE_HASHES[name], digest(source / name)}:
                raise ValueError(name + " 與這次提供的版本不同；已停止更新，沒有覆蓋。請提供目前版本，以免覆蓋其他改動。")
    backup = project / ("speech_speed_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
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
    print("index.html、app.py、讀音字典、掛號／問診／RAG／帳號／LINE、.env 與資料庫均未修改。")
    print("不需重新安裝模型或套件。請重啟後端、網頁按 Ctrl+F5。")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("更新未完成：" + str(error), file=sys.stderr)
        sys.exit(1)

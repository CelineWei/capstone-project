"""Append missing speech readings only; preserve existing entries and all data."""
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

# POJ. 您 is addressed as singular lí (你), not plural lín (恁).
# 臂 pì: Wang Hua-nan's Taiwanese body-part readings;
# 上臂: MOE 手股 tshiú-kóo, expressed in POJ as chhiú-kóo.
ADDITIONS = {
    "您好": "lí-hó",
    "您": "lí",
    "右手臂": "chiàn-chhiú-pì",
    "左手臂": "tò-chhiú-pì",
    "手臂": "chhiú-pì",
    "上臂": "chhiú-kóo",
    "臂": "pì",
    # Whole words take priority over isolated characters in the speech engine.
    # POJ nasal n is written in the ordinary-n format required by MMS-nan.
    "為什麼": "ūi-sián-mih",
    "什麼": "sián-mih",
    "什麽": "sián-mih",
    "甚麼": "sián-mih",
    "怎麼": "án-chóan",
    "吃藥": "chia̍h-io̍h",
    "吃飯": "chia̍h-pn̄g",
    "吃": "chia̍h",
    "嗎": "bô",
    "很": "chin",
    "哪些": "tó-kuí-ê",
    "一些": "chi̍t-kóa",
    "這些": "chit-kóa",
    "那些": "hit-kóa",
    "些": "kóa",
    "躺": "tó",
    "脖子": "ām-kún",
    "臀部": "kha-chhng",
    "瘀青": "o͘-chhen",
    "右腳踝": "chiàn kha-ba̍k",
    "左腳踝": "tò kha-ba̍k",
    "腳踝": "kha-ba̍k",
    "足踝": "kha-ba̍k",
    "踝關節": "kha-ba̍k koan-chat",
    "踝": "kha-ba̍k",
}


def repair(project):
    path = project / "taigi_pronunciations.json"
    if not (project / "app.py").is_file() or not path.is_file():
        raise ValueError("請把此檔放在原本 1108 專案內，與 app.py 同一層，再執行。")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    entries = data.get("entries")
    if not isinstance(entries, list) or not all(isinstance(e, dict) and isinstance(e.get("text"), str) and isinstance(e.get("poj"), str) for e in entries):
        raise ValueError("讀音檔格式不符，已停止，沒有修改。")
    existing = {entry["text"] for entry in entries}
    missing = [{"text": text, "poj": poj} for text, poj in ADDITIONS.items() if text not in existing]
    if not missing:
        print("這些讀音已經存在，沒有覆蓋現有設定。請重啟後端再試。")
        return
    backup = project / ("taigi_pronunciations_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".json")
    shutil.copy2(path, backup)
    data["entries"] = entries + missing
    descriptor, temp_path = tempfile.mkstemp(prefix="taigi_readings_", suffix=".tmp", dir=project)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
    print("已補上台語讀音：" + "、".join(entry["text"] for entry in missing))
    print("備份：" + str(backup))
    print("只修改台語朗讀字典，其他程式與資料均未更動。")
    print("請重啟後端，開啟 /speech-check 再試；不需要重新下載模型。")


if __name__ == "__main__":
    try:
        repair(Path(__file__).resolve().parent)
    except Exception as error:
        print("讀音修補未完成：" + str(error), file=sys.stderr)
        sys.exit(1)

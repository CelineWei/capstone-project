"""預先合成台語固定題目語音，存到 _tts_prebuilt/，之後朗讀這些題目就能即時播放。

用法（在專案資料夾內）：
    python prebuild_taigi_audio.py            # 只合成還沒有的
    python prebuild_taigi_audio.py --list     # 只列出會合成的句子，不合成

只處理「固定」文字：問診題目庫（clinic_default_questions.json）與 index.html 裡不含變數的固定提示。
含姓名、日期、病況的個人化句子不會被存到硬碟。
題目、發音字典或模型更新後，再執行一次即可（舊檔不會被使用，可刪除 _tts_prebuilt 重建）。
"""
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import local_taigi_tts as tts  # noqa: E402

LIMIT = 240  # 與 /api/speech/tts 的長度上限一致


def split_text(text, size=220):
    """與 speech_engine.js 的 splitText 相同，才能產生和前端實際請求一樣的片段。"""
    result, chunk = [], ""
    for part in re.split(r"(?<=[。！？；\n])", str(text)):
        if not part:
            continue
        if chunk and len(chunk) + len(part) > size:
            result.append(chunk)
            chunk = ""
        rest = part
        while len(rest) > size:
            if chunk:
                result.append(chunk)
                chunk = ""
            result.append(rest[:size])
            rest = rest[size:]
        chunk += rest
    if chunk.strip():
        result.append(chunk)
    return [t.strip() for t in result if t.strip()]


def collect():
    texts = []
    data = json.loads((ROOT / "clinic_default_questions.json").read_text(encoding="utf-8"))
    for questions in data.values():
        for q in questions:
            if q.get("question"):
                texts.append(q["question"])
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    # speak("固定文字") / speak('固定文字')；含 ${...} 的是動態句，略過。
    for match in re.finditer(r'speak\(\s*"([^"\\\n]+)"\s*\)', html):
        if "${" not in match.group(1):
            texts.append(match.group(1))
    # setPrompt("固定"); speak 同句已涵蓋；另外收集 AI_BASIC / 警示類固定字串不在此處理。
    seen, parts = set(), []
    for text in texts:
        for part in split_text(text):
            if part not in seen and len(part) <= LIMIT:
                seen.add(part)
                parts.append(part)
    return parts


def main():
    parts = collect()
    todo = [p for p in parts if not tts.has_prebuilt(p)]
    print(f"固定句子共 {len(parts)} 句，已有 {len(parts) - len(todo)} 句，待合成 {len(todo)} 句")
    if "--list" in sys.argv:
        for p in todo:
            print(" -", p)
        return 0
    failed = []
    started = time.time()
    for i, part in enumerate(todo, 1):
        try:
            tts.synthesize(part, "hanzi", timeout=120, persist=True)
        except tts.LocalTTSError as exc:
            failed.append((part, exc.code))
            print(f"[{i}/{len(todo)}] 失敗（{exc.code}）：{part[:30]}")
            if exc.code in ("local_tts_not_installed", "local_model_missing"):
                break
            continue
        if i % 10 == 0 or i == len(todo):
            print(f"[{i}/{len(todo)}] 已完成，花費 {time.time() - started:.0f} 秒")
    print(f"完成：成功 {len(todo) - len(failed)}，失敗 {len(failed)}")
    for part, code in failed:
        print(" -", code, part)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

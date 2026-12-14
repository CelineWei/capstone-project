"""語音辨識「從修正中學習」。

病患在確認框改掉辨識錯的字、醫師在醫師頁修正病患回答、語音測試頁的測試結果，
都會被拆成「聽成什麼 → 應該是什麼」的候選規則並累計次數。
候選規則一律要診所人員在後台（/api/admin/asr）按「加入修正表」才會生效，
避免錯誤或惡意的修改自動影響所有病患。生效的規則會：
  1. 由病患端與語音測試頁下載，套用在語音辨識結果上（/api/asr/rules）
  2. 加進台語辨識模型（Whisper）的提示詞，讓模型更容易聽出這些詞
資料存在 asr_learning.json（只存文字片段，不存錄音、不存病患身分）。
"""
import json
import os
import re
import threading
from datetime import datetime
from difflib import SequenceMatcher
from typing import Dict, List, Optional

from fastapi import Depends, Request
from pydantic import BaseModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORE_PATH = os.getenv("ASR_LEARNING_FILE", os.path.join(BASE_DIR, "asr_learning.json"))
MAX_PAIRS = 3000              # 候選規則上限，避免被灌爆
MAX_TEXT = 200
SOURCES = {"patient": "病患修正", "doctor": "醫師修正", "test": "語音測試"}
_CJK = re.compile(r"[㐀-鿿]")
_PUNCT = re.compile(r"[\s，。、！？,.!?；;：:「」『』（）()…~～\-—]")
_lock = threading.Lock()
# 骨科常用詞：抽規則時用來判斷「改成的字」是不是一個完整的詞
VOCAB = ["膝蓋", "肩膀", "脖子", "腳踝", "手腕", "手肘", "手指", "腳跟", "腳底", "足底", "鼠蹊", "屁股", "脊椎", "頸椎", "腰椎",
         "髖關節", "五十肩", "網球肘", "媽媽手", "板機指", "坐骨神經", "椎間盤", "骨刺", "韌帶", "半月板", "肌腱", "關節炎",
         "骨質疏鬆", "痛風", "骨折", "扭傷", "麻木", "僵硬", "腫脹", "瘀青", "抽筋", "落枕", "復健", "類固醇", "玻尿酸",
         "抗凝血", "糖尿病", "高血壓", "足底筋膜炎", "腕隧道", "退化", "疼痛", "痠痛", "無力", "跌倒"]


def _now() -> str:
    return datetime.now().isoformat(timespec="minutes")


def _load() -> Dict:
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("pairs"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"pairs": {}}


def _save(data: Dict) -> None:
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STORE_PATH)


def extract_pairs(heard: str, corrected: str) -> List[Dict[str, str]]:
    """比對「辨識出的文字」和「改正後的文字」，抽出被換掉的詞（至少 2 個字，含上下文）。
    整句幾乎重寫（相似度太低）代表是改內容不是改錯字，不學。"""
    a = _PUNCT.sub("", str(heard or ""))[:MAX_TEXT]
    b = _PUNCT.sub("", str(corrected or ""))[:MAX_TEXT]
    if not a or not b or a == b:
        return []
    sm = SequenceMatcher(None, a, b, autojunk=False)
    if sm.ratio() < 0.5:
        return []
    pairs = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        if not _CJK.search(a[i1:i2]) or not _CJK.search(b[j1:j2]):
            continue                          # 只改數字或符號（例如疼痛分數）不是辨識錯字
        if i2 - i1 >= 2 and j2 - j1 >= 2:
            f, t = a[i1:i2], b[j1:j2]
        else:
            # 只換一個字：帶上前後相同的字變成詞，避免單字規則誤改別的詞。
            # 候選：往右、往左、兩邊；改成後是骨科常用詞的優先，否則用兩邊（最保守，只在完全相同的上下文才換）
            left = i1 > 0 and j1 > 0 and a[i1 - 1] == b[j1 - 1]
            right = i2 < len(a) and j2 < len(b) and a[i2] == b[j2]
            cands = []
            if right: cands.append((i1, i2 + 1, j1, j2 + 1))
            if left: cands.append((i1 - 1, i2, j1 - 1, j2))
            both = (i1 - 1, i2 + 1, j1 - 1, j2 + 1) if left and right else None
            pick = next((c for c in cands if any(w in b[c[2]:c[3]] or b[c[2]:c[3]] in w for w in VOCAB if len(w) >= 2)), None)
            pick = pick or both or (cands[0] if cands else None)
            if not pick:
                continue
            f, t = a[pick[0]:pick[1]], b[pick[2]:pick[3]]
        if not (2 <= len(f) <= 8 and 1 <= len(t) <= 8) or f == t:
            continue
        pairs.append({"from": f, "to": t})
    return pairs[:3]


def record(heard: str, corrected: str, source: str) -> List[Dict[str, str]]:
    source = source if source in SOURCES else "patient"
    pairs = extract_pairs(heard, corrected)
    if not pairs:
        return []
    with _lock:
        data = _load()
        for p in pairs:
            key = f"{p['from']}→{p['to']}"
            item = data["pairs"].get(key)
            if item is None:
                if len(data["pairs"]) >= MAX_PAIRS:
                    continue
                item = data["pairs"][key] = {"from": p["from"], "to": p["to"], "count": 0, "sources": {},
                                             "examples": [], "status": "pending", "first_at": _now()}
            if item["status"] == "rejected":
                continue                      # 診所已經判斷不要的，不再累計
            item["count"] += 1
            item["sources"][source] = item["sources"].get(source, 0) + 1
            item["last_at"] = _now()
            ex = {"heard": str(heard)[:60], "corrected": str(corrected)[:60], "source": source}
            if ex not in item["examples"]:
                item["examples"] = (item["examples"] + [ex])[-3:]
        _save(data)
    return pairs


def approved_rules() -> List[Dict[str, str]]:
    data = _load()
    rules = [{"from": v["from"], "to": v["to"]} for v in data["pairs"].values() if v.get("status") == "approved"]
    return sorted(rules, key=lambda r: -len(r["from"]))     # 長的先換，避免短規則先把長詞拆壞


def prompt_terms(limit: int = 30) -> List[str]:
    """給台語辨識模型的提示詞：已核准規則的正確寫法。"""
    seen, out = set(), []
    for r in approved_rules():
        if r["to"] not in seen:
            seen.add(r["to"]); out.append(r["to"])
    return out[:limit]


class AsrFeedback(BaseModel):
    heard: str
    corrected: str
    source: Optional[str] = "patient"


class AsrDecision(BaseModel):
    key: str
    action: str                    # approve｜reject｜disable｜restore
    from_text: Optional[str] = None
    to_text: Optional[str] = None


def install(app, verify_admin, admin_page):
    @app.get("/api/asr/rules")
    def asr_rules():
        return {"status": "success", "rules": approved_rules()}

    @app.post("/api/asr/feedback")
    def asr_feedback(req: AsrFeedback):
        source = req.source if req.source in ("patient", "test") else "patient"   # 醫師修正只由後端記錄
        pairs = record(req.heard[:MAX_TEXT], req.corrected[:MAX_TEXT], source)
        return {"status": "success", "learned": len(pairs)}

    @app.get("/api/admin/asr")
    def asr_admin_page(admin_username: str = Depends(verify_admin)):
        return admin_page("asr_admin.html")

    @app.get("/api/admin/asr/data")
    def asr_admin_data(admin_username: str = Depends(verify_admin)):
        items = [{"key": k, **v} for k, v in _load()["pairs"].items()]
        items.sort(key=lambda x: (-x["count"], x.get("last_at") or ""), reverse=False)
        return {"status": "success", "sources": SOURCES,
                "pending": [x for x in items if x["status"] == "pending"],
                "approved": [x for x in items if x["status"] == "approved"],
                "rejected": [x for x in items if x["status"] == "rejected"]}

    @app.post("/api/admin/asr/decide")
    def asr_admin_decide(req: AsrDecision, admin_username: str = Depends(verify_admin)):
        with _lock:
            data = _load()
            item = data["pairs"].get(req.key)
            if item is None:
                return {"status": "error", "message": "找不到這條規則，請重新整理。"}
            if req.action == "approve":
                f = _PUNCT.sub("", req.from_text if req.from_text is not None else item["from"])[:8]
                t = _PUNCT.sub("", req.to_text if req.to_text is not None else item["to"])[:8]
                if len(f) < 2 or not t or f == t:
                    return {"status": "error", "message": "「聽成」至少要 2 個字，且要和「改成」不同。"}
                item["from"], item["to"] = f, t
                item["status"] = "approved"
            elif req.action == "reject":
                item["status"] = "rejected"
            elif req.action in ("disable", "restore"):
                item["status"] = "pending"
            else:
                return {"status": "error", "message": "不支援的動作"}
            item["decided_by"], item["decided_at"] = admin_username, _now()
            _save(data)
        return {"status": "success"}

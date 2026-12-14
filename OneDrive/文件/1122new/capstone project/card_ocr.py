"""健保卡卡面辨識：用本機 RapidOCR 讀出姓名、身分證字號、出生日期。

- 影像只在記憶體裡處理，不寫入硬碟、不上傳、不記錄內容。
- 只讀卡面印刷的字；不會讀晶片，也無法確認這張卡是不是本人持有。
- 身分證字號會做檢查碼驗證，辨識錯一個字通常會被擋下來，而不是登入到別人的帳號。
"""
from __future__ import annotations

import re
import threading
from datetime import date
from typing import Optional

MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_SIDE = 1600

_engine = None
_engine_lock = threading.Lock()

# 台灣身分證字號檢查碼：英文字母對應數字
_LETTER_CODE = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO",
                        [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35]))
_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1", "S": "5", "B": "8", "Z": "2"})
_NAME_STOP = ("中華民國", "全民健康保險", "健保", "健康保險", "保險", "姓名", "出生", "日期", "身分", "身份", "證號", "證字號", "發卡", "有效",
              "卡號", "卡号", "民國", "性別", "年月日", "註記", "卡片", "安全碼", "持卡人", "簽名", "證号", "证号", "身分证", "身份证")


class CardOcrError(Exception):
    pass


def valid_id_number(value: str) -> bool:
    """格式＋檢查碼都正確才算有效（外籍居留證也用同一規則的第二碼 A-D 不在此支援）。"""
    if not re.fullmatch(r"[A-Z][12]\d{8}", value or ""):
        return False
    total = _LETTER_CODE[value[0]] // 10 + (_LETTER_CODE[value[0]] % 10) * 9
    total += sum(int(d) * w for d, w in zip(value[1:9], range(8, 0, -1)))
    total += int(value[9])
    return total % 10 == 0


def find_id_number(text: str) -> Optional[str]:
    compact = re.sub(r"[\s\-_.:：,，]", "", text or "").upper()
    seen = []
    for m in re.finditer(r"[A-Z][0-9OIlSBZ|]{9}", compact):
        raw = m.group(0)
        fixed = raw[0] + raw[1:].translate(_DIGIT_FIX)
        if fixed not in seen:
            seen.append(fixed)
    for candidate in seen:
        if valid_id_number(candidate):
            return candidate
    return None


def _to_iso(year: int, month: int, day: int) -> Optional[str]:
    if year < 1000:
        year += 1911  # 民國年
    try:
        d = date(year, month, day)
    except ValueError:
        return None
    if d > date.today() or year < 1900:
        return None
    return d.isoformat()


def find_birth_date(text: str) -> Optional[str]:
    """優先取「出生」字樣附近的日期；沒有就取最早的合理日期（發卡日、有效期限一定比出生日晚）。"""
    pattern = re.compile(r"(?<!\d)(\d{2,4})\s*[年/.\-]\s*(\d{1,2})\s*[月/.\-]\s*(\d{1,2})(?!\d)")
    found = []
    for m in pattern.finditer(text or ""):
        iso = _to_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if iso:
            found.append((m.start(), iso))
    if not found:
        return None
    for key in re.finditer(r"出\s*生", text or ""):
        near = [item for item in found if 0 <= item[0] - key.end() <= 30]
        if near:
            return near[0][1]
    return min(found, key=lambda item: item[1])[1]


def find_name(lines: list[str]) -> str:
    cleaned = [re.sub(r"\s+", "", l) for l in lines]

    def name_like(line: str) -> bool:
        return bool(re.fullmatch(r"[一-鿿·]{2,4}", line)) and not any(w in line for w in _NAME_STOP)

    for i, line in enumerate(cleaned):
        m = re.search(r"姓名[:：]?([一-鿿·]{2,5})$", line)
        if m and name_like(m.group(1)):
            return m.group(1)
        if line == "姓名":   # 名字和「姓名」同一列時，辨識結果的先後順序不一定，前後各看一行
            for j in (i + 1, i - 1):
                if 0 <= j < len(cleaned) and name_like(cleaned[j]):
                    return cleaned[j]
    return next((l for l in cleaned if name_like(l)), "")


_DIGITISH = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "S": "5", "B": "8", "Z": "2"})


def find_card_number(items: list[tuple[str, float, float]]) -> Optional[str]:
    """健保卡號（卡面左下角的一串數字，10～16 碼）。items＝(文字, 水平位置 0~1, 垂直位置 0~1)；
    有多組數字時，取最靠左下的那一組。"""
    best, best_score = None, None
    for text, cx, cy in items:
        m = re.search(r"\d(?:[\s\-]?\d){9,15}", (text or "").translate(_DIGITISH))
        if not m:
            continue
        digits = re.sub(r"\D", "", m.group(0))
        score = cy - cx   # 越靠下、越靠左分數越高
        if best_score is None or score > best_score:
            best, best_score = digits, score
    return best


def parse_card_text(lines: list[str], items: Optional[list[tuple[str, float, float]]] = None) -> dict:
    text = "\n".join(lines)
    return {"id_number": find_id_number(text), "birth_date": find_birth_date(text), "name": find_name(lines),
            "card_no": find_card_number(items or [])}


def _get_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as exc:  # noqa: BLE001
                raise CardOcrError("尚未安裝健保卡辨識套件，請先執行 setup.bat（或 python -m pip install rapidocr-onnxruntime）。") from exc
            _engine = RapidOCR()
        return _engine


def _decode(image_bytes: bytes):
    import cv2
    import numpy as np
    if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
        raise CardOcrError("圖片太大或是空的，請重新拍攝。")
    img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    if img is None or img.shape[0] < 80 or img.shape[1] < 80:
        raise CardOcrError("無法讀取這張圖片，請重新拍攝。")
    h, w = img.shape[:2]
    scale = MAX_SIDE / max(h, w)
    if scale < 1:
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    return img


def read_card(image_bytes: bytes) -> dict:
    """辨識健保卡照片，回傳 {id_number, birth_date, name}；讀不到的欄位是 None／空字串。"""
    img = _decode(image_bytes)
    engine = _get_engine()
    with _engine_lock:  # 辨識引擎一次只處理一張，避免同時吃滿 CPU
        result, _ = engine(img)
    boxes = sorted(result or [], key=lambda r: (round(min(p[1] for p in r[0]) / 25), min(p[0] for p in r[0])))
    lines = [str(r[1]) for r in boxes if r and len(r) >= 2]
    height, width = img.shape[:2]
    items = [(str(r[1]), sum(p[0] for p in r[0]) / 4 / width, sum(p[1] for p in r[0]) / 4 / height)
             for r in (result or []) if r and len(r) >= 2]
    return parse_card_text(lines, items)

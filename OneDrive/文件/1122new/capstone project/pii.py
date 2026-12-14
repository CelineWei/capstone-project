"""送給外部 AI（OpenAI）前的個資遮蔽，全部在本機完成。

- 身分證字號、手機號碼：格式明確，任何送出的文字都遮蔽。
- 生日：只在聊天掛號（agent_llm.py）遮蔽；問診回答裡的日期多半是發病或受傷時間，遮掉會影響判斷，所以保留。
- 姓名：沒有固定格式，不做自動辨識（避免把「高醫師」或症狀字詞遮錯）；
  只遮已知的姓名（例如已登入病患或聊天中填寫的姓名），由 mask_name 處理。
"""
import re
from typing import Any, Iterable, Optional

ID_RE = re.compile(r"[A-Za-z][12]\d{8}")
PHONE_RE = re.compile(r"09\d{2}[\s-]?\d{3}[\s-]?\d{3}")
BIRTH_RE = re.compile(r"民國\s*\d{2,3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*[日號]?|\d{4}\s*[年/\-.]\s*\d{1,2}\s*[月/\-.]\s*\d{1,2}\s*[日號]?")


def mask_pii(text: Any) -> Any:
    """遮蔽身分證與手機；不是字串就原樣回傳。"""
    if not isinstance(text, str):
        return text
    return PHONE_RE.sub("[手機]", ID_RE.sub("[身分證]", text))


def mask_pii_deep(value: Any) -> Any:
    """dict／list 內所有字串都套用 mask_pii（鍵名不變）。"""
    if isinstance(value, str):
        return mask_pii(value)
    if isinstance(value, dict):
        return {k: mask_pii_deep(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_pii_deep(v) for v in value]
    return value


def mask_name(text: str, names: Iterable[Optional[str]]) -> str:
    """把已知的姓名換成 [姓名]；只處理兩個字以上的姓名，避免單字誤遮。"""
    for name in names:
        name = (name or "").strip()
        if len(name) >= 2:
            text = text.replace(name, "[姓名]")
    return text

"""Local dictionary-based Hanzi -> POJ. This is pronunciation, not an LLM translator.

The original UI text and all clinical/booking data remain unchanged. Reject
unresolved characters instead of letting MMS silently discard them.
"""
import json
from pathlib import Path
import re
import unicodedata

_converter = None


class TextNotSupported(ValueError):
    pass


def _hanzi(char):
    point = ord(char)
    return 0x3400 <= point <= 0x9FFF or 0x20000 <= point <= 0x323AF or 0xF900 <= point <= 0xFAFF


def _get_converter():
    global _converter
    if _converter is None:
        from taibun import Converter
        _converter = Converter(system="POJ", format="mark", sandhi="none", punctuation="format")
    return _converter


def _dictionary():
    data = json.loads(Path(__file__).with_name("taigi_pronunciations.json").read_text(encoding="utf-8"))
    return data["entries"]


def _normalize_poj(value):
    # Taibun emits superscript nasal ⁿ; MMS vocab uses ordinary n.
    # Keep tone marks and dotted o; NFKC would destroy the distinction in some
    # other input formats, so only make this one explicit substitution.
    value = unicodedata.normalize("NFC", value.replace("ⁿ", "n"))
    return value.lower()


def prepare_text(text, text_format="hanzi"):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 240:
        raise TextNotSupported("每段請使用 1～240 個字。")
    if text_format not in {"hanzi", "poj"}:
        raise TextNotSupported("文字格式只支援 hanzi 或 poj。")
    original = text.strip()
    if text_format == "poj":
        if any(_hanzi(c) for c in original) or re.search(r"\d", original):
            raise TextNotSupported("POJ 模式請輸入帶調號的白話字，不要混入漢字或數字調號。")
        romanized = _normalize_poj(original)
        return {"original": original, "romanized": romanized, "method": "explicit-poj", "used_terms": []}
    converter = _get_converter()
    # Read numeric identifiers digit by digit so no digit is rounded, omitted,
    # or expanded into a guessed date/age. Punctuation remains a pause.
    working = unicodedata.normalize("NFKC", original)
    if re.search(r"[A-Za-z]", working):
        raise TextNotSupported("這段含英文字母或代碼，本機台語朗讀不會猜讀；請查看原文，或在檢查頁改用白話字模式。")
    working = re.sub(r"(?<!\d)[-−](\d)", r"負\1", working)
    working = re.sub(r"(?<!\d)\+(\d)", r"正\1", working)
    working = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"百分之\1", working)
    working = re.sub(r"(?<=\d)\.(?=\d)", "點", working)
    working = re.sub(r"(?<=\d):(?=\d)", "點", working)
    working = working.translate(str.maketrans("0123456789", "零一二三四五六七八九"))
    entries = _dictionary()
    by_text = {entry["text"]: entry["poj"] for entry in entries}
    pattern = re.compile("|".join(re.escape(k) for k in sorted(by_text, key=len, reverse=True)))
    parts, used, last = [], [], 0
    for match in pattern.finditer(working):
        if match.start() > last:
            parts.append(converter.get(working[last:match.start()]))
        parts.append(by_text[match.group()])
        used.append(match.group())
        last = match.end()
    if last < len(working):
        parts.append(converter.get(working[last:]))
    romanized = _normalize_poj(" ".join(parts))
    unresolved = sorted(set(c for c in romanized if _hanzi(c)))
    if unresolved:
        raise TextNotSupported("尚無可靠讀音的字：" + "、".join(unresolved[:8]) + "。請先查看文字，或在檢查頁指定白話字讀音。")
    return {"original": original, "romanized": romanized, "method": "dictionary-poj",
            "used_terms": sorted(set(used))}


def tokenizer_input(romanized, vocab):
    """Refuse unsupported letters/marks; strip only punctuation and symbols.

    MMS's own tokenizer otherwise discards out-of-vocabulary characters without
    telling callers. In particular, dropping numbers/negation would be unsafe.
    """
    result, unsupported = [], set()
    for char in _normalize_poj(romanized):
        if char in vocab:
            result.append(char)
        elif char.isspace() or unicodedata.category(char)[0] in {"P", "S"}:
            result.append(" ")
        else:
            unsupported.add(char)
    if unsupported:
        raise TextNotSupported("模型不支援這些讀音字元：" + " ".join(sorted(unsupported)) + "。請確認白話字讀音。")
    value = re.sub(r"\s+", " ", "".join(result)).strip()
    if not value or not any(c.isalpha() for c in value):
        raise TextNotSupported("這段沒有可朗讀的台語讀音。")
    if len(value) > 2000:
        raise TextNotSupported("這段讀音太長，請分成較短句子。")
    return value

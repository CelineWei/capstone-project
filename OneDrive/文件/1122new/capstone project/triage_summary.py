"""問診紀錄整理：醫師補充、注意事項、AI 問診摘要、複診歷史統整。"""
import re
from typing import Any, Dict, List, Optional

from clinical_demo import POLICIES, applicable as clinical_applicable, answered as clinical_answered, screen as clinical_screen
from clinic_config import problem_direction

def _qa_label(qa_answers: Optional[Dict[str, Any]], key: str, default: str) -> str:
    """問診紀錄的題目文字：AI 追問（鍵名 ai_數字）用當時存下來的題目（ai_數字__q），其他用題庫文字。"""
    if re.fullmatch(r"ai_\d+", key or ""):
        return str((qa_answers or {}).get(f"{key}__q") or "AI 追問")
    if key in BG_FIELDS:
        return BG_FIELDS[key]
    if key == "other_parts":
        return "其他不舒服的部位"
    if key == "extraNote":
        return "病患補充"
    # 其他附有題目文字的項目（例如關節角度量測 rom_*）也用存下來的文字
    if (qa_answers or {}).get(f"{key}__q"):
        return str(qa_answers[f"{key}__q"])
    return default


# 問診紀錄 qa_answers 裡以「_」開頭的鍵是診所內部資料（例如 _doctor＝醫師修改與備註），
# 病患送出的資料不能帶這些鍵，回傳給病患時也一律拿掉
DOCTOR_KEY = "_doctor"
BG_FIELDS = {"bg_occupation": "職業／工作型態", "bg_exercise": "運動習慣", "bg_history": "過去骨折／手術／跌倒／骨鬆",
             "bg_treatment": "接受過的治療", "bg_tests": "做過的檢查", "bg_family": "家族／遺傳疾病", "bg_chronic": "慢性病／長期用藥", "bg_allergy": "過敏"}
# 患者注意事項：醫師頁固定顯示在最上方（順序＝重要性）
PRECAUTION_FIELDS = [("bg_allergy", "過敏"), ("bg_chronic", "慢性病／長期用藥"), ("bg_history", "過去病史"),
                     ("bg_treatment", "接受過的治療"), ("bg_tests", "做過的檢查"), ("bg_family", "家族／遺傳疾病")]
_PRECAUTION_RED = ("過敏", "抗凝血", "洗腎", "懷孕")


def build_precautions(answers: Dict[str, Any], flags: Optional[List[str]] = None) -> Dict[str, Any]:
    """一頁式注意事項：過敏、慢性病、病史、治療史、家族史。沒填的欄位回傳 None，讓醫師知道要問。"""
    items = []
    for key, label in PRECAUTION_FIELDS:
        v = str(answers.get(key) or "").strip()
        negative = v in {"都沒有", "沒有", "無", "否", "沒有過敏", "還沒治療過", "還沒做過檢查"}
        level = "none" if not v else "ok" if negative else (
            "red" if key == "bg_allergy" or any(w in v for w in _PRECAUTION_RED) else "info" if key == "bg_tests" else "amber")
        items.append({"key": key, "label": label, "value": v or None, "level": level})
    extra = [f for f in (flags or []) if f not in str(answers.get("bg_history") or "")]
    return {"items": items, "filled": sum(1 for x in items if x["value"]), "past_flags": extra[:8]}


def patient_answers(qa_answers: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """只留病患自己的回答（去掉診所內部資料）。"""
    return {k: v for k, v in (qa_answers or {}).items() if not str(k).startswith("_")}


def doctor_review(qa_answers: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    review = (qa_answers or {}).get(DOCTOR_KEY)
    return review if isinstance(review, dict) else {}


def effective_answers(qa_answers: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """病患原本的回答，套上醫師修正過的內容（原始回答另外保留在 qa_answers 裡，不會被覆蓋）。"""
    base = patient_answers(qa_answers)
    review = doctor_review(qa_answers)
    for k, v in (review.get("edits") or {}).items():
        if k in base:
            base[k] = v
    for k, v in (review.get("added") or {}).items():
        base[k] = v
    return base


def doctor_added_keys(qa_answers: Optional[Dict[str, Any]]) -> set:
    return set((doctor_review(qa_answers).get("added") or {}).keys())


def missing_questions(part: str, answers: Dict[str, Any], q_text: Dict[str, str]) -> List[Dict[str, Any]]:
    """這個部位還沒問到、或病患沒回答（略過／不確定）的題目，給醫師看診時補問。"""
    policy = POLICIES.get(part)
    if not policy:
        return []
    out = []
    for q in policy["questions"]:
        key = q["key"]
        if not clinical_applicable(part, key, answers):
            continue
        level = key.split("_")[0] if key in ("emergency_screen", "urgent_screen") else None
        unanswered = clinical_screen(answers.get(key), part, level) == "unknown" if level else not clinical_answered(answers.get(key))
        if unanswered:
            out.append({"key": key, "question": q_text.get(key) or q["question"], "options": q.get("options") or [],
                        "patient_answer": str(answers.get(key) or "") or None})
    return out


# ===== AI 問診摘要（SOAP 的 S：病患主觀陳述）=====
# 依病患回答用規則組成，不經過語言模型，不會自行增加病患沒說的內容；醫師可以逐列修改。
_SKIP_VALUES = {"", "（略過）", "略過", "跳過", "跳過這題"}
SUMMARY_ROWS = [
    ("chief", "主訴", []),
    ("onset", "發生時間與經過", ["duration", "onset", "injury", "mechanism", "childCause", "injury_detail", "childAge"]),
    ("pain", "疼痛位置與性質", ["location", "general", "lump", "pain", "pain_score"]),
    ("function", "活動與功能影響", ["daily", "motion", "motion_detail", "walk", "walk_detail", "weight", "grip", "function", "function_detail",
                                  "locking", "locking_detail", "swelling", "stiffness", "childActivity", "activity_detail", "growth", "growth_detail", "night"]),
    ("neuro", "麻木／神經症狀", ["numb", "radiate", "neuro_detail"]),
    ("other", "其他症狀／部位", ["other_parts"]),
    ("followup", "AI 追問補充", []),
    ("history", "過去病史", ["risk_history", "history", "bg_history", "bg_treatment", "bg_tests", "bg_family", "tests", "condition", "wound_detail", "openWound", "referral_detail"]),
    ("meds", "加重緩解／用藥過敏", ["trigger", "bg_chronic", "bg_allergy"]),
    ("lifestyle", "職業與運動", ["bg_occupation", "bg_exercise"]),
    ("note", "病患補充", ["extraNote", "goal"]),
]
SUMMARY_KEYS = {k for k, _, _ in SUMMARY_ROWS}


def _val(answers: Dict[str, Any], key: str) -> str:
    v = str(answers.get(key) or "").strip()
    raw = str(answers.get(f"{key}__text") or "").strip()
    if v in _SKIP_VALUES:
        return ""
    # 選項＋病患原話不同時，一起列出，醫師才看得到病患怎麼說
    return f"{v}（原話：{raw}）" if raw and raw != v and not raw.startswith(v) else (raw if raw.startswith(v) and raw else v)


def build_ai_summary(answers: Dict[str, Any], main_complaint: str, body_part: str, doctor_keys: Optional[set] = None) -> List[Dict[str, str]]:
    doctor_keys = doctor_keys or set()
    mark = lambda f, v: f"{v}（醫師補問）" if v and f in doctor_keys else v
    rows = []
    for key, label, fields in SUMMARY_ROWS:
        if key == "chief":
            value = "；".join(x for x in [body_part and f"【{body_part}】", main_complaint] if x)
        elif key == "followup":
            value = "；".join(f"{answers.get(k + '__q') or 'AI 追問'} → {_val(answers, k)}"
                             for k in sorted((k for k in answers if re.fullmatch(r"ai_\d+", str(k))), key=lambda x: int(x[3:])) if _val(answers, k))
        else:
            value = "；".join(v for v in (mark(f, _val(answers, f)) for f in fields) if v)
        if value:
            rows.append({"key": key, "label": label, "value": value})
    return rows


# ===== 歷史統整：複診病人「來過幾次、是不是同一個問題、比上次好還是差」=====
_NEG_HISTORY = {"以上都沒有", "都沒有", "沒有", "無", "否", "不確定", "（略過）", "略過"}


def _pain_score(answers: Dict[str, Any]) -> Optional[int]:
    for k in ("pain_score", "pain_score__text", "pain", "pain__text"):
        m = re.search(r"(\d{1,2})\s*分", str(answers.get(k) or ""))
        if m and 0 <= int(m.group(1)) <= 10:
            return int(m.group(1))
    return None


def build_history_digest(part: str, current: Dict[str, Any], past: List[Dict[str, Any]], visits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """past：這位病人過去的問診紀錄（不含本次），visits：過去的預約。只整理病患說過的內容，不含診斷。"""
    past = sorted(past, key=lambda h: str(h.get("created_at") or ""), reverse=True)
    triage_by_appt = {h.get("appointment_id"): h for h in past}
    appt_date = {v.get("id"): v["appointment_date"] for v in visits}
    when = lambda h: appt_date.get(h.get("appointment_id")) or str(h.get("created_at") or "")[:10]   # 用預約日期，和時間軸一致
    timeline = []
    for v in sorted(visits, key=lambda v: v["appointment_date"], reverse=True)[:8]:
        h = triage_by_appt.get(v.get("id")) or {}
        timeline.append({"date": v["appointment_date"], "doctor": v.get("doctor"), "direction": problem_direction(v.get("department")),
                         "body_part": h.get("body_part"), "main_complaint": h.get("main_complaint"),
                         "has_note": bool(doctor_review(h.get("qa_answers")).get("note"))})
    counts: Dict[str, int] = {}
    for h in past:
        if h.get("body_part"):
            counts[h["body_part"]] = counts.get(h["body_part"], 0) + 1
    repeats = [{"body_part": bp, "times": n, "same_as_now": bp == part} for bp, n in sorted(counts.items(), key=lambda x: (-(x[0] == part), -x[1]))]

    compare = []
    last_same = next((h for h in past if h.get("body_part") == part), None)
    if last_same:
        before = effective_answers(last_same.get("qa_answers"))
        rows = [("疼痛分數", _pain_score(before), _pain_score(current), "分")]
        for key, label in (("duration", "持續時間"), ("motion", "活動受限"), ("weight", "承重"), ("walk", "走路"), ("grip", "握力／手部功能"),
                           ("numb", "麻木無力"), ("radiate", "延伸／麻木"), ("swelling", "腫脹發熱"), ("locking", "卡住／不穩")):
            rows.append((label, _val(before, key) or None, _val(current, key) or None, ""))
        for label, b, n, unit in rows:
            if b is None and n is None:
                continue
            fmt = lambda x: f"{x}{unit}" if x is not None and unit else x
            compare.append({"label": label, "before": fmt(b), "now": fmt(n)})
        new_other = current.get("other_parts") and current.get("other_parts") != before.get("other_parts")
        if new_other:
            compare.append({"label": "其他不舒服部位", "before": before.get("other_parts") or "（無）", "now": current.get("other_parts")})

    last_note = None
    for h in past:
        rv = doctor_review(h.get("qa_answers"))
        if rv.get("note"):
            last_note = {"date": when(h), "body_part": h.get("body_part"), "note": rv["note"], "by": rv.get("by")}
            break

    flags: List[str] = []
    for ans in [current] + [effective_answers(h.get("qa_answers")) for h in past]:
        for key in ("risk_history", "history", "bg_history"):
            for item in re.split(r"[、；;，,]", str(ans.get(key) or "")):
                item = item.strip()
                if item and item not in _NEG_HISTORY and item not in flags and not item.startswith("有，請補充"):
                    flags.append(item)
    return {"visit_count": len(visits), "timeline": timeline, "repeats": repeats,
            "compare_with": when(last_same) if last_same else None, "compare": compare,
            "last_note": last_note, "history_flags": flags[:12]}


def answers_for_model(screens: Dict[str, str]) -> Dict[str, str]:
    return {k: str(v)[:100] for k, v in (screens or {}).items() if k in ("emergency_screen", "urgent_screen")}

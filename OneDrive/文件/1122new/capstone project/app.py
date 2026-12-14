from clinical_demo import POLICIES, notice as clinical_notice, assess as assess_clinical, summarize as summarize_clinical, public_rules, applicable as clinical_applicable, answered as clinical_answered, screen as clinical_screen
import sqlite3
import dataclasses
import json
import pickle
import numpy as np
import os
import re
import secrets
import hashlib
import hmac
import base64
import html as html_lib
import httpx
import traceback
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from consent import CONSENT_REQUIRED_MESSAGE
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse  # 讓 API 可以回傳漂亮網頁
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, field_validator
from sklearn.metrics.pairwise import cosine_similarity
from typing import List, Optional, Dict, Any
from dotenv import load_dotenv
from postgrest.exceptions import APIError
from fastapi import Header
from set_admin_password import hash_password
import sys
import types
import db
from db import (
    BASE_DIR, DB_UNREACHABLE_MESSAGE, explain_db_error, db_error_message,
)
from clinic_config import (
    CLINIC_NAME, ALLOWED_DEPARTMENTS, CATEGORY_LABELS, REFERRAL_CATEGORIES, category_label, problem_direction,
    MAX_PATIENTS_PER_SLOT,
)
from schemas import (
    AnswerRequest, BookingRequest, HistoryRequest, CancelRequest, RescheduleRequest, PatientUpdateRequest,
)
from schedule import (
    DOCTORS, SESSION_TIME_MAP, SESSION_BY_TIME_SLOT, SESSION_ORDER, WEEKDAY_LABELS, get_doctor_sessions,
    get_doctors_by_department, is_session_bookable_now, slot_is_past, get_capacity_map,
)
from auth import (
    verify_password, MAX_LOGIN_ATTEMPTS, LOGIN_LOCKOUT_MINUTES, _failed_login_attempts, _is_locked_out,
    _record_failed_login, verify_admin, _failed_verify_attempts, normalize_birth_date, verify_patient_identity,
    ACCOUNT_FAILED_MESSAGE, issue_session_token, STAFF_COOKIE, STAFF_SESSION_HOURS, issue_staff_cookie,
    staff_from_cookie, patient_from_token, account_profile, _validate_password, _phone_taken_by_other_account,
    issue_card_ticket, read_card_ticket, card_hash,
)
import card_ocr
import time
from triage_summary import (
    _qa_label, DOCTOR_KEY, BG_FIELDS, PRECAUTION_FIELDS, build_precautions, patient_answers, doctor_review,
    effective_answers, doctor_added_keys, missing_questions, SUMMARY_KEYS, build_ai_summary, build_history_digest,
    answers_for_model,
)


class _AppModule(types.ModuleType):
    """相容舊寫法：測試會寫 app.supabase = 假資料庫，這裡把它同步到 db.supabase（各模組實際使用的那一個）。"""

    def __setattr__(self, name, value):
        if name == "supabase":
            db.supabase = value
        super().__setattr__(name, value)


supabase = db.supabase
sys.modules[__name__].__class__ = _AppModule

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"]
)


def _error_response(request: Request, message: str, status_code: int):
    if request.url.path.startswith("/api/admin"):
        return HTMLResponse(
            content=f"<h2 style='text-align:center; color:#c0392b; margin:50px auto; max-width:720px; line-height:1.6;'>{html_lib.escape(message)}</h2>",
            status_code=status_code,
        )
    return JSONResponse(status_code=status_code, content={"status": "error", "message": message})


@app.exception_handler(httpx.HTTPError)
async def handle_db_unreachable(request: Request, exc: httpx.HTTPError):
    print(f"⚠️ 無法連線到 Supabase：{exc}")
    return _error_response(request, DB_UNREACHABLE_MESSAGE, 503)


@app.exception_handler(APIError)
async def handle_supabase_error(request: Request, exc: APIError):
    message = explain_db_error(exc)
    print(f"⚠️ Supabase 回傳錯誤：{exc!r}\n→ {message}")
    return _error_response(request, message, 500)


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception):
    # 其他沒預料到的錯誤：後端視窗印出完整錯誤方便除錯，畫面上顯示錯誤類型而不是只有 Internal Server Error
    traceback.print_exc()
    return _error_response(request, f"系統發生錯誤（{type(exc).__name__}：{exc}），請把後端視窗的錯誤訊息提供給開發人員。", 500)


# ===== RAG 知識庫（本地 SQLite 向量庫，非病人個資） =====
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "vector_store.db")
PKL_PATH = os.path.join(BASE_DIR, "vectorizer.pkl")

def load_sql_data():
    try:
        if not os.path.exists(PKL_PATH) or not os.path.exists(DB_PATH):
            print(f"❌ 找不到知識庫！請先執行 update.py 產生 {DB_PATH}")
            return [], [], None, None

        with open(PKL_PATH, "rb") as f:
            vec = pickle.load(f)

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.execute("SELECT department, content, vector_json FROM medical_chunks")
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            print("⚠ 警告：知識庫是空的！")
            return [], [], None, None

        depts = [r[0] for r in rows]
        conts = [r[1] for r in rows]
        matrix = np.array([json.loads(r[2]) for r in rows]).astype(np.float32)

        print(f"✅ 成功加載 {len(rows)} 筆骨科醫療知識庫資料！")
        return depts, conts, vec, matrix
    except Exception as e:
        print(f"❌ 資料加載失敗: {e}")
        return [], [], None, None


def load_base_sources(count: int) -> List[str]:
    """基礎知識庫每筆的出處（update.py 寫入 source 欄位）；舊版資料庫沒有此欄位時一律顯示「本地骨科知識庫」。"""
    try:
        conn = sqlite3.connect(DB_PATH)
        try:
            rows = conn.execute("SELECT source FROM medical_chunks ORDER BY id").fetchall()
        finally:
            conn.close()
        found = [r[0] or "本地骨科知識庫" for r in rows]
        if len(found) == count:
            return found
    except Exception:
        pass
    return ["本地骨科知識庫"] * count

departments, contents, vectorizer, doc_matrix = load_sql_data()

# ===== API 路由 =====

def _extract_advice(content: str) -> str:
    """從知識庫片段（update.py 組出的「部位：…。症狀：…。建議：…。看診醫師與時段：…」）取出建議那一段。"""
    m = re.search(r"建議：(.*?)。看診醫師", content or "")
    return m.group(1).strip() if m else ""


@app.post("/rag/answer")
def rag_answer(req: AnswerRequest):
    """檢索（TF-IDF）＋GPT 判斷（候選類型只來自檢索結果、理由經程式檢查）；GPT 不合格就只回原本的結果。"""
    result = _rag_retrieve(req)
    if (req.metadata or {}).get("body_part") in POLICIES:
        result["answer"] = clinical_notice((req.metadata or {}).get("body_part")) + "\n" + result.get("answer", "")
    if req.explain and (req.metadata or {}).get("body_part") not in POLICIES and result.get("retrieved_chunks"):
        rule_dept = (req.metadata or {}).get("recommended_department")
        rule_dept = rule_dept if rule_dept in ALLOWED_DEPARTMENTS else None
        verdict = rag_generate.judge(req.question, result["retrieved_chunks"], rule_dept, category_label)
        if verdict:
            note = "AI 綜合判斷（僅限知識庫範圍）：較可能是【%s】。%s" % (verdict["label"], verdict["reason"])
            if rule_dept and not verdict["agrees_with_rule"]:
                note += "\n問診規則判斷為【%s】，兩者不同時請以醫師評估為準。" % category_label(rule_dept)
            result["answer"] += "\n" + note
            result["llm_triage"] = {k: verdict[k] for k in ("department", "label", "agrees_with_rule")}
    return result


def _rag_retrieve(req: AnswerRequest):
    if vectorizer is None:
        rebuild_rag_index()
    if vectorizer is None:
        return {"answer": "知識庫尚未就緒", "retrieved_chunks": [], "agreement": None}

    query_vec = vectorizer.transform([req.question]).toarray().astype(np.float32)
    sims = cosine_similarity(query_vec, doc_matrix)[0]
    ranked = sorted(((i, float(s)) for i, s in enumerate(sims) if s > 0), key=lambda x: x[1], reverse=True)
    # 不是小朋友的問題（部位不是「兒童」、描述也沒提到小孩），就不要拿兒童骨科的資料當依據，
    # 避免成人膝蓋痛被「青少年膝蓋痛」這類片段帶偏
    body_part = (req.metadata or {}).get("body_part")
    ranked = [(i, score) for i, score in ranked if knowledge_matches_part(i, body_part)]
    if body_part and body_part != "兒童" and not re.search(r"小孩|兒童|小朋友|孩子|青少年|寶寶|嬰兒", req.question):
        ranked = [(i, s) for i, s in ranked if departments[i] != "兒童骨科"]
    if not ranked:
        return {"answer": "無法判斷您的症狀，建議先掛骨科門診由醫師評估。", "retrieved_chunks": [], "agreement": None}

    top_k = max(1, req.top_k or 3)
    recommended = (req.metadata or {}).get("recommended_department")
    if recommended not in ALLOWED_DEPARTMENTS:
        recommended = None

    def to_chunk(i, s):
        return {
            "department": departments[i],
            "category_label": category_label(departments[i]),
            "content": contents[i],
            "source": sources[i] if i < len(sources) else CLINIC_BASE_SOURCE,
            "score": s,
            "body_part": knowledge_meta[i].get("body_part") if i < len(knowledge_meta) else None,
            "source_url": knowledge_meta[i].get("source_url") if i < len(knowledge_meta) else None,
            "supports_triage": recommended is not None and departments[i] == recommended,
        }

    hits = [to_chunk(i, s) for i, s in ranked[:top_k]]
    top_dept = departments[ranked[0][0]]

    # 沒有分流結果可以對照（例如單純查詢）：照舊直接回傳最相似的科別
    if recommended is None:
        return {
            "answer": f"根據您的描述，較可能是【{category_label(top_dept)}】相關問題，建議由骨科醫師評估。",
            "retrieved_chunks": hits,
            "agreement": None,
        }

    # 有分流結果：RAG 的角色是「幫分流結果找依據」，不是另外算一個答案跟它打架。
    # 找出知識庫中跟分流科別相符、相似度最高的片段；若不在前幾名也補進來，讓使用者看得到依據。
    supporting = next(((i, s) for i, s in ranked if departments[i] == recommended), None)
    if supporting and not any(h["supports_triage"] for h in hits):
        hits.append(to_chunk(*supporting))

    top_score = ranked[0][1]
    advice = _extract_advice(contents[supporting[0]]) if supporting else ""
    if top_dept == recommended:
        agreement = "agree"
        answer = f"知識庫也支持這個判斷：您的描述與【{category_label(recommended)}】的常見狀況最相符。"
    elif supporting and supporting[1] >= top_score * 0.5:
        agreement = "partial"
        answer = (f"知識庫也找到【{category_label(recommended)}】的相關資料；"
                  f"另外提示您的描述也與【{category_label(top_dept)}】有關，看診時可與醫師討論。")
    else:
        agreement = "differ"
        answer = (f"分流判斷為【{category_label(recommended)}】；"
                  f"知識庫另外提示可能與【{category_label(top_dept)}】有關，看診時可向醫師提出。")
    if advice:
        answer += f"\n參考建議：{advice.rstrip('。.！!')}。"

    return {
        "answer": answer,
        "retrieved_chunks": hits,
        "agreement": agreement,
        "recommended_department": recommended,
    }

class NextQuestionRequest(BaseModel):
    body_part: str
    answers: Dict[str, str] = {}
    remaining_keys: List[str] = []


class MapAnswerRequest(BaseModel):
    body_part: str
    key: str
    text: str


@app.post("/api/triage/map-answer")
def triage_map_answer(req: MapAnswerRequest):
    """問診自由回答：把病患的話對應到題庫選項（OpenAI 輔助、規則把關）；不對應就回 mapped=false，前端維持原文。"""
    question = next((q for q in get_clinic_questions().get(req.body_part) or [] if q["key"] == req.key), None)
    if not question or req.body_part not in POLICIES:
        return {"status": "success", "mapped": False}
    option = answer_mapper.map_answer(req.body_part, req.key, question["question"], question.get("options") or [], req.text)
    return {"status": "success", "mapped": bool(option), "value": option}


class ExtractAnswersRequest(BaseModel):
    body_part: str
    text: str
    skip_keys: List[str] = []


@app.post("/api/triage/extract-answers")
def triage_extract_answers(req: ExtractAnswersRequest):
    """問診：從病患一段話一次抽出多題答案（OpenAI 輔助、規則把關）；警訊題不代答；失敗就回空，照原本逐題問。"""
    if req.body_part not in POLICIES:
        return {"status": "success", "extracted": {}}
    questions = get_clinic_questions().get(req.body_part) or []
    extracted = answer_extractor.extract_answers(req.body_part, questions, req.skip_keys, req.text)
    return {"status": "success", "extracted": extracted}


class AiNextRequest(BaseModel):
    body_part: str
    complaint: str = ""
    screens: Dict[str, str] = {}
    turns: List[Dict[str, str]] = []
    use_history: bool = True


@app.post("/api/triage/ai-next")
def triage_ai_next(req: AiNextRequest, authorization: Optional[str] = Header(default=None)):
    """「不確定看哪科」的 AI 追問：警訊規則先檢查；追問依 RAG 知識片段（登入時加上上次問診，去識別）決定，
    經 ai_interview 檢查才採用；任何失敗回 fallback，前端改問題庫的基本題。"""
    part = req.body_part
    if part not in POLICIES:
        return {"status": "success", "action": "fallback", "reason": "no_policy"}
    turns = [{"q": str(t.get("q", ""))[:200], "a": str(t.get("a", ""))[:300]} for t in req.turns[:ai_interview.MAX_AI_QUESTIONS + 1]]
    answers = {"mainComplaint": req.complaint, **{k: v for k, v in req.screens.items() if k in ("emergency_screen", "urgent_screen")}}
    for i, t in enumerate(turns, 1):
        answers[f"ai_{i}"] = t["a"]
    risk = assess_clinical(answers, part)
    if risk["level"] in ("emergency", "urgent"):
        return {"status": "success", "action": "alert", "message": risk["message"]}
    chunks: list = []
    try:
        query = "。".join([f"部位：{part}", req.complaint] + [t["a"] for t in turns])
        chunks = _rag_retrieve(AnswerRequest(question=query, top_k=4, metadata={"body_part": part})).get("retrieved_chunks", [])
    except Exception:
        chunks = []
    personal = None
    if req.use_history and authorization and db.supabase is not None:
        try:
            patient = patient_from_token(authorization)
            if patient:
                personal = ai_interview.personal_context(build_patient_history(patient))
        except Exception:
            personal = None
    result = ai_interview.next_question(part, req.complaint, answers_for_model(req.screens), turns, chunks, personal)
    if result.get("action") == "ask" and result.get("basis") == "history" and personal:
        result["history_date"] = personal.get("上次問診日期") or ""
    return {"status": "success", **result}


@app.post("/api/triage/next-question")
def triage_next_question(req: NextQuestionRequest):
    """問診追問：從診所題庫的「尚未問過」題目中，由 GPT 挑下一題或判斷可結束；沒有金鑰或失敗就照原順序。"""
    bank = get_clinic_questions().get(req.body_part) or []
    remaining = [q for q in bank if q["key"] in set(req.remaining_keys)]
    chunks = []
    if req.body_part not in POLICIES and remaining and os.getenv("OPENAI_API_KEY"):
        question = "。".join([f"部位：{req.body_part}"] + [str(v) for v in req.answers.values() if str(v).strip()])
        try:
            chunks = _rag_retrieve(AnswerRequest(question=question, top_k=3, metadata={"body_part": req.body_part})).get("retrieved_chunks", [])
        except Exception:
            chunks = []
    choice = triage_questions.choose_next(req.body_part, req.answers, remaining, chunks)
    return {"status": "success", **choice}


@app.get("/api/clinic/info")
def get_clinic_info():
    """診所基本資料：醫師名單與擅長項目、問題類型白話名稱、需轉診的問題類型（前端顯示用）。"""
    return {
        "clinic_name": CLINIC_NAME,
        "doctors": [
            {"name": name, "specialty": info.get("specialty", ""), "departments": info["departments"]}
            for name, info in DOCTORS.items()
        ],
        "category_labels": CATEGORY_LABELS,
        "referral_categories": REFERRAL_CATEGORIES,
    }


@app.get("/api/schedule/clinic")
def get_clinic_schedule(days: int = 7):
    """回傳全診所所有醫師未來 N 天的班表與剩餘名額（直接掛號、指定醫師時使用）。"""
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    doctors = list(DOCTORS.keys())
    now = datetime.now()
    today = now.date()
    capacity = get_capacity_map(doctors, today, today + timedelta(days=days - 1))

    result_days = []
    for offset in range(days):
        check_date = today + timedelta(days=offset)
        date_str = check_date.isoformat()
        slots = []
        for session in SESSION_ORDER:
            for doc in doctors:
                if session not in get_doctor_sessions(doc, check_date) or not is_session_bookable_now(check_date, session, now):
                    continue
                time_slot = SESSION_TIME_MAP[session]
                used = capacity.get((doc, date_str, time_slot), 0)
                slots.append({
                    "doctor": doc,
                    "session": session,
                    "time_slot": time_slot,
                    "remaining": max(MAX_PATIENTS_PER_SLOT - used, 0),
                    "full": used >= MAX_PATIENTS_PER_SLOT,
                })
        result_days.append({"date": date_str, "weekday": WEEKDAY_LABELS[check_date.weekday()], "slots": slots})

    return {"status": "success", "doctors": doctors, "days": result_days}


@app.get("/api/schedule/department/{department}")
def get_department_schedule(department: str, days: int = 7):
    """回傳某科別未來 N 天（預設 7 天）的醫師班表，含每個時段目前剩餘可掛號名額。"""
    if department not in ALLOWED_DEPARTMENTS:
        raise HTTPException(status_code=400, detail=f"科別不正確：{department}")
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    doctors = get_doctors_by_department(department)
    if not doctors:
        return {"status": "success", "department": department, "doctors": [], "days": []}

    now = datetime.now()
    today = now.date()
    date_from = today
    date_to = today + timedelta(days=days - 1)
    capacity = get_capacity_map(doctors, date_from, date_to)

    result_days = []
    for offset in range(days):
        check_date = today + timedelta(days=offset)
        date_str = check_date.isoformat()
        slots = []
        for doc in doctors:
            for session in get_doctor_sessions(doc, check_date):
                if not is_session_bookable_now(check_date, session, now):
                    continue
                time_slot = SESSION_TIME_MAP[session]
                used = capacity.get((doc, date_str, time_slot), 0)
                slots.append({
                    "doctor": doc,
                    "session": session,
                    "time_slot": time_slot,
                    "remaining": max(MAX_PATIENTS_PER_SLOT - used, 0),
                    "full": used >= MAX_PATIENTS_PER_SLOT,
                })
        result_days.append({
            "date": date_str,
            "weekday": WEEKDAY_LABELS[check_date.weekday()],
            "slots": slots,
        })

    return {"status": "success", "department": department, "doctors": doctors, "days": result_days}


@app.get("/api/schedule/next-available")
def get_next_available_slot(department: str, doctor: Optional[str] = None, days: int = 30):
    """AI 自動安排門診用：找出某科別（可選指定醫師）最接近現在、且還有名額的時段。"""
    if department not in ALLOWED_DEPARTMENTS:
        raise HTTPException(status_code=400, detail=f"科別不正確：{department}")
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    candidates = [doctor] if doctor else get_doctors_by_department(department)
    candidates = [d for d in candidates if d in DOCTORS and department in DOCTORS[d]["departments"]]
    if not candidates:
        return {"status": "error", "message": "目前查無可掛號的醫師，請聯絡診所。"}

    now = datetime.now()
    today = now.date()
    date_to = today + timedelta(days=days - 1)
    capacity = get_capacity_map(candidates, today, date_to)

    for offset in range(days):
        check_date = today + timedelta(days=offset)
        date_str = check_date.isoformat()
        for session in SESSION_ORDER:
            if not is_session_bookable_now(check_date, session, now):
                continue
            for doc in candidates:
                if session not in get_doctor_sessions(doc, check_date):
                    continue
                time_slot = SESSION_TIME_MAP[session]
                used = capacity.get((doc, date_str, time_slot), 0)
                if used < MAX_PATIENTS_PER_SLOT:
                    return {
                        "status": "success",
                        "department": department,
                        "category_label": category_label(department),
                        "doctor": doc,
                        "doctor_specialty": DOCTORS[doc].get("specialty", ""),
                        "date": date_str,
                        "session": session,
                        "time_slot": time_slot,
                        "slot": f"{date_str} {time_slot}",
                        "remaining": MAX_PATIENTS_PER_SLOT - used,
                    }

    return {"status": "error", "message": f"未來{days}天內查無可掛號時段，請聯絡診所。"}


@app.post("/api/booking/confirm")
def confirm_booking(req: BookingRequest, authorization: Optional[str] = Header(default=None)):
    if req.qa_answers:
        req.qa_answers = patient_answers(req.qa_answers) or None
    if req.body_part in POLICIES:
        risk = assess_clinical(req.qa_answers or {}, req.body_part)
        if risk['level'] in ('emergency', 'urgent'):
            return {"status": "error", "message": risk['message']}
    if not (req.consent_version or "").strip():
        return {"status": "error", "message": CONSENT_REQUIRED_MESSAGE}
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    doctor_info = DOCTORS.get(req.doctor)
    if not doctor_info:
        return {"status": "error", "message": f"查無此醫師：{req.doctor}"}
    # 小診所情境：病人可以指定任何一位醫師。問題類型不在這位醫師的擅長項目時，
    # 改記成醫師的主要類型，讓 department 欄位永遠對得上醫師（後台與班表查詢才不會亂）
    department = req.department if req.department in doctor_info["departments"] else doctor_info["departments"][0]

    appointment_date, time_slot = (req.slot.split(" ", 1) + [""])[:2]
    time_slot = time_slot or req.slot
    try:
        appt_date_obj = datetime.strptime(appointment_date, "%Y-%m-%d").date()
    except ValueError:
        return {"status": "error", "message": "掛號時段格式不正確"}

    session = SESSION_BY_TIME_SLOT.get(time_slot)
    if session is None or session not in get_doctor_sessions(req.doctor, appt_date_obj):
        return {"status": "error", "message": f"驗證失敗：{req.doctor} 在 {appointment_date} 沒有看診！"}
    if slot_is_past(appt_date_obj, session):
        return {"status": "error", "message": "這個時段已經過了或已開始看診，請選擇其他時段。"}

    try:
        id_number = req.id_number.upper()

        # 以身分證字號為唯一鍵，寫入或更新病人基本資料
        patient_payload = {"id_number": id_number, "name": req.name}
        if req.birth_date:
            normalized_birth = normalize_birth_date(req.birth_date)
            if normalized_birth is None:
                return {"status": "error", "message": "生日格式不正確，請輸入 YYYY/MM/DD，例如 1990/01/01。"}
            patient_payload["birth_date"] = normalized_birth
        if req.phone:
            patient_payload["phone"] = req.phone

        # 已經掛過號的病人：生日必須跟第一次填的一樣，否則任何人都能用別人的身分證字號
        # 掛號並「改掉」對方的生日，再拿來查詢／取消對方的掛號
        existing = db.supabase.table("patients").select("birth_date").eq("id_number", id_number).execute()
        existing_birth = existing.data[0].get("birth_date") if existing.data else None
        if existing_birth and patient_payload.get("birth_date") != existing_birth:
            return {"status": "error", "message": "此身分證字號已有掛號資料，但生日與先前填寫的不符，請確認後再試，或洽診所櫃台。"}

        account = patient_from_token(authorization) if authorization else None
        if account and not account.get("id_number"):
            # 只用健保卡號建立的帳號，第一次掛號時才補上身分證字號與生日（掛號與看診紀錄需要用它對應病人）
            if existing.data:
                return {"status": "error", "message": "這個身分證字號已經有就診資料。請用那張健保卡登入（第一次需讓整張卡面入鏡），或洽診所櫃台合併資料。"}
            db.supabase.table("patients").update(patient_payload).eq("id", account["id"]).execute()
            patient_id = account["id"]
        else:
            patient_res = db.supabase.table("patients").upsert(
                patient_payload,
                on_conflict="id_number"
            ).execute()
            patient_id = patient_res.data[0]["id"]

        # 同一個人同一天同一時段不能重複掛號（不論醫師）
        duplicate = (
            db.supabase.table("appointments").select("id", count="exact")
            .eq("patient_id", patient_id).eq("appointment_date", appointment_date)
            .eq("time_slot", time_slot).eq("status", "confirmed").execute()
        )
        if (duplicate.count or 0) > 0:
            return {"status": "error", "message": f"您在 {appointment_date} {time_slot} 已經有掛號了，請選擇其他時段或到「查詢掛號」修改。"}

        # 用資料庫端的原子操作（advisory lock）檢查容額並新增掛號，避免高併發下
        # 「先查詢再新增」這兩步不同交易，導致容額上限被打破（見 sql/003_atomic_slot_capacity.sql）
        try:
            appt_res = db.supabase.rpc("book_appointment_slot", {
                "p_patient_id": patient_id,
                "p_department": department,
                "p_doctor": req.doctor,
                "p_appointment_date": appointment_date,
                "p_time_slot": time_slot,
                "p_max_per_slot": MAX_PATIENTS_PER_SLOT,
            }).execute()
        except Exception as e:
            if "SLOT_FULL" in str(e):
                return {"status": "error", "message": f"{req.doctor} 在 {appointment_date} {time_slot} 已額滿，請選擇其他時段。"}
            raise

        appt_data = appt_res.data
        if isinstance(appt_data, list):
            appt_data = appt_data[0] if appt_data else None
        appointment_id = appt_data.get("id") if appt_data else None
        # 記下病患同意的說明版本與時間（需先執行 sql/013_booking_consent.sql；還沒執行時只提醒，不擋掛號）
        if appointment_id:
            try:
                db.supabase.table("appointments").update({
                    "consent_version": req.consent_version.strip()[:64],
                    "consent_at": datetime.now(timezone.utc).isoformat(),
                }).eq("id", appointment_id).execute()
            except Exception as e:
                print(f"⚠️ 同意紀錄沒有寫入（請執行 sql/013_booking_consent.sql）：{e}")

        # 若有 AI 問診過程（略過問診直接掛號時不會有），一併存下來供醫師看診前參考
        if req.body_part:
            db.supabase.table("triage_records").insert({
                "appointment_id": appointment_id,
                "patient_id": patient_id,
                "body_part": req.body_part,
                "main_complaint": req.main_complaint,
                "qa_answers": req.qa_answers,
                "recommended_department": req.department,
                "ai_suggestion": req.ai_suggestion,
            }).execute()

        return {"status": "success", "message": f"掛號成功！已為您預約 {req.slot} {req.doctor}。",
                "appointment_no": (appt_data or {}).get("appointment_no")}
    except Exception as e:
        return {"status": "error", "message": db_error_message("存入資料庫失敗", e)}

def build_patient_history(patient: dict) -> dict:
    """組出病人的所有掛號紀錄、上次就診，以及最近一次 AI 問診（登入後帶入先前問答用）。"""
    appt_res = (
        db.supabase.table("appointments")
        .select("id, appointment_no, department, doctor, appointment_date, time_slot, status, created_at")
        .eq("patient_id", patient["id"])
        .order("created_at", desc=True)
        .execute()
    )

    # 一併帶出每次掛號當時的 AI 問診紀錄，讓病人回顧「上次看了什麼問題」
    triage_res = (
        db.supabase.table("triage_records")
        .select("appointment_id, body_part, main_complaint, qa_answers, ai_suggestion, created_at")
        .eq("patient_id", patient["id"])
        .execute()
    )
    triage_rows = triage_res.data or []
    triage_by_appointment = {t["appointment_id"]: t for t in triage_rows if t.get("appointment_id")}

    today_str = datetime.now().date().isoformat()
    history = []
    for a in appt_res.data or []:
        triage = triage_by_appointment.get(a["id"]) or {}
        history.append({
            "name": patient.get("name"),
            "appointment_no": a.get("appointment_no"),
            "department": a["department"],
            "category_label": category_label(a["department"]),
            "doctor": a["doctor"],
            "appointment_date": a["appointment_date"],
            "time_slot": a["time_slot"],
            "slot": f"{a['appointment_date']} {a['time_slot']}",
            "status": a.get("status", "confirmed"),
            "is_past": a["appointment_date"] < today_str,
            "created_at": a["created_at"],
            "body_part": triage.get("body_part"),
            "main_complaint": triage.get("main_complaint"),
            "ai_suggestion": triage.get("ai_suggestion"),
            "qa_answers": patient_answers(triage.get("qa_answers")),
        })

    # 上次就診：看診日期已經過去、且沒有取消的掛號裡，日期最近的一筆
    past_visits = [h for h in history if h["is_past"] and h["status"] != "cancelled"]
    def visit_order(h):
        session = SESSION_BY_TIME_SLOT.get(h["time_slot"])
        return (h["appointment_date"], SESSION_ORDER.index(session) if session in SESSION_ORDER else -1)
    last_visit = max(past_visits, key=visit_order, default=None)

    # 最近一次 AI 問診（不論是否已看診），登入後問診時可以「跟上次一樣」
    last_triage = None
    if triage_rows:
        t = max(triage_rows, key=lambda r: r.get("created_at") or "")
        appt = next((a for a in (appt_res.data or []) if a["id"] == t.get("appointment_id")), {})
        last_triage = {
            "body_part": t.get("body_part"),
            "main_complaint": t.get("main_complaint"),
            "qa_answers": patient_answers(t.get("qa_answers")),
            "department": appt.get("department"),
            "category_label": category_label(appt.get("department")),
            "doctor": appt.get("doctor"),
            "appointment_date": appt.get("appointment_date"),
            "created_at": t.get("created_at"),
        }

    return {"data": history, "last_visit": last_visit, "last_triage": last_triage}


@app.post("/api/booking/history")
def get_booking_history(req: HistoryRequest):
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    try:
        patient, error = verify_patient_identity(req.id_number, req.birth_date, "id, name")
        if error:
            return {"status": "error", "message": error}

        return {"status": "success", **build_patient_history(patient)}
    except Exception as e:
        return {"status": "error", "message": db_error_message("查詢失敗", e)}

@app.post("/api/booking/cancel")
def cancel_booking(req: CancelRequest):
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    try:
        patient, error = verify_patient_identity(req.id_number, req.birth_date)
        if error:
            return {"status": "error", "message": error}
        patient_id = patient["id"]

        appt_res = (
            db.supabase.table("appointments")
            .select("id, status, doctor, appointment_date, time_slot")
            .eq("patient_id", patient_id)
            .eq("appointment_no", req.appointment_no)
            .execute()
        )
        if not appt_res.data:
            return {"status": "error", "message": "查無此掛號紀錄，或身分證字號不符。"}
        appt = appt_res.data[0]
        if appt["status"] == "cancelled":
            return {"status": "error", "message": "此掛號已經是取消狀態。"}

        db.supabase.table("appointments").update({"status": "cancelled"}).eq("id", appt["id"]).execute()
        return {"status": "success", "message": f"已為您取消 {appt['appointment_date']} {appt['time_slot']} {appt['doctor']} 的掛號。"}
    except Exception as e:
        return {"status": "error", "message": db_error_message("取消掛號失敗", e)}

@app.post("/api/booking/reschedule")
def reschedule_booking(req: RescheduleRequest):
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    try:
        patient, error = verify_patient_identity(req.id_number, req.birth_date)
        if error:
            return {"status": "error", "message": error}
        patient_id = patient["id"]

        appt_res = (
            db.supabase.table("appointments")
            .select("id, patient_id, status, doctor, department")
            .eq("patient_id", patient_id)
            .eq("appointment_no", req.appointment_no)
            .execute()
        )
        if not appt_res.data:
            return {"status": "error", "message": "查無此掛號紀錄，或身分證字號不符。"}
        appt = appt_res.data[0]
        if appt["status"] != "confirmed":
            return {"status": "error", "message": "此掛號目前狀態無法改期。"}

        doctor = req.new_doctor or appt["doctor"]
        new_department = appt["department"]
        if doctor != appt["doctor"]:
            doctor_info = DOCTORS.get(doctor)
            if not doctor_info:
                return {"status": "error", "message": f"查無此醫師：{doctor}"}
            # 診所內任何醫師都可以改掛；問題類型不在新醫師擅長項目時，改記成新醫師的主要類型
            if new_department not in doctor_info["departments"]:
                new_department = doctor_info["departments"][0]
        new_date, new_time_slot = (req.new_slot.split(" ", 1) + [""])[:2]
        new_time_slot = new_time_slot or req.new_slot
        try:
            new_date_obj = datetime.strptime(new_date, "%Y-%m-%d").date()
        except ValueError:
            return {"status": "error", "message": "新的時段格式不正確"}

        new_session = SESSION_BY_TIME_SLOT.get(new_time_slot)
        if new_session is None or new_session not in get_doctor_sessions(doctor, new_date_obj):
            return {"status": "error", "message": f"驗證失敗：{doctor} 在該時段沒有看診！"}
        if slot_is_past(new_date_obj, new_session):
            return {"status": "error", "message": "這個時段已經過了或已開始看診，請選擇其他時段。"}
        same_time = (
            db.supabase.table("appointments").select("id", count="exact")
            .eq("patient_id", appt["patient_id"]).eq("appointment_date", new_date)
            .eq("time_slot", new_time_slot).eq("status", "confirmed").neq("id", appt["id"]).execute()
        )
        if (same_time.count or 0) > 0:
            return {"status": "error", "message": f"您在 {new_date} {new_time_slot} 已經有其他掛號了。"}

        existing = (
            db.supabase.table("appointments")
            .select("id", count="exact")
            .eq("doctor", doctor)
            .eq("appointment_date", new_date)
            .eq("time_slot", new_time_slot)
            .eq("status", "confirmed")
            .execute()
        )
        if (existing.count or 0) >= MAX_PATIENTS_PER_SLOT:
            return {"status": "error", "message": f"{doctor} 在 {new_date} {new_time_slot} 已額滿，請選擇其他時段。"}

        db.supabase.table("appointments").update({
            "doctor": doctor,
            "department": new_department,
            "appointment_date": new_date,
            "time_slot": new_time_slot,
        }).eq("id", appt["id"]).execute()

        return {"status": "success", "message": f"已為您改期至 {new_date} {new_time_slot} {doctor}。"}
    except Exception as e:
        return {"status": "error", "message": db_error_message("改期失敗", e)}


class StaffLoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/staff/login")
def staff_login(req: StaffLoginRequest, request: Request):
    if db.supabase is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"})
    username = req.username.strip()
    if _is_locked_out(username):
        return JSONResponse(status_code=429, content={"status": "error", "message": f"登入失敗次數過多，請 {LOGIN_LOCKOUT_MINUTES} 分鐘後再試。"})
    res = db.supabase.table("admin_users").select("password").eq("username", username).execute()
    if not res.data or not verify_password(req.password, res.data[0]["password"]):
        _record_failed_login(username)
        return JSONResponse(status_code=401, content={"status": "error", "message": "帳號或密碼錯誤。"})
    response = JSONResponse(content={"status": "success", "username": username})
    response.set_cookie(STAFF_COOKIE, issue_staff_cookie(username, res.data[0]["password"]), max_age=STAFF_SESSION_HOURS * 3600,
                        httponly=True, samesite="strict", secure=request.url.scheme == "https", path="/")
    return response


@app.post("/api/staff/logout")
def staff_logout():
    response = JSONResponse(content={"status": "success"})
    response.delete_cookie(STAFF_COOKIE, path="/")
    return response


@app.get("/api/staff/me")
def staff_me(request: Request):
    username = staff_from_cookie(request.cookies.get(STAFF_COOKIE))
    if not username:
        return JSONResponse(status_code=401, content={"status": "error", "message": "尚未登入。"})
    return {"status": "success", "username": username}


@app.get("/staff", response_class=HTMLResponse)
def staff_page():
    with open(os.path.join(BASE_DIR, "staff.html"), encoding="utf-8") as f:
        return HTMLResponse(f.read())


import pages
app.include_router(pages.router)


class CardScanRequest(BaseModel):
    image: str   # 健保卡照片（data URL 或純 base64）；只在記憶體辨識，不會儲存


class CardRegisterRequest(BaseModel):
    ticket: str   # 拍卡辨識後發的憑證，內含身分證字號與生日
    name: str
    phone: str
    id_number: str = ""    # 拍卡只讀到卡號時，由病患補填
    birth_date: str = ""

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v):
        v = v.strip()
        if not re.match(r"^09\d{8}$", v):
            raise ValueError("手機格式不正確，需為 09 開頭的 10 位數字")
        return v


# 健保卡辨識很吃 CPU：同一個來源 10 分鐘內最多 30 次，避免被拿來狂刷或當成猜身分證的工具
_card_scan_times = {}


def _card_scan_limited(key: str) -> bool:
    now = time.time()
    recent = [t for t in _card_scan_times.get(key, []) if now - t < 600]
    if len(recent) >= 30:
        _card_scan_times[key] = recent
        return True
    recent.append(now)
    _card_scan_times[key] = recent
    return False


def _random_password_hash() -> str:
    """病患帳號改用健保卡登入、不再有密碼；這個隨機雜湊沒有人知道明文，只用來簽發與撤銷登入憑證。"""
    return hash_password(secrets.token_urlsafe(32))


def _patient_by_card_hash(chash: str):
    """用卡號雜湊找已綁定的病人；資料庫還沒加 card_hash 欄位（還沒執行 sql/011）時視為找不到，改走身分證＋生日。"""
    try:
        res = db.supabase.table("patients").select("id, name, id_number, birth_date, phone, password_hash").eq("card_hash", chash).execute()
    except Exception:
        return None
    return res.data[0] if res.data else None


def _bind_card_hash(patient_id: str, chash: str) -> None:
    try:
        db.supabase.table("patients").update({"card_hash": chash}).eq("id", patient_id).execute()
    except Exception:
        pass   # 欄位不存在，或這個卡號已綁給別人：不影響登入，只是下次還要再拍身分證＋生日


def _ensure_password_hash(patient: dict) -> dict:
    if not patient.get("password_hash"):   # 以前只掛過號、還沒有帳號：第一次拍卡時自動啟用
        patient["password_hash"] = _random_password_hash()
        db.supabase.table("patients").update({"password_hash": patient["password_hash"]}).eq("id", patient["id"]).execute()
    return patient


def _card_session(patient: dict, message: str = "") -> dict:
    return {"status": "success", "message": message, "token": issue_session_token(patient["id"], patient["password_hash"]),
            "profile": account_profile(patient)}


@app.post("/api/account/card-scan")
def card_scan(req: CardScanRequest, request: Request):
    """拍健保卡登入。身分證字號＋出生日期與資料庫相符就登入；系統裡還沒有這個人則回傳憑證，讓前端補手機建立帳號。

    限制：只讀得到卡面印刷的字，無法確認拿卡的人就是本人（和「身分證＋生日」查就診紀錄的信任程度相同）。
    """
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}
    client = request.client.host if request.client else "unknown"
    if _card_scan_limited(client):
        return JSONResponse(status_code=429, content={"status": "error", "message": "辨識次數過多，請稍後再試。"})
    try:
        raw = req.image.split(",", 1)[1] if req.image.startswith("data:") else req.image
        image_bytes = base64.b64decode(raw, validate=False)
    except Exception:
        return {"status": "error", "message": "圖片格式不正確，請重新拍攝。"}
    try:
        card = card_ocr.read_card(image_bytes)
    except card_ocr.CardOcrError as e:
        return {"status": "error", "message": str(e)}
    except Exception:
        return {"status": "error", "message": "健保卡辨識失敗，請重新拍攝。"}
    chash = card_hash(card["card_no"]) if card.get("card_no") else ""
    try:
        # 1) 卡號已經綁定過：只靠卡號就能登入
        owner = _patient_by_card_hash(chash) if chash else None
        if owner:   # 已綁定：只看卡號，不比對姓名、身分證字號（辨識出來的其他欄位完全不使用）
            return _card_session(_ensure_password_hash(owner))
        # 2) 第一次用這張卡（或舊資料還沒綁定卡號）：需要身分證字號＋出生日期，確認後順便綁定卡號
        if not card["id_number"] or not card["birth_date"]:
            if chash:   # 只讀到卡號：第一次使用也只靠卡號建立帳號，身分證字號等第一次掛號時再補
                return {"status": "need_register", "ticket": issue_card_ticket("", "", chash),
                        "name": card["name"], "id_number": "", "birth_date": ""}
            return {"status": "error", "message": "沒有讀到健保卡的卡號。請把健保卡平放、讓左下角的卡號清楚入鏡、避免反光，再拍一次。"}
        existing = db.supabase.table("patients").select("id").eq("id_number", card["id_number"]).execute()
        if not existing.data:
            return {"status": "need_register", "ticket": issue_card_ticket(card["id_number"], card["birth_date"], chash),
                    "name": card["name"], "id_number": card["id_number"], "birth_date": card["birth_date"].replace("-", "/")}
        patient, error = verify_patient_identity(card["id_number"], card["birth_date"], "id, name, id_number, birth_date, phone, password_hash")
        if error:
            return {"status": "error", "message": error}
        patient = _ensure_password_hash(patient)
        if chash:
            _bind_card_hash(patient["id"], chash)
        return _card_session(patient)
    except Exception as e:
        return {"status": "error", "message": db_error_message("登入失敗", e)}


class IdLoginRequest(BaseModel):
    id_number: str
    birth_date: str


@app.post("/api/account/id-login")
def id_login(req: IdLoginRequest, request: Request):
    """身分證字號＋出生日期登入（和拍健保卡並存）。系統裡還沒有這個人則回傳憑證，讓前端補姓名與手機建立帳號。"""
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}
    id_number = req.id_number.strip().upper()
    try:
        existing = db.supabase.table("patients").select("id").eq("id_number", id_number).execute()
        if not existing.data:
            if not card_ocr.valid_id_number(id_number):
                return {"status": "error", "message": "身分證字號格式不正確，請重新輸入。"}
            birth = normalize_birth_date(req.birth_date)
            if birth is None:
                return {"status": "error", "message": "生日格式不正確，請輸入 YYYY/MM/DD，例如 1990/01/01。"}
            return {"status": "need_register", "ticket": issue_card_ticket(id_number, birth, ""),
                    "name": "", "id_number": id_number, "birth_date": birth.replace("-", "/")}
        patient, error = verify_patient_identity(id_number, req.birth_date, "id, name, id_number, birth_date, phone, password_hash")
        if error:
            return {"status": "error", "message": error}
        return _card_session(_ensure_password_hash(patient))
    except Exception as e:
        return {"status": "error", "message": db_error_message("登入失敗", e)}


@app.post("/api/account/card-register")
def card_register(req: CardRegisterRequest):
    """第一次拍健保卡後建立帳號：身分證字號與生日取自拍卡憑證，姓名與手機由病患確認。"""
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}
    card = read_card_ticket(req.ticket)
    if not card:
        return {"status": "error", "message": "拍卡憑證已過期，請重新拍攝健保卡。"}
    id_number, birth, chash = card
    if not id_number:   # 憑證沒有身分證：用病患填的
        id_number = req.id_number.strip().upper()
        birth = normalize_birth_date(req.birth_date) or ""
        if not card_ocr.valid_id_number(id_number):
            return {"status": "error", "message": "請輸入正確的身分證字號。"}
        if not birth:
            return {"status": "error", "message": "請輸入出生日期，格式 YYYY/MM/DD，例如 1990/01/01。"}
    name = req.name.strip()
    if not (2 <= len(name) <= 20):
        return {"status": "error", "message": "請確認姓名（2～20 個字）。"}
    try:
        if id_number and db.supabase.table("patients").select("id").eq("id_number", id_number).execute().data:
            return {"status": "error", "message": "這個身分證字號已經有帳號，請用身分證字號與生日登入。"}
        if chash and _patient_by_card_hash(chash):
            return {"status": "error", "message": "這張健保卡已經有帳號，請重新拍攝登入。"}
        if _phone_taken_by_other_account(req.phone, None):
            return {"status": "error", "message": "這支手機已經綁定其他帳號；家人共用手機時，請填寫自己的手機。"}
        password_hash = _random_password_hash()
        payload = {"name": name, "phone": req.phone, "password_hash": password_hash}
        if id_number:
            payload.update({"id_number": id_number, "birth_date": birth})
        elif not chash:
            return {"status": "error", "message": "拍卡憑證不完整，請重新拍攝健保卡。"}
        try:
            created = db.supabase.table("patients").insert({**payload, "card_hash": chash} if chash else payload).execute()
        except Exception:
            if not chash or not id_number:
                raise   # 只靠卡號的帳號，欄位還沒準備好（sql/011）就無法建立
            created = db.supabase.table("patients").insert(payload).execute()   # 還沒有 card_hash 欄位：先建立帳號，不綁卡號
        patient = {**payload, "id": created.data[0]["id"]}
        return _card_session(patient, "帳號建立完成！")
    except Exception as e:
        return {"status": "error", "message": db_error_message("建立帳號失敗", e)}


@app.get("/api/account/me")
def get_my_account(authorization: Optional[str] = Header(default=None)):
    """登入後取得個人資料、就診紀錄與最近一次問診（前端帶入用）。"""
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}
    patient = patient_from_token(authorization)
    if not patient:
        return JSONResponse(status_code=401, content={"status": "error", "message": "登入已過期，請重新登入。"})
    return {"status": "success", "profile": account_profile(patient), **build_patient_history(patient)}


@app.post("/api/patient/update")
def update_patient_contact(req: PatientUpdateRequest):
    """修改預約聯絡資訊（手機）。"""
    if db.supabase is None:
        return {"status": "error", "message": "Supabase 尚未設定，請聯絡系統管理員。"}

    try:
        patient, error = verify_patient_identity(req.id_number, req.birth_date)
        if error:
            return {"status": "error", "message": error}
        if _phone_taken_by_other_account(req.phone, patient["id"]):
            return {"status": "error", "message": "這支手機已經綁定其他帳號，請改用其他手機號碼。"}

        db.supabase.table("patients").update({"phone": req.phone}).eq("id", patient["id"]).execute()
        return {"status": "success", "message": f"已將聯絡手機更新為 {req.phone}。"}
    except Exception as e:
        return {"status": "error", "message": db_error_message("修改資料失敗", e)}

# ===== 診所自訂：問診題目與診所知識（診所專屬 RAG）=====
# 問診題目：預設在 clinic_default_questions.json；診所在「診所設定頁」改過的部位存在 clinic_questions 表，
#           有自訂就用自訂、沒有就用預設，前端開啟時向 /api/clinic/questions 取得。
# 診所知識：存在 clinic_knowledge 表，跟 medical_sheet.csv 的基礎知識庫合併成同一個 RAG 索引。
CLINIC_BASE_SOURCE = "本地骨科知識庫"
with open(os.path.join(BASE_DIR, "clinic_default_questions.json"), encoding="utf-8") as _f:
    DEFAULT_QUESTIONS: Dict[str, List[Dict[str, Any]]] = json.load(_f)
BODY_PARTS = list(DEFAULT_QUESTIONS.keys())
sources: List[str] = []
knowledge_meta: List[dict] = []


def _clinic_rows(table: str, active_only: bool = False) -> list:
    """讀取診所自訂資料；還沒執行 sql/005_clinic_customization.sql 時回傳空列表，系統照常用預設值。"""
    if db.supabase is None:
        return []
    try:
        q = db.supabase.table(table).select("*")
        if active_only:
            q = q.eq("active", True)
        return q.execute().data or []
    except Exception as e:
        print(f"⚠️ 讀取 {table} 失敗（若尚未執行 sql/005_clinic_customization.sql 可忽略）：{e}")
        return []


def get_clinic_questions() -> Dict[str, List[Dict[str, Any]]]:
    merged = {part: [dict(q) for q in qs] for part, qs in DEFAULT_QUESTIONS.items()}
    custom: Dict[str, list] = defaultdict(list)
    for row in _clinic_rows("clinic_questions"):
        custom[row["body_part"]].append(row)
    for part, rows in custom.items():
        rows.sort(key=lambda r: r.get("sort_order") or 0)
        merged[part] = [{"key": r["q_key"], "question": r["question"], "options": r.get("options") or []} for r in rows]
    # 每個部位保留其必要題目；新增題目仍可使用。篩檢題固定，避免改文字後規則失去意義。
    for part, policy in POLICIES.items():
        custom = {q['key']: q for q in merged.get(part, [])}
        core = [dict(q if q['key'] in ('emergency_screen', 'urgent_screen') else custom.get(q['key'], q)) for q in policy['questions']]
        merged[part] = core + [q for q in merged.get(part, []) if q['key'] not in {x['key'] for x in core}]
    return merged


def clinic_knowledge_content(row: dict) -> str:
    # 跟 update.py 的格式一致，_extract_advice 才取得到「建議」那一段
    return (f"部位：{row.get('body_part') or '不限'}。症狀：{row.get('keywords') or ''}。"
            f"建議：{row.get('content') or ''}。看診醫師與時段：{CLINIC_NAME}。警告：{row.get('warning') or ''}")


def load_reference_knowledge() -> list:
    """附出處的權威衛教整理（AAOS OrthoInfo、衛福部等），皆為草稿、待骨科醫師確認；檔案不存在或壞掉時略過。"""
    try:
        with open(os.path.join(BASE_DIR, "clinic_reference_knowledge.json"), encoding="utf-8") as ref_file:
            return json.load(ref_file)
    except (OSError, ValueError):
        return []


def rebuild_rag_index():
    """重建 RAG 索引：基礎知識庫（vector_store.db）＋診所知識（clinic_knowledge 表）。"""
    global departments, contents, sources, vectorizer, doc_matrix, knowledge_meta
    base_depts, base_contents, base_vec, base_matrix = load_sql_data()
    knowledge_meta = [{"body_part": (re.search(r"部位：([^。]+)", c) or [None, ""])[1], "source_url": "", "review_status": "base"} for c in base_contents]
    clinic = _clinic_rows("clinic_knowledge", active_only=True)
    custom_count = len(clinic)
    with open(os.path.join(BASE_DIR, "clinic_demo_knowledge.json"), encoding="utf-8") as demo_file:
        clinic += [r for r in json.load(demo_file) if r.get("active", True)]
    clinic += [r for r in load_reference_knowledge() if r.get("active", True)]
    if not clinic:
        departments, contents, vectorizer, doc_matrix = base_depts, base_contents, base_vec, base_matrix
        sources = load_base_sources(len(base_contents))
        return
    knowledge_meta += [{"body_part": r.get("body_part") or "不限", "source_url": r.get("source_url") or "", "review_status": r.get("review_status") or "clinic"} for r in clinic]
    from sklearn.feature_extraction.text import TfidfVectorizer
    departments = list(base_depts) + [r.get("department") for r in clinic]
    contents = list(base_contents) + [clinic_knowledge_content(r) for r in clinic]
    sources = load_base_sources(len(base_contents)) + [
        f"{('附出處衛教（待醫師確認）' if r.get('source_name') else '示範草稿（待醫師確認）') if r.get('review_status') == 'draft' else '診所知識'}：{r.get('title') or '未命名'}"
        + (f"｜出處：{r['source_name']}（{r.get('source_url') or ''}）" if r.get("source_name") else "")
        for r in clinic]
    vectorizer = TfidfVectorizer(ngram_range=(1, 3), analyzer="char_wb")
    doc_matrix = vectorizer.fit_transform(contents).toarray().astype(np.float32)
    print(f"✅ RAG 索引：基礎知識 {len(base_contents)} 筆＋診所自訂 {custom_count} 筆＋示範知識 {len(clinic)-custom_count} 筆")


@app.on_event("startup")
def _build_index_on_startup():
    rebuild_rag_index()


def knowledge_matches_part(index, body_part):
    if not body_part or index >= len(knowledge_meta):
        return True
    meta = knowledge_meta[index]
    tag = meta.get("body_part") or "不限"
    # 草稿嚴格依本次部位檢索；通用知識和基礎庫的非題庫部位仍可補充。
    if meta.get("review_status") == "draft":
        return tag == body_part
    return tag not in POLICIES or tag == body_part


def rag_search(text: str, top_k: int = 3, body_part: Optional[str] = None) -> list:
    if vectorizer is None or not text:
        return []
    sims = cosine_similarity(vectorizer.transform([text]).toarray().astype(np.float32), doc_matrix)[0]
    ranked = sorted(((i, float(s)) for i, s in enumerate(sims) if s > 0 and knowledge_matches_part(i, body_part)), key=lambda x: x[1], reverse=True)[:top_k]
    return [{"department": departments[i], "category_label": category_label(departments[i]), "content": contents[i],
             "source": sources[i] if i < len(sources) else CLINIC_BASE_SOURCE, "score": s} for i, s in ranked]


class QuestionItem(BaseModel):
    key: Optional[str] = None
    question: str
    options: Optional[List[str]] = None


class QuestionSetRequest(BaseModel):
    questions: List[QuestionItem]


class KnowledgeRequest(BaseModel):
    id: Optional[str] = None
    title: str
    body_part: Optional[str] = None
    department: Optional[str] = None
    keywords: Optional[str] = ""
    content: str
    warning: Optional[str] = ""
    source_name: Optional[str] = ""
    source_url: Optional[str] = ""
    active: bool = True


@app.get("/api/clinic/questions")
def public_clinic_questions():
    return {"status": "success", "questions": get_clinic_questions(), "clinical_rules": public_rules(), "protocol_version": "ortho-demo-2026-10-13-v2"}


@app.get("/api/admin/clinic/data")
def admin_clinic_data(admin_username: str = Depends(verify_admin)):
    custom_parts = sorted({r["body_part"] for r in _clinic_rows("clinic_questions")})
    knowledge = sorted(_clinic_rows("clinic_knowledge"), key=lambda r: r.get("created_at") or "")
    with open(os.path.join(BASE_DIR, "clinic_demo_knowledge.json"), encoding="utf-8") as demo_file:
        demo_knowledge = json.load(demo_file) + load_reference_knowledge()
    return {
        "status": "success",
        "demo_knowledge": demo_knowledge,
        "clinical_rules": public_rules(),
        "body_parts": BODY_PARTS,
        "questions": get_clinic_questions(),
        "custom_parts": custom_parts,
        "knowledge": knowledge,
        "categories": CATEGORY_LABELS,
    }


@app.put("/api/admin/clinic/questions/{body_part}")
def admin_save_questions(body_part: str, req: QuestionSetRequest, admin_username: str = Depends(verify_admin)):
    if body_part not in BODY_PARTS:
        raise HTTPException(status_code=400, detail=f"部位不正確：{body_part}")
    items = [q for q in req.questions if q.question.strip()]
    if not items:
        return {"status": "error", "message": "至少要有一題。"}
    used = set()
    rows = []
    for idx, q in enumerate(items):
        key = (q.key or "").strip() or f"q{idx + 1}"
        while key in used:
            key = f"{key}_{idx + 1}"
        used.add(key)
        options = [o.strip() for o in (q.options or []) if o.strip()]
        rows.append({"body_part": body_part, "sort_order": idx, "q_key": key, "question": q.question.strip(), "options": options})
    db.supabase.table("clinic_questions").delete().eq("body_part", body_part).execute()
    db.supabase.table("clinic_questions").insert(rows).execute()
    return {"status": "success", "message": f"已儲存「{body_part}」的 {len(rows)} 題問診題目。"}


@app.delete("/api/admin/clinic/questions/{body_part}")
def admin_reset_questions(body_part: str, admin_username: str = Depends(verify_admin)):
    db.supabase.table("clinic_questions").delete().eq("body_part", body_part).execute()
    return {"status": "success", "message": f"「{body_part}」已恢復成系統預設題目。"}


@app.post("/api/admin/clinic/knowledge")
def admin_save_knowledge(req: KnowledgeRequest, admin_username: str = Depends(verify_admin)):
    if req.department and req.department not in ALLOWED_DEPARTMENTS:
        return {"status": "error", "message": "問題類型不正確。"}
    if not req.title.strip() or not req.content.strip():
        return {"status": "error", "message": "標題與內容都要填寫。"}
    payload = {
        "title": req.title.strip(), "body_part": (req.body_part or "").strip() or None, "department": req.department or None,
        "keywords": (req.keywords or "").strip(), "content": req.content.strip(), "warning": (req.warning or "").strip(),
        "active": req.active, "updated_at": datetime.utcnow().isoformat(),
    }
    source_name, source_url = (req.source_name or "").strip(), (req.source_url or "").strip()
    if source_url and not all(re.match(r"^https?://\S+$", u.strip()) for u in source_url.split(";")):
        return {"status": "error", "message": "出處網址要以 http:// 或 https:// 開頭（多個網址用分號隔開）。"}
    if source_url and not source_name:
        return {"status": "error", "message": "有填出處網址時，也請填寫出處名稱。"}
    payload.update({"source_name": source_name or None, "source_url": source_url or None})
    table = db.supabase.table("clinic_knowledge")
    try:
        if req.id:
            table.update(payload).eq("id", req.id).execute()
        else:
            table.insert(payload).execute()
    except Exception as e:
        if "source_" not in str(e):
            raise
        return {"status": "error", "message": "資料庫還沒有出處欄位，請先在 Supabase SQL Editor 執行 sql/012_knowledge_source.sql。"}
    rebuild_rag_index()
    return {"status": "success", "message": "已儲存，AI 知識庫已更新。" + ("" if source_name else "（這筆沒有標示出處）")}


@app.delete("/api/admin/clinic/knowledge/{knowledge_id}")
def admin_delete_knowledge(knowledge_id: str, admin_username: str = Depends(verify_admin)):
    db.supabase.table("clinic_knowledge").delete().eq("id", knowledge_id).execute()
    rebuild_rag_index()
    return {"status": "success", "message": "已刪除，AI 知識庫已更新。"}


def _age(birth: Optional[str], on_date: str) -> Optional[int]:
    try:
        b = datetime.strptime(birth, "%Y-%m-%d").date()
        d = datetime.strptime(on_date, "%Y-%m-%d").date()
        return d.year - b.year - ((d.month, d.day) < (b.month, b.day))
    except Exception:
        return None


@app.get("/api/admin/today-data")
def admin_today_data(date: Optional[str] = None, doctor: Optional[str] = None, admin_username: str = Depends(verify_admin)):
    """醫師看診前摘要：某一天（預設今天）的看診清單，含問診問答、過去看診紀錄與相關的診所知識。"""
    date = date or datetime.now().date().isoformat()
    appts = [a for a in (db.supabase.table("appointments")
                         .select("id, appointment_no, patient_id, department, doctor, appointment_date, time_slot, status")
                         .eq("appointment_date", date).execute().data or [])
             if a.get("status") != "cancelled" and (not doctor or a["doctor"] == doctor)]
    patient_ids = list({a["patient_id"] for a in appts})
    patients = {p["id"]: p for p in (db.supabase.table("patients").select("id, patient_no, name, birth_date, id_number")
                                     .in_("id", patient_ids).execute().data or [])} if patient_ids else {}
    triage = {t["appointment_id"]: t for t in (db.supabase.table("triage_records")
                                               .select("appointment_id, body_part, main_complaint, qa_answers, ai_suggestion")
                                               .in_("appointment_id", [a["id"] for a in appts]).execute().data or [])} if appts else {}
    all_visits = (db.supabase.table("appointments").select("id, patient_id, appointment_date, doctor, department, status")
                  .in_("patient_id", patient_ids).execute().data or []) if patient_ids else []
    questions = get_clinic_questions()
    past_triage = (db.supabase.table("triage_records")
        .select("patient_id, appointment_id, body_part, main_complaint, qa_answers, created_at")
        .in_("patient_id", patient_ids).execute().data or []) if patient_ids else []

    items = []
    for a in appts:
        p = patients.get(a["patient_id"], {})
        t = triage.get(a["id"]) or {}
        past = sorted([v for v in all_visits if v["patient_id"] == a["patient_id"] and v["appointment_date"] < date
                       and v.get("status") != "cancelled"], key=lambda v: v["appointment_date"])
        # 題目文字：先找目前的題目；病人回答後診所又改過題目的話，再用系統預設題目對應，都找不到才顯示代碼
        part = t.get("body_part") or ""
        q_text = {q["key"]: q["question"] for q in DEFAULT_QUESTIONS.get(part, [])}
        q_text.update({q["key"]: q["question"] for q in questions.get(part, [])})
        raw = t.get("qa_answers") or {}
        added_keys = doctor_added_keys(raw)
        original = patient_answers(raw)
        eff = effective_answers(raw)
        review = doctor_review(raw)
        hidden = lambda k: k in ("mainComplaint", "other_parts") or k.endswith("__q") or k.startswith("rom_") or k.startswith("bg_")
        qa = [{"key": k, "question": _qa_label(raw, k, q_text.get(k) or (f"{q_text.get(k[:-6], k[:-6])}（病患點選／原話）" if k.endswith("__text") else
                                                              f"{q_text.get(k[:-7], k[:-7])}（第一次回答，系統判斷不出，已請病患再答）" if k.endswith("__first") else k)),
               "answer": v, "original": original.get(k) if k not in added_keys and str(original.get(k)) != str(v) else None,
               "source": "doctor" if k in added_keys else "patient"}
              for k, v in eff.items() if not hidden(k)]
        main_complaint = review.get("main_complaint") or t.get("main_complaint")
        summary_edits = review.get("summary_edits") or {}
        ai_summary = []
        added_keys = doctor_added_keys(raw)
        for row in build_ai_summary(eff, main_complaint or "", part, added_keys) if t else []:
            edited = summary_edits.get(row["key"])
            ai_summary.append({**row, "value": edited or row["value"], "original": row["value"] if edited else None})
        search_text = " ".join(filter(None, [t.get("body_part"), main_complaint] + [str(x["answer"]) for x in qa]))
        hits = rag_search(search_text, top_k=3, body_part=part) if search_text else []
        session = SESSION_BY_TIME_SLOT.get(a["time_slot"])
        items.append({
            "clinical_summary": summarize_clinical(part, eff),
            "appointment_id": a["id"],
            "ai_summary": ai_summary,
            "missing_questions": missing_questions(part, eff, q_text) if t else [],
            "history_digest": build_history_digest(part, eff,
                [h for h in past_triage if h.get("patient_id") == a["patient_id"] and h.get("appointment_id") != a["id"] and str(h.get("created_at") or "")[:10] < date],
                past),
            "has_triage": bool(t),
            "direction": problem_direction(a["department"]),
            "background": [{"label": BG_FIELDS[k], "value": eff[k]} for k in BG_FIELDS if eff.get(k)],
            "precautions": None,   # 下面補上（需要歷史統整的病史）
            "other_parts": eff.get("other_parts") or "",
            "doctor_review": {"note": review.get("note") or "", "updated_at": review.get("updated_at"), "by": review.get("by"),
                              "main_complaint_original": t.get("main_complaint") if review.get("main_complaint") else None},
            "previous_questionnaires": sorted([
                {"date": h.get("created_at"), "body_part": h.get("body_part"), "main_complaint": h.get("main_complaint"),
                 "answers": [{"key": k, "question": _qa_label(h.get("qa_answers"), k, next((q["question"] for q in questions.get(h.get("body_part"), []) if q["key"] == k), k)), "answer": str(v)}
                             for k, v in effective_answers(h.get("qa_answers")).items() if k != "mainComplaint" and not k.endswith("__q")]}
                for h in past_triage if h.get("patient_id") == a["patient_id"] and h.get("appointment_id") != a["id"]
                and str(h.get("created_at") or "")[:10] < date
            ], key=lambda h: str(h["date"] or ""), reverse=True)[:5],
            "appointment_no": a.get("appointment_no"),
            "doctor": a["doctor"],
            "time_slot": a["time_slot"],
            "session_order": SESSION_ORDER.index(session) if session in SESSION_ORDER else 9,
            "patient_name": p.get("name"),
            "patient_no": p.get("patient_no"),
            # 性別由身分證字號第二碼判斷（1 男、2 女）；不把身分證字號本身傳到畫面
            "gender": {"1": "男", "2": "女"}.get(str(p.get("id_number") or "")[1:2], ""),
            "age": _age(p.get("birth_date"), date),
            "visit_type": "有過去預約" if past else "無過去預約",
            "past_visit_count": len(past),
            "last_visit": ({"date": past[-1]["appointment_date"], "doctor": past[-1]["doctor"],
                            "category_label": category_label(past[-1]["department"])} if past else None),
            "category_label": category_label(a["department"]),
            "body_part": t.get("body_part"),
            "main_complaint": main_complaint,
            "qa": qa,
            "ai_suggestion": t.get("ai_suggestion"),
            "knowledge": [{"source": h["source"], "advice": _extract_advice(h["content"]),
                           "warning": (re.search(r"警告：(.*)$", h["content"]) or [None, ""])[1]} for h in hits],
        })
        _it = items[-1]
        _past_same_patient = sorted([h for h in past_triage if h.get("patient_id") == a["patient_id"] and h.get("appointment_id") != a["id"]
                                     and str(h.get("created_at") or "")[:10] < date],
                                    key=lambda h: str(h.get("created_at") or ""), reverse=True)
        _prec_src = dict(eff)
        _prec_from = {}
        for _k, _ in PRECAUTION_FIELDS:      # 這次沒填 → 帶入最近一次問診填過的
            if str(_prec_src.get(_k) or "").strip():
                continue
            for _h in _past_same_patient:
                _v = effective_answers(_h.get("qa_answers")).get(_k)
                if str(_v or "").strip():
                    _prec_src[_k] = _v
                    _prec_from[_k] = str(_h.get("created_at") or "")[:10]
                    break
        _prec = build_precautions(_prec_src, (_it.get("history_digest") or {}).get("history_flags"))
        for _x in _prec["items"]:
            _x["from_date"] = _prec_from.get(_x["key"])
        _it["precautions"] = _prec
    items.sort(key=lambda x: (x["session_order"], x["doctor"], x["appointment_no"] or 0))
    return {"status": "success", "date": date, "doctors": list(DOCTORS.keys()), "items": items}


class TriageReviewRequest(BaseModel):
    added: Optional[Dict[str, str]] = None
    main_complaint: Optional[str] = None
    summary_edits: Optional[Dict[str, str]] = None
    edits: Optional[Dict[str, str]] = None
    note: Optional[str] = None


@app.post("/api/admin/triage/{appointment_id}/review")
def save_triage_review(appointment_id: str, req: TriageReviewRequest, admin_username: str = Depends(verify_admin)):
    """醫師修正 AI 整理的內容、加備註。病患原始回答一律保留，修改內容另存在 qa_answers["_doctor"]。"""
    try:
        rows = (db.supabase.table("triage_records").select("appointment_id, body_part, main_complaint, qa_answers")
                .eq("appointment_id", appointment_id).execute().data or [])
        if not rows:
            return JSONResponse(status_code=404, content={"status": "error", "message": "這筆掛號沒有問診紀錄。"})
        raw = rows[0].get("qa_answers") or {}
        original = patient_answers(raw)
        review = dict(doctor_review(raw))
        edits = dict(review.get("edits") or {})
        added = dict(review.get("added") or {})
        part_keys = {q["key"] for q in POLICIES.get(rows[0].get("body_part") or "", {}).get("questions", [])}
        for k, v in (req.added or {}).items():
            # 只能補「這個部位題庫裡、病患沒有回答」的題目；注意事項（bg_*）沒填的醫師也可以補
            if k in BG_FIELDS:
                if str(original.get(k) or "").strip():
                    continue
            elif k not in part_keys:
                continue
            if k in ("emergency_screen", "urgent_screen"):
                if clinical_screen(original.get(k), rows[0].get("body_part"), k.split("_")[0]) != "unknown":
                    continue                    # 病患已明確回答的警訊題不能用補問覆蓋
            elif clinical_answered(original.get(k)):
                continue
            v = str(v).strip()[:500]
            if v:
                added[k] = v
            else:
                added.pop(k, None)
        review["added"] = added
        for k, v in (req.edits or {}).items():
            if k in added:                      # 醫師補問的內容，修改就直接更新
                v = str(v).strip()[:500]
                if v: added[k] = v
                continue
            if k not in original or str(k).startswith("_"):
                continue
            v = str(v).strip()[:500]
            if v == str(original[k]).strip() or not v:
                edits.pop(k, None)          # 改回原樣＝取消修改
            else:
                if edits.get(k) != v:
                    try:                    # 醫師更正病患回答裡的錯字 → 候選語音修正規則（後台核准才生效）
                        asr_learning.record(str(original[k]), v, "doctor")
                    except Exception as e:
                        print("語音學習紀錄失敗：", e)
                edits[k] = v
        review["edits"] = edits
        if req.summary_edits is not None:
            se = dict(review.get("summary_edits") or {})
            auto = {r["key"]: r["value"] for r in build_ai_summary(effective_answers({**raw, DOCTOR_KEY: review}), rows[0].get("main_complaint") or "", "")}
            for k, v in req.summary_edits.items():
                if k not in SUMMARY_KEYS or k == "chief":
                    continue
                v = str(v).strip()[:1000]
                if not v or v == auto.get(k, ""):
                    se.pop(k, None)
                else:
                    se[k] = v
            review["summary_edits"] = se
        if req.main_complaint is not None:
            mc = req.main_complaint.strip()[:300]
            review["main_complaint"] = mc if mc and mc != (rows[0].get("main_complaint") or "") else None
        if req.note is not None:
            review["note"] = req.note.strip()[:2000]
        review["by"] = admin_username
        review["updated_at"] = datetime.now().isoformat(timespec="minutes")
        db.supabase.table("triage_records").update({"qa_answers": {**raw, DOCTOR_KEY: review}}).eq("appointment_id", appointment_id).execute()
        return {"status": "success", "updated_at": review["updated_at"], "by": admin_username}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": db_error_message("儲存失敗", e)})


def _admin_page(filename: str) -> HTMLResponse:
    with open(os.path.join(BASE_DIR, filename), encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.get("/api/admin/today", response_class=HTMLResponse)
def admin_today_page(admin_username: str = Depends(verify_admin)):
    return _admin_page("admin_today.html")


@app.get("/api/admin/clinic", response_class=HTMLResponse)
def admin_clinic_page(admin_username: str = Depends(verify_admin)):
    return _admin_page("admin_clinic.html")


# ===== 聊天式掛號助理（規則版代理人，邏輯在 agent.py）=====
# 代理人的「工具」直接沿用既有的後端功能，身分驗證、防超賣、班表檢查都照常把關。
import agent as chat_agent
import agent_llm
import rag_generate
import triage_questions
import answer_mapper
import answer_extractor
import ai_interview
from pydantic import ValidationError


def _call_tool(fn, model_cls, **kwargs):
    try:
        return fn(model_cls(**kwargs))
    except ValidationError as e:
        return {"status": "error", "message": "；".join(err["msg"].replace("Value error, ", "") for err in e.errors())}


AGENT_TOOLS = chat_agent.AgentTools(
    questions=lambda part: get_clinic_questions().get(part) or get_clinic_questions().get("未明", []),
    next_available=lambda department, doctor: get_next_available_slot(department, doctor),
    clinic_schedule=lambda days: get_clinic_schedule(days),
    # 直接呼叫（不是經過 HTTP）時要明確給 authorization，否則會拿到 FastAPI 的 Header 預設物件
    book=lambda payload: _call_tool(lambda r: confirm_booking(r, authorization=None), BookingRequest, **payload),
    history=lambda id_number, birth: _call_tool(get_booking_history, HistoryRequest, id_number=id_number, birth_date=birth),
    cancel=lambda id_number, birth, no: _call_tool(cancel_booking, CancelRequest, id_number=id_number, birth_date=birth, appointment_no=no),
    reschedule=lambda id_number, birth, no, new_slot, new_doctor: _call_tool(
        reschedule_booking, RescheduleRequest, id_number=id_number, birth_date=birth, appointment_no=no,
        new_slot=new_slot, new_doctor=new_doctor),
    rag=lambda question, metadata: rag_answer(AnswerRequest(question=question, top_k=3, metadata=metadata, explain=False)),
    doctors=DOCTORS,
    category_labels=CATEGORY_LABELS,
    referral_categories=REFERRAL_CATEGORIES,
    ai_next=lambda part, complaint, screens, turns: triage_ai_next(
        AiNextRequest(body_part=part, complaint=complaint, screens=screens, turns=turns, use_history=False), authorization=None),
)


class AgentChatRequest(BaseModel):
    message: str = ""
    state: Optional[Dict[str, Any]] = None
    consent_version: Optional[str] = None  # 網頁「使用前說明」同意的版本，掛號時一併送出


@app.post("/api/agent/chat")
def agent_chat(req: AgentChatRequest, authorization: Optional[str] = Header(default=None)):
    """聊天式掛號助理：前端每一輪送「使用者這句話＋上一輪的對話狀態」，回傳助理的回覆、新狀態與快捷回覆。"""
    profile = None
    if authorization and db.supabase is not None:
        patient = patient_from_token(authorization)
        profile = account_profile(patient) if patient else None
    # 網頁已在同意畫面同意：掛號時帶上同意版本（沒同意就沒有，後端會擋下掛號）
    # 已登入的病患：掛號時帶上登入憑證，與表單掛號一樣對應到同一個帳號
    tools = dataclasses.replace(AGENT_TOOLS, book=lambda payload: _call_tool(
        lambda r: confirm_booking(r, authorization=authorization), BookingRequest,
        **{**payload, "consent_version": payload.get("consent_version") or req.consent_version}))
    if (req.state or {}).get("clinical_demo") or chat_agent.has_symptom(req.message):
        state = req.state if (req.state or {}).get("clinical_demo") else None
        response = chat_agent.handle_turn(state, req.message, tools, profile=profile)
        response["state"]["clinical_demo"] = True
        return response
    # 有設定 OPENAI_API_KEY 就用 LLM 版；沒設定或呼叫失敗時退回規則版（兩種版本的對話狀態不通用，切換時重新開始）
    if agent_llm.llm_enabled():
        state = req.state if (req.state or {}).get("mode") == "llm" else None
        try:
            return agent_llm.handle_turn_llm(state, req.message, tools, profile=profile)
        except Exception:
            traceback.print_exc()
    state = None if (req.state or {}).get("mode") == "llm" else req.state
    return chat_agent.handle_turn(state, req.message, tools, profile=profile)


import admin_bookings
app.include_router(admin_bookings.router)
import schedule_admin  # 後台「醫師班表」：每週固定班表與單日請假／加開
app.include_router(schedule_admin.router)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)

# LINE 通知模組（未設定 LINE 時不影響既有掛號）
import line_bot
line_bot.install(app, lambda: db.supabase, patient_from_token)
# LINE 聊天（查詢／取消／改期）：沿用網頁版聊天助理的規則版流程，只開放給已綁定的病患
line_bot.set_chat_handler(lambda state, text, profile: chat_agent.handle_turn(
    state, text, AGENT_TOOLS,
    profile={'name': profile.get('name'), 'id_number': profile.get('id_number'),
             'birth_date': profile.get('birth_date'), 'phone': profile.get('phone')},
    require_consent=True))  # LINE 沒有網頁同意畫面：第一次使用在對話裡同意

# 台語語音辨識（Breeze-ASR-26，本機執行；未安裝 faster-whisper 時不影響其他功能）
import asr_learning
asr_learning.install(app, verify_admin, _admin_page)
import taigi_asr
taigi_asr.PROMPT_EXTRA = asr_learning.prompt_terms     # 診所核准的學習規則，也提示給台語辨識模型
taigi_asr.install(app)

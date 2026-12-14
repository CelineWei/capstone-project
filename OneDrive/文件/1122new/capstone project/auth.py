"""登入與身分驗證：後台管理員、醫院方 cookie、病人身分（身分證＋生日）、病患帳號 token。"""
import base64
import hashlib
import hmac
import os
import secrets
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import db
from db import SUPABASE_SERVICE_ROLE_KEY

# ===== 後台管理員登入驗證（帳密存在 Supabase 的 admin_users 表）=====
# 設定/修改密碼請用 set_admin_password.py，不需要手寫 SQL。
# 密碼以 PBKDF2-SHA256 雜湊存放（格式：pbkdf2_sha256$迭代次數$salt$hash），
# 資料庫外洩也不會直接曝露原始密碼。
security = HTTPBasic(auto_error=False)  # auto_error=False：沒帶 Basic 時改看登入頁發的 cookie

def verify_password(plain_password: str, stored_value: str) -> bool:
    try:
        algorithm, iterations, salt_hex, hash_hex = stored_value.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, AttributeError):
        return False

    actual = hashlib.pbkdf2_hmac("sha256", plain_password.encode("utf-8"), salt, int(iterations))
    return secrets.compare_digest(actual, expected)

# 後台登入失敗次數限制（記憶體內即可，示範用途不需要跨行程共享）：
# 同一帳號 15 分鐘內失敗滿 5 次就先鎖住，避免密碼被暴力破解。
MAX_LOGIN_ATTEMPTS = 5
LOGIN_LOCKOUT_MINUTES = 15
_failed_login_attempts = defaultdict(list)

def _is_locked_out(username: str) -> bool:
    window_start = datetime.utcnow() - timedelta(minutes=LOGIN_LOCKOUT_MINUTES)
    recent = [t for t in _failed_login_attempts[username] if t > window_start]
    _failed_login_attempts[username] = recent
    return len(recent) >= MAX_LOGIN_ATTEMPTS

def _record_failed_login(username: str):
    _failed_login_attempts[username].append(datetime.utcnow())

def verify_admin(request: Request, credentials: Optional[HTTPBasicCredentials] = Depends(security)) -> str:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="帳號或密碼錯誤",
        headers={"WWW-Authenticate": "Basic"},
    )
    if db.supabase is None:
        raise HTTPException(status_code=503, detail="Supabase 尚未設定")

    if credentials is None:
        # 沒帶 Basic：看醫院方登入頁（/staff）發的 cookie
        username = staff_from_cookie(request.cookies.get(STAFF_COOKIE))
        if username:
            return username
        # 用瀏覽器開後台頁面（要 HTML）就導到登入頁；API 呼叫仍然回 401
        if "text/html" in request.headers.get("accept", ""):
            raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/staff"})
        raise unauthorized

    if _is_locked_out(credentials.username):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"登入失敗次數過多，請 {LOGIN_LOCKOUT_MINUTES} 分鐘後再試。",
        )

    res = db.supabase.table("admin_users").select("password").eq("username", credentials.username).execute()
    if not res.data:
        _record_failed_login(credentials.username)
        raise unauthorized

    stored_password = res.data[0]["password"]
    if not verify_password(credentials.password, stored_password):
        _record_failed_login(credentials.username)
        raise unauthorized

    return credentials.username

# ===== 病人身分驗證（身分證字號＋生日）=====
# 同一身分證字號 15 分鐘內驗證失敗滿 5 次就先鎖住，避免有人用猜生日的方式硬試
MAX_VERIFY_ATTEMPTS = 5
VERIFY_LOCKOUT_MINUTES = 15
_failed_verify_attempts = defaultdict(list)
# 查無此人跟生日不符回同一句話，不透露「這個身分證字號有沒有掛過號」
VERIFY_FAILED_MESSAGE = "查無資料，或身分證字號與生日不符。"


def normalize_birth_date(value: str) -> Optional[str]:
    """把 1990/1/1、1990-01-01、1990.01.01 等寫法統一成 YYYY-MM-DD，格式不對回傳 None。"""
    v = (value or "").strip().replace("/", "-").replace(".", "-")
    try:
        return datetime.strptime(v, "%Y-%m-%d").date().isoformat()
    except ValueError:
        pass
    # 其他常見寫法（民國年、79/01/01、19900101、全形數字…）共用聊天助理的生日解析
    from agent import parse_birth
    b = parse_birth(value or "")
    return b.replace("/", "-") if b else None


def verify_patient_identity(id_number: str, birth_date: str, fields: str = "id"):
    """驗證身分證字號＋生日，成功回傳 (patient, None)，失敗回傳 (None, 錯誤訊息)。"""
    id_number = (id_number or "").strip().upper()
    window_start = datetime.utcnow() - timedelta(minutes=VERIFY_LOCKOUT_MINUTES)
    recent = [t for t in _failed_verify_attempts[id_number] if t > window_start]
    _failed_verify_attempts[id_number] = recent
    if len(recent) >= MAX_VERIFY_ATTEMPTS:
        return None, f"驗證失敗次數過多，請 {VERIFY_LOCKOUT_MINUTES} 分鐘後再試，或洽診所櫃台。"

    birth = normalize_birth_date(birth_date)
    if birth is None:
        return None, "生日格式不正確，請輸入 YYYY/MM/DD，例如 1990/01/01。"

    select_fields = fields if "birth_date" in fields else f"{fields}, birth_date"
    res = db.supabase.table("patients").select(select_fields).eq("id_number", id_number).execute()
    patient = res.data[0] if res.data else None
    if not patient or patient.get("birth_date") != birth:
        _failed_verify_attempts[id_number].append(datetime.utcnow())
        return None, VERIFY_FAILED_MESSAGE

    _failed_verify_attempts.pop(id_number, None)
    return patient, None

# ===== 病患帳號（手機號碼或身分證字號＋密碼）=====
# 登入後：個人資料自動帶入、直接看到就診紀錄、問診時可帶入上次的回答。
# 登入憑證是後端簽章的 token（不另外建 session 表）；簽章裡包含密碼雜湊，改密碼後舊 token 自動失效。
SESSION_DAYS = 7
SESSION_SECRET = (os.environ.get("SESSION_SECRET")
                  or hashlib.sha256(f"patient-session|{SUPABASE_SERVICE_ROLE_KEY or 'dev'}".encode()).hexdigest())
ACCOUNT_FAILED_MESSAGE = "帳號或密碼錯誤。"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: str, password_hash: str) -> str:
    return _b64(hmac.new(SESSION_SECRET.encode(), f"{payload}|{password_hash}".encode(), hashlib.sha256).digest())


def issue_session_token(patient_id: str, password_hash: str) -> str:
    expires = int((datetime.utcnow() + timedelta(days=SESSION_DAYS)).timestamp())
    payload = f"{patient_id}.{expires}"
    return f"{_b64(payload.encode())}.{_sign(payload, password_hash)}"


# ===== 醫院方登入頁（/staff）=====
# 帳密仍然是 admin_users 表（用 set_admin_password.py 設定），登入成功後發一個簽章 cookie，
# 之後開掛號總覽／今日看診／診所設定就不用再跳出瀏覽器的帳密視窗。
# cookie 是 HttpOnly + SameSite=Strict（跨網站的請求不會帶上），8 小時過期；簽章含密碼雜湊，改密碼後舊 cookie 自動失效。
STAFF_COOKIE = "staff_session"
STAFF_SESSION_HOURS = 8


def issue_staff_cookie(username: str, password_hash: str) -> str:
    expires = int((datetime.utcnow() + timedelta(hours=STAFF_SESSION_HOURS)).timestamp())
    payload = f"staff|{username}|{expires}"
    return f"{_b64(payload.encode())}.{_sign(payload, password_hash)}"


def staff_from_cookie(value: Optional[str]) -> Optional[str]:
    """驗證醫院方 cookie，回傳帳號；無效或過期回傳 None。"""
    if not value or db.supabase is None:
        return None
    try:
        payload_b64, signature = value.split(".")
        payload = _unb64(payload_b64).decode()
        kind, username, expires = payload.split("|")
        if kind != "staff" or int(expires) < datetime.utcnow().timestamp():
            return None
    except Exception:
        return None
    res = db.supabase.table("admin_users").select("password").eq("username", username).execute()
    if not res.data:
        return None
    if not secrets.compare_digest(signature, _sign(payload, res.data[0]["password"])):
        return None
    return username

# ===== 健保卡登入 =====
# 第一次拍卡、系統裡還沒有這個人時，後端發一張 10 分鐘有效的「拍卡憑證」（簽章含身分證字號與生日），
# 建立帳號時必須帶著它，這樣身分證字號與生日只能來自剛剛辨識到的卡面，不能自己亂填。
CARD_TICKET_MINUTES = 10


def card_hash(card_no: str) -> str:
    """健保卡號不直接存進資料庫，只存加了密鑰的雜湊；資料庫外洩也看不到卡號。"""
    digits = "".join(ch for ch in (card_no or "") if ch.isdigit())
    return _b64(hmac.new(SESSION_SECRET.encode(), f"nhi-card|{digits}".encode(), hashlib.sha256).digest())


def issue_card_ticket(id_number: str, birth_date: str, card_hash_value: str = "") -> str:
    expires = int((datetime.utcnow() + timedelta(minutes=CARD_TICKET_MINUTES)).timestamp())
    payload = f"card|{id_number}|{birth_date}|{card_hash_value}|{expires}"
    return f"{_b64(payload.encode())}.{_sign(payload, 'card-ticket')}"


def read_card_ticket(ticket: str):
    """驗證拍卡憑證，成功回傳 (身分證字號, 生日, 卡號雜湊)，無效或過期回傳 None。"""
    try:
        payload_b64, signature = (ticket or "").split(".")
        payload = _unb64(payload_b64).decode()
        kind, id_number, birth, card_hash_value, expires = payload.split("|")
        if kind != "card" or int(expires) < datetime.utcnow().timestamp():
            return None
    except Exception:
        return None
    if not secrets.compare_digest(signature, _sign(payload, "card-ticket")):
        return None
    return id_number, birth, card_hash_value


def patient_from_token(authorization: Optional[str]):
    """驗證登入 token，回傳病人資料；無效或過期回傳 None。"""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    try:
        payload_b64, signature = authorization[7:].strip().split(".")
        payload = _unb64(payload_b64).decode()
        patient_id, expires = payload.rsplit(".", 1)
        if int(expires) < datetime.utcnow().timestamp():
            return None
    except Exception:
        return None
    res = db.supabase.table("patients").select("id, name, id_number, birth_date, phone, password_hash").eq("id", patient_id).execute()
    patient = res.data[0] if res.data else None
    if not patient or not patient.get("password_hash"):
        return None
    if not secrets.compare_digest(signature, _sign(payload, patient["password_hash"])):
        return None
    return patient


def account_profile(patient: dict) -> dict:
    birth = patient.get("birth_date") or ""
    return {
        "name": patient.get("name"),
        "id_number": patient.get("id_number"),
        "birth_date": birth.replace("-", "/"),
        "phone": patient.get("phone"),
    }


def _validate_password(password: str) -> Optional[str]:
    if len(password or "") < 6:
        return "密碼至少需要 6 個字元。"
    return None


def _phone_taken_by_other_account(phone: str, patient_id: Optional[str]) -> bool:
    res = db.supabase.table("patients").select("id, password_hash").eq("phone", phone).execute()
    return any(r.get("password_hash") and r["id"] != patient_id for r in (res.data or []))

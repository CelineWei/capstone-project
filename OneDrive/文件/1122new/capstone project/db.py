"""Supabase 連線與資料庫錯誤訊息。

其他模組一律寫 db.supabase（呼叫當下才取值），不要 from db import supabase，
這樣測試把 db.supabase 換成假的資料庫時，所有模組才會一起換掉。
"""
import os
from typing import Optional

import httpx
from dotenv import load_dotenv
from postgrest.exceptions import APIError
from supabase import create_client, Client

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# ===== 連不到 Supabase 時的友善錯誤訊息 =====
# 常見原因：網路不通（學校／公司 Wi-Fi 擋連線）、Supabase 免費專案超過一週沒用被自動暫停。
# 不處理的話會噴一大串 Traceback，前端只看到「請確認後端是否已啟動」，很難找到真正原因。
DB_UNREACHABLE_MESSAGE = (
    "目前無法連線到 Supabase 資料庫。請確認：① 電腦網路是否正常（可改用手機熱點）；"
    "② Supabase 專案是否被暫停（登入 supabase.com，若顯示 paused 請按 Restore project）。"
)


def explain_db_error(e: Exception) -> Optional[str]:
    """把 Supabase 常見錯誤翻成看得懂的原因與處理方式；不認得的錯誤回傳 None。"""
    if isinstance(e, httpx.HTTPError):
        return DB_UNREACHABLE_MESSAGE
    if not isinstance(e, APIError):
        return None
    code = str(e.code or "")
    text = " ".join(str(x or "") for x in (e.message, e.details, e.hint)).lower()
    if code == "23502" and "id_number" in text:
        return "Supabase 的 patients.id_number 還不能空白：請到 SQL Editor 執行 sql/011_card_number.sql。"
    if ("doctor_weekly_schedule" in text or "doctor_schedule_overrides" in text) and (code in ("42P01", "PGRST205") or "does not exist" in text or "could not find the table" in text):
        return "Supabase 還沒建立醫師班表資料表：請到 SQL Editor 執行 sql/009_doctor_schedule.sql。"
    if ("clinic_questions" in text or "clinic_knowledge" in text) and (code in ("42P01", "PGRST205") or "does not exist" in text or "could not find the table" in text):
        return "Supabase 還沒建立診所自訂資料表：請到 SQL Editor 執行 sql/005_clinic_customization.sql。"
    if code in ("42P01", "PGRST205") or "does not exist" in text or "could not find the table" in text:
        return "Supabase 資料庫還沒建立資料表：請到 Supabase 專案的 SQL Editor，貼上並執行 sql/schema.sql。"
    if code in ("42703", "PGRST204") or "column" in text and ("not exist" in text or "could not find" in text):
        if "card_hash" in text:
            return "Supabase 還沒加上健保卡卡號欄位：請到 SQL Editor 執行 sql/011_card_number.sql。"
        if "password_hash" in text:
            return "Supabase 還沒加上病患帳號欄位：請到 SQL Editor 執行 sql/004_patient_accounts.sql。"
        return "Supabase 資料表缺少欄位（可能是舊版資料表）：請到 SQL Editor 執行 sql/002_add_sequential_ids_and_triage.sql 與 sql/003_atomic_slot_capacity.sql。"
    if code in ("42883", "PGRST202") or "book_appointment_slot" in text:
        return "Supabase 缺少掛號用的資料庫函式：請到 SQL Editor 執行 sql/003_atomic_slot_capacity.sql。"
    if code in ("401", "403") or "invalid api key" in text or "jwt" in text or "permission denied" in text:
        return "Supabase 金鑰不正確或權限不足：請確認 .env 的 SUPABASE_SERVICE_ROLE_KEY 是 service_role key（不是 anon key），修改後重新啟動後端。"
    if code in ("540", "503", "502", "504") or "paused" in text or "json could not be generated" in text:
        return "Supabase 專案目前無法使用（可能已被暫停或正在恢復中）：請登入 supabase.com 確認專案狀態，若顯示 paused 請按 Restore project，恢復後等 1～3 分鐘再試。"
    return f"Supabase 回傳錯誤（{code}）：{e.message or e.details or '未知錯誤'}"


def db_error_message(prefix: str, e: Exception) -> str:
    return explain_db_error(e) or f"{prefix}: {str(e)}"


# ===== Supabase（病人資料 + 掛號紀錄） =====
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")

supabase: Optional[Client] = None
if SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
    print("✅ 已載入 Supabase 連線設定（資料存取待驗證）")
else:
    print("⚠️ 尚未設定 SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY，請參考 .env.example 設定，掛號功能暫時無法使用。")

"""掛號相關 API 的請求資料格式。"""
import re
from typing import Any, Dict, Optional

from pydantic import BaseModel, field_validator

from clinic_config import ALLOWED_DEPARTMENTS

# ===== 資料模型定義 =====

class AnswerRequest(BaseModel):
    question: str
    top_k: Optional[int] = 3
    metadata: Optional[Dict[str, Any]] = None
    explain: Optional[bool] = True  # 是否加上 GPT 判斷（聊天助理自己會判斷，會關掉）

class BookingRequest(BaseModel):
    name: str
    id_number: str
    department: str
    doctor: str
    slot: str
    birth_date: Optional[str] = None
    phone: Optional[str] = None
    # 以下為 AI 問診紀錄，選填（略過問診直接掛號時不會有這些欄位）
    body_part: Optional[str] = None
    main_complaint: Optional[str] = None
    qa_answers: Optional[Dict[str, Any]] = None
    ai_suggestion: Optional[str] = None
    # 病患同意的「使用前說明」版本（consent.py 的 CONSENT_VERSION）；沒有就不能線上掛號
    consent_version: Optional[str] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("請填寫姓名")
        return v

    @field_validator("id_number")
    @classmethod
    def validate_id_number(cls, v):
        v = v.strip().upper()
        if not re.match(r"^[A-Z][12]\d{8}$", v):
            raise ValueError("身分證字號格式不正確，需為 1 個英文字母加 9 位數字（例如 A123456789）")
        return v

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v):
        if v and not re.match(r"^09\d{8}$", v):
            raise ValueError("手機格式不正確，需為 09 開頭的 10 位數字")
        return v

    @field_validator("department")
    @classmethod
    def validate_department(cls, v):
        if v not in ALLOWED_DEPARTMENTS:
            raise ValueError(f"科別不正確，需為以下其中一項：{'、'.join(ALLOWED_DEPARTMENTS)}")
        return v

# 查詢／取消／改期／修改資料都要「身分證字號＋生日」同時相符，
# 避免只知道別人的身分證字號就能看到或更動對方的掛號
class HistoryRequest(BaseModel):
    id_number: str
    birth_date: str

class CancelRequest(BaseModel):
    id_number: str
    birth_date: str
    appointment_no: int

class RescheduleRequest(BaseModel):
    id_number: str
    birth_date: str
    appointment_no: int
    new_slot: str
    # 選填：同一科別內改掛其他醫師（不給就維持原本的醫師）
    new_doctor: Optional[str] = None

class PatientUpdateRequest(BaseModel):
    id_number: str
    birth_date: str
    phone: str

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v):
        v = v.strip()
        if not re.match(r"^09\d{8}$", v):
            raise ValueError("手機格式不正確，需為 09 開頭的 10 位數字")
        return v

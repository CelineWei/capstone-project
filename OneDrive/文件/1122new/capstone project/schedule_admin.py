"""後台「醫師班表」API：調整每週固定班表、新增／刪除單日調整（請假、加開）。"""
from datetime import date as date_cls, datetime
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

import db
from auth import verify_admin
from db import db_error_message
from schedule import (
    DOCTORS, SESSION_BY_TIME_SLOT, SESSION_ORDER, SESSION_TIME_MAP, WEEKDAY_LABELS,
    clean_sessions, clear_schedule_cache, get_doctor_sessions, get_weekly_schedule, load_custom_schedule,
)

router = APIRouter()
NOT_READY = "Supabase 尚未設定，請聯絡系統管理員。"


class WeeklyRequest(BaseModel):
    weekly: Dict[str, List[str]]   # {"0": ["早上", "下午"], ...}，key 是星期幾（0=一 … 6=日）


class OverrideRequest(BaseModel):
    doctor: str
    date: str                      # YYYY-MM-DD
    sessions: List[str] = []       # 空的代表整天請假
    note: Optional[str] = ""


def _affected_message(doctor: str, only_date: Optional[str] = None) -> str:
    """班表改完後，找出已經掛號、但現在落在停診時段的掛號，提醒診所通知病人。"""
    q = (db.supabase.table("appointments").select("appointment_date, time_slot")
         .eq("doctor", doctor).eq("status", "confirmed"))
    q = q.eq("appointment_date", only_date) if only_date else q.gte("appointment_date", date_cls.today().isoformat())
    hit = []
    for row in q.execute().data or []:
        day = datetime.strptime(row["appointment_date"], "%Y-%m-%d").date()
        if SESSION_BY_TIME_SLOT.get(row["time_slot"]) not in get_doctor_sessions(doctor, day):
            hit.append(f"{row['appointment_date']} {row['time_slot'][:2]}")
    if not hit:
        return ""
    days = "、".join(sorted(set(hit))[:5]) + ("…" if len(set(hit)) > 5 else "")
    return f" ⚠️ 注意：有 {len(hit)} 筆已掛號落在停診時段（{days}），系統不會自動取消，請通知病人改期。"


@router.get("/api/admin/schedule/data")
def admin_schedule_data(admin_username: str = Depends(verify_admin)):
    clear_schedule_cache()
    custom = load_custom_schedule()
    today = date_cls.today().isoformat()
    return {
        "status": "success",
        "table_ready": custom["ready"],
        "sessions": [{"code": s, "label": SESSION_TIME_MAP[s]} for s in SESSION_ORDER],
        "weekdays": WEEKDAY_LABELS,
        "doctors": [
            {"name": name, "specialty": info.get("specialty", ""), "custom": name in custom["weekly"],
             "weekly": {str(d): s for d, s in get_weekly_schedule(name).items()},
             "default_weekly": {str(d): s for d, s in info["weekly"].items()}}
            for name, info in DOCTORS.items()
        ],
        "overrides": sorted(
            ({"doctor": doctor, "date": day, "sessions": o["sessions"], "note": o["note"]}
             for (doctor, day), o in custom["overrides"].items() if day >= today and doctor in DOCTORS),
            key=lambda o: (o["date"], o["doctor"])),
    }


@router.put("/api/admin/schedule/weekly/{doctor}")
def admin_save_weekly(doctor: str, req: WeeklyRequest, admin_username: str = Depends(verify_admin)):
    if db.supabase is None:
        return {"status": "error", "message": NOT_READY}
    if doctor not in DOCTORS:
        return {"status": "error", "message": f"找不到醫師：{doctor}"}
    weekly = {}
    for day, sessions in req.weekly.items():
        if day not in {"0", "1", "2", "3", "4", "5", "6"} or any(s not in SESSION_ORDER for s in sessions):
            return {"status": "error", "message": "班表格式不正確。"}
        if sessions:
            weekly[day] = clean_sessions(sessions)
    try:
        db.supabase.table("doctor_weekly_schedule").upsert(
            {"doctor": doctor, "weekly": weekly, "updated_at": datetime.utcnow().isoformat()}, on_conflict="doctor").execute()
        clear_schedule_cache()
        return {"status": "success", "message": f"已儲存 {doctor} 的每週班表，立即生效。" + _affected_message(doctor)}
    except Exception as e:
        return {"status": "error", "message": db_error_message("儲存失敗", e)}


@router.delete("/api/admin/schedule/weekly/{doctor}")
def admin_reset_weekly(doctor: str, admin_username: str = Depends(verify_admin)):
    if db.supabase is None:
        return {"status": "error", "message": NOT_READY}
    try:
        db.supabase.table("doctor_weekly_schedule").delete().eq("doctor", doctor).execute()
        clear_schedule_cache()
        return {"status": "success", "message": f"{doctor} 已恢復成系統預設班表。" + _affected_message(doctor)}
    except Exception as e:
        return {"status": "error", "message": db_error_message("恢復失敗", e)}


@router.post("/api/admin/schedule/override")
def admin_save_override(req: OverrideRequest, admin_username: str = Depends(verify_admin)):
    if db.supabase is None:
        return {"status": "error", "message": NOT_READY}
    if req.doctor not in DOCTORS:
        return {"status": "error", "message": f"找不到醫師：{req.doctor}"}
    try:
        day = datetime.strptime(req.date, "%Y-%m-%d").date()
    except ValueError:
        return {"status": "error", "message": "請選擇日期。"}
    if day < date_cls.today():
        return {"status": "error", "message": "不能調整已經過去的日期。"}
    if any(s not in SESSION_ORDER for s in req.sessions):
        return {"status": "error", "message": "時段不正確。"}
    sessions = clean_sessions(req.sessions)
    try:
        db.supabase.table("doctor_schedule_overrides").upsert(
            {"doctor": req.doctor, "date": day.isoformat(), "sessions": sessions, "note": (req.note or "").strip(),
             "updated_at": datetime.utcnow().isoformat()}, on_conflict="doctor,date").execute()
        clear_schedule_cache()
        what = "只看 " + "、".join(sessions) if sessions else "整天請假"
        return {"status": "success",
                "message": f"已設定 {req.doctor} {day.isoformat()} {what}。" + _affected_message(req.doctor, day.isoformat())}
    except Exception as e:
        return {"status": "error", "message": db_error_message("儲存失敗", e)}


@router.delete("/api/admin/schedule/override")
def admin_delete_override(doctor: str, date: str, admin_username: str = Depends(verify_admin)):
    if db.supabase is None:
        return {"status": "error", "message": NOT_READY}
    try:
        db.supabase.table("doctor_schedule_overrides").delete().eq("doctor", doctor).eq("date", date).execute()
        clear_schedule_cache()
        return {"status": "success", "message": f"已刪除 {doctor} {date} 的單日調整，恢復成每週固定班表。"}
    except Exception as e:
        return {"status": "error", "message": db_error_message("刪除失敗", e)}

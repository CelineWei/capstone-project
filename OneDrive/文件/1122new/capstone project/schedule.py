"""醫師名單、看診時段與班表查詢。"""
import time
from collections import defaultdict
from datetime import datetime
from typing import Optional

import db

# ===== 診所醫師（擅長的問題類型可複選 + 每週固定看診時段） =====
# weekly 的 key 是星期幾（0=一, 1=二, 2=三, 3=四, 4=五, 5=六, 6=日），
# value 是當天有看診的時段代碼列表，取值只能是 "早上"／"下午"／"晚上"。
# departments 是這位醫師負責的「內部問題類型」，AI 分流後依此推薦醫師；
# specialty 是顯示給病人看的擅長項目。每個問題類型至少要有一位醫師負責。
DOCTORS = {
    "高醫師": {
        "specialty": "脊椎、骨質疏鬆",
        "departments": ["脊椎外科", "骨質疏鬆症門診", "骨骼腫瘤科", "高壓氧治療中心"],
        "weekly": {0: ["早上", "下午"], 2: ["早上", "下午"], 4: ["早上", "下午"]},
    },
    "曾醫師": {
        "specialty": "運動傷害、膝肩關節、骨折外傷",
        "departments": ["運動醫學科", "關節重建科", "骨折創傷科"],
        "weekly": {1: ["下午", "晚上"], 3: ["下午", "晚上"], 5: ["早上"]},
    },
    "林醫師": {
        "specialty": "手足部、骨折外傷、兒童骨科",
        "departments": ["手外科", "足踝外科", "骨折創傷科", "兒童骨科"],
        "weekly": {0: ["晚上"], 1: ["早上"], 2: ["晚上"], 3: ["早上"], 4: ["晚上"], 5: ["早上"]},
    },
}

# 醫師班表「例外」調整（請假／代診／臨時加開）。
# key 是 (醫師姓名, "YYYY-MM-DD")，value 是當天實際有看診的時段列表，
# 會覆蓋掉 DOCTORS 裡該醫師原本每週固定的班表。value 給空list [] 代表當天請假、完全不看診。
# 範例：
#   ("高醫師", "2026-09-21"): [],                     # 高醫師當天請假
#   ("高醫師", "2026-09-21"): ["早上", "下午", "晚上"], # 當天加開晚診
DOCTOR_SCHEDULE_OVERRIDES = {}

# 時段代碼 <-> 完整時段字串的對照（跟前端 index.html 的 timeSlots 保持一致）
SESSION_TIME_MAP = {
    "早上": "早上 09:00 - 12:00",
    "下午": "下午 03:00 - 05:00",
    "晚上": "晚上 06:00 - 09:00",
}
SESSION_BY_TIME_SLOT = {v: k for k, v in SESSION_TIME_MAP.items()}
SESSION_ORDER = ["早上", "下午", "晚上"]
SESSION_START_HOUR = {"早上": 9, "下午": 15, "晚上": 18}  # 用來判斷「今天」這個時段是否已經開始，開始了就不再排進今天
WEEKDAY_LABELS = ["一", "二", "三", "四", "五", "六", "日"]

DEFAULT_SLOTS = list(SESSION_TIME_MAP.values())


# ===== 診所在後台「醫師班表」調整過的班表（存在 Supabase，見 sql/009_doctor_schedule.sql）=====
# 每週固定班表：doctor_weekly_schedule 表，有資料的醫師用資料庫的，沒有就用上面 DOCTORS 的預設。
# 單日調整（請假／加開）：doctor_schedule_overrides 表，優先於每週固定班表。
# 查班表的地方很多（排班表、掛號、改期），所以讀出來後快取一小段時間，後台存檔時會立刻清掉快取。
CUSTOM_CACHE_SECONDS = 30
_custom = {"at": None, "client": None, "weekly": {}, "overrides": {}, "ready": False}
_warned = False


def clear_schedule_cache():
    _custom["at"] = None


def clean_sessions(sessions) -> list:
    """只留下合法的時段代碼，並依早上→下午→晚上排序。"""
    return [s for s in SESSION_ORDER if s in (sessions or [])]


def load_custom_schedule() -> dict:
    """讀取後台調整過的班表；資料表還沒建立或連不到資料庫時回傳空的，系統照常用預設班表。"""
    global _warned
    now = time.monotonic()
    if _custom["at"] is not None and _custom["client"] is db.supabase and now - _custom["at"] < CUSTOM_CACHE_SECONDS:
        return _custom
    weekly, overrides, ready = {}, {}, False
    if db.supabase is not None:
        try:
            for row in db.supabase.table("doctor_weekly_schedule").select("doctor, weekly").execute().data or []:
                weekly[row["doctor"]] = {int(day): clean_sessions(sessions) for day, sessions in (row["weekly"] or {}).items()}
            for row in db.supabase.table("doctor_schedule_overrides").select("doctor, date, sessions, note").execute().data or []:
                overrides[(row["doctor"], row["date"])] = {"sessions": clean_sessions(row["sessions"]), "note": row.get("note") or ""}
            ready = True
        except Exception as e:
            weekly, overrides = {}, {}
            if not _warned:
                print(f"⚠️ 讀取後台班表失敗，改用預設班表（若尚未執行 sql/009_doctor_schedule.sql 可忽略）：{e}")
                _warned = True
    _custom.update(at=now, client=db.supabase, weekly=weekly, overrides=overrides, ready=ready)
    return _custom


def get_weekly_schedule(doctor: str) -> dict:
    """某醫師目前生效的每週固定班表 {星期幾(0=一): [時段代碼]}。"""
    custom = load_custom_schedule()["weekly"].get(doctor)
    if custom is not None:
        return custom
    return (DOCTORS.get(doctor) or {}).get("weekly", {})


def get_doctor_sessions(doctor: str, date_obj) -> list:
    """回傳某醫師在某一天實際有看診的時段代碼列表（優先看單日調整，沒有才用每週固定班表）。"""
    if doctor not in DOCTORS:
        return []
    override_key = (doctor, date_obj.isoformat())
    override = load_custom_schedule()["overrides"].get(override_key)
    if override is not None:
        return override["sessions"]
    if override_key in DOCTOR_SCHEDULE_OVERRIDES:
        return DOCTOR_SCHEDULE_OVERRIDES[override_key]
    return get_weekly_schedule(doctor).get(date_obj.weekday(), [])


def get_doctors_by_department(department: str) -> list:
    """回傳擅長科別包含該科的所有醫師（依 DOCTORS 定義順序）。"""
    return [name for name, info in DOCTORS.items() if department in info["departments"]]


def is_session_bookable_now(date_obj, session: str, now: datetime) -> bool:
    """今天以外的日期一律可掛；今天的時段如果已經開始看診，就不再提供掛號。"""
    if date_obj != now.date():
        return True
    start_hour = SESSION_START_HOUR.get(session, 0)
    return now.hour < start_hour


def slot_is_past(date_obj, session: str, now: Optional[datetime] = None) -> bool:
    """過去的日期、或今天已經開始看診的時段，後端一律不收（不能只靠前端不顯示）。"""
    now = now or datetime.now()
    return date_obj < now.date() or not is_session_bookable_now(date_obj, session, now)


def get_capacity_map(doctors: list, date_from, date_to) -> dict:
    """一次查詢範圍內所有醫師的已掛號數，回傳 {(doctor, date_str, time_slot): 已掛號人數}，避免逐格查詢資料庫。"""
    if db.supabase is None or not doctors:
        return {}
    res = (
        db.supabase.table("appointments")
        .select("doctor, appointment_date, time_slot")
        .in_("doctor", doctors)
        .gte("appointment_date", date_from.isoformat())
        .lte("appointment_date", date_to.isoformat())
        .eq("status", "confirmed")
        .execute()
    )
    counts = defaultdict(int)
    for row in (res.data or []):
        counts[(row["doctor"], row["appointment_date"], row["time_slot"])] += 1
    return counts

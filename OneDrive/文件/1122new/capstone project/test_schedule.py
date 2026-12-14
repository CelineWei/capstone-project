"""醫師班表（後台可調整）的測試：用假的資料庫，不會碰到真正的 Supabase。

用法：python test_schedule.py
"""
import sys
import types
from datetime import date, timedelta
from unittest.mock import patch

with patch("dotenv.load_dotenv", return_value=False):
    import app as app_module
import schedule
from auth import verify_admin
from fastapi.testclient import TestClient

results = []


def check(label, condition):
    ok = bool(condition)
    print(("✅ " if ok else "❌ ") + label)
    results.append(ok)


class FakeQuery:
    def __init__(self, db, name):
        self.db, self.name, self.filters, self.action, self.payload, self.keys = db, name, [], "select", None, []

    def select(self, *a, **k): return self
    def eq(self, col, val): self.filters.append(lambda r: r.get(col) == val); return self
    def gte(self, col, val): self.filters.append(lambda r: r.get(col) >= val); return self
    def upsert(self, payload, on_conflict=""): self.action, self.payload, self.keys = "upsert", payload, on_conflict.split(","); return self
    def delete(self): self.action = "delete"; return self

    def execute(self):
        if self.name in self.db.missing:
            raise RuntimeError(f"Could not find the table 'public.{self.name}'")
        rows = self.db.tables.setdefault(self.name, [])
        match = [r for r in rows if all(f(r) for f in self.filters)]
        if self.action == "upsert":
            rows[:] = [r for r in rows if any(r.get(k) != self.payload.get(k) for k in self.keys)] + [dict(self.payload)]
        elif self.action == "delete":
            rows[:] = [r for r in rows if r not in match]
        return types.SimpleNamespace(data=match)


class FakeDB:
    def __init__(self):
        self.tables, self.missing = {}, set()

    def table(self, name): return FakeQuery(self, name)


fake = FakeDB()
app_module.supabase = fake
app_module.app.dependency_overrides[verify_admin] = lambda: "tester"
client = TestClient(app_module.app)

# 找未來的某個星期一（高醫師預設週一看早上、下午）
monday = date.today() + timedelta(days=(7 - date.today().weekday()) % 7 or 7)
day = monday.isoformat()

# 1. 還沒建立資料表：照常用預設班表，後台存檔會得到看得懂的提示
fake.missing = {"doctor_weekly_schedule", "doctor_schedule_overrides"}
schedule.clear_schedule_cache()
check("沒建表時用預設班表", schedule.get_doctor_sessions("高醫師", monday) == ["早上", "下午"])
data = client.get("/api/admin/schedule/data").json()
check("沒建表時後台顯示尚未就緒", data["table_ready"] is False and len(data["doctors"]) == len(schedule.DOCTORS))
res = client.put("/api/admin/schedule/weekly/高醫師", json={"weekly": {"0": ["晚上"]}}).json()
check("沒建表時存檔會提示要執行 SQL", res["status"] == "error")

# 2. 建表後：調整每週固定班表
fake.missing = set()
schedule.clear_schedule_cache()
res = client.put("/api/admin/schedule/weekly/高醫師", json={"weekly": {"0": ["晚上", "早上"], "1": []}}).json()
check("儲存每週班表成功", res["status"] == "success")
check("新班表立即生效（並依早上→晚上排序）", schedule.get_doctor_sessions("高醫師", monday) == ["早上", "晚上"])
check("沒勾的星期不看診", schedule.get_doctor_sessions("高醫師", monday + timedelta(days=2)) == [])
check("其他醫師不受影響", schedule.get_doctor_sessions("林醫師", monday) == ["晚上"])
check("不合法的時段會被擋下", client.put("/api/admin/schedule/weekly/高醫師", json={"weekly": {"0": ["半夜"]}}).json()["status"] == "error")
check("不存在的醫師會被擋下", client.put("/api/admin/schedule/weekly/張醫師", json={"weekly": {}}).json()["status"] == "error")

# 3. 單日調整優先於每週班表；有已掛號的病人時會提醒
fake.tables["appointments"] = [{"doctor": "高醫師", "status": "confirmed", "appointment_date": day, "time_slot": "早上 09:00 - 12:00"}]
res = client.post("/api/admin/schedule/override", json={"doctor": "高醫師", "date": day, "sessions": [], "note": "開會"}).json()
check("設定整天請假成功", res["status"] == "success" and schedule.get_doctor_sessions("高醫師", monday) == [])
check("請假時提醒有已掛號的病人", "1 筆" in res["message"])
check("請假後那個時段不能掛號", client.post("/api/booking/confirm", json={
    "name": "測試", "id_number": "A199999999", "department": "脊椎外科", "doctor": "高醫師",
    "slot": f"{day} 早上 09:00 - 12:00", "birth_date": "1990/01/01"}).json()["status"] == "error")
data = client.get("/api/admin/schedule/data").json()
check("後台看得到單日調整", [o["date"] for o in data["overrides"]] == [day] and data["doctors"][0]["custom"] is True)
check("不能調整過去的日期", client.post("/api/admin/schedule/override", json={"doctor": "高醫師", "date": "2020-01-01", "sessions": []}).json()["status"] == "error")
res = client.request("DELETE", "/api/admin/schedule/override", params={"doctor": "高醫師", "date": day}).json()
check("刪除單日調整後恢復每週班表", res["status"] == "success" and schedule.get_doctor_sessions("高醫師", monday) == ["早上", "晚上"])

# 4. 恢復預設
res = client.delete("/api/admin/schedule/weekly/高醫師").json()
check("恢復系統預設班表", res["status"] == "success" and schedule.get_doctor_sessions("高醫師", monday) == ["早上", "下午"])

# 5. 沒登入不能用
app_module.app.dependency_overrides.clear()
check("班表管理 API 需要登入", client.get("/api/admin/schedule/data").status_code in (401, 503))

print("\n🎉 全部測試通過！" if all(results) else "\n⚠️ 有測試沒通過，請往上檢查紅色 ❌ 項目")
sys.exit(0 if all(results) else 1)

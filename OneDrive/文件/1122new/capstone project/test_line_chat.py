"""LINE 聊天（查詢／取消／改期）離線測試：假資料庫、假工具，不連 Supabase、不發 LINE 訊息。python test_line_chat.py"""
import json
from datetime import date, datetime, timedelta, timezone

import agent
import line_bot
from agent import AgentTools

TODAY = date.today()
D1 = (TODAY + timedelta(days=3)).isoformat()
D2 = (TODAY + timedelta(days=5)).isoformat()
CALLS = {"cancel": [], "reschedule": [], "book": []}
APPTS = [
    {"appointment_no": 11, "doctor": "高醫師", "appointment_date": D1, "time_slot": "早上 09:00 - 12:00", "department": "脊椎外科",
     "is_past": False, "status": "confirmed", "slot": D1 + " 早上 09:00 - 12:00"},
    {"appointment_no": 12, "doctor": "林醫師", "appointment_date": D2, "time_slot": "下午 14:00 - 17:00", "department": "手外科",
     "is_past": False, "status": "confirmed", "slot": D2 + " 下午 14:00 - 17:00"},
]
SEEN_PROFILES = []


def history(i, b):
    SEEN_PROFILES.append((i, b))
    return {"status": "success", "data": [dict(a) for a in APPTS], "last_visit": None}


def schedule(days):
    return {"status": "success", "days": [{"date": D2, "weekday": "x", "slots": [
        {"doctor": "高醫師", "session": "早上", "time_slot": "早上 09:00 - 12:00", "remaining": 3, "full": False}]}]}


TOOLS = AgentTools(
    questions=lambda p: [], next_available=lambda d, doc: {}, clinic_schedule=schedule,
    book=lambda p: CALLS["book"].append(p) or {"status": "success"},
    history=history,
    cancel=lambda i, b, n: CALLS["cancel"].append(n) or {"status": "success", "message": "已取消"},
    reschedule=lambda i, b, n, s, d: CALLS["reschedule"].append((n, s, d)) or {"status": "success", "message": "已改期"},
    rag=lambda q, m: {"answer": ""}, doctors={"高醫師": {"specialty": "脊椎", "departments": ["脊椎外科"]}, "林醫師": {"specialty": "手", "departments": ["手外科"]}},
    category_labels={}, referral_categories={})


class FakeTable:
    def __init__(self, db, name):
        self.db, self.name, self.filters, self.op, self.payload = db, name, {}, "select", None

    def select(self, *_): self.op = "select"; return self
    def eq(self, col, val): self.filters[col] = val; return self
    def delete(self): self.op = "delete"; return self
    def upsert(self, row, on_conflict=None): self.op, self.payload = "upsert", row; return self

    def execute(self):
        rows = self.db.tables.setdefault(self.name, [])
        match = lambda r: all(str(r.get(k)) == str(v) for k, v in self.filters.items())
        if self.op == "select":
            data = [dict(r) for r in rows if match(r)]
        elif self.op == "delete":
            rows[:] = [r for r in rows if not match(r)]; data = []
        else:
            key = self.payload.get("line_user_id")
            rows[:] = [r for r in rows if r.get("line_user_id") != key] + [json.loads(json.dumps(self.payload))]
            data = []
        return type("R", (), {"data": data})()


class FakeDB:
    def __init__(self):
        self.tables = {
            "line_links": [{"patient_id": "p1", "line_user_id": "U1", "enabled": True}],
            "patients": [{"id": "p1", "name": "王小明", "id_number": "A123456789", "birth_date": "1990-01-01", "phone": "0912345678"}],
        }

    def table(self, name): return FakeTable(self, name)


chat_agent_handler = lambda state, text, profile: agent.handle_turn(
    state, text, TOOLS, profile={"name": profile["name"], "id_number": profile["id_number"], "birth_date": profile["birth_date"], "phone": profile["phone"]})
line_bot.set_chat_handler(chat_agent_handler)
db = FakeDB()
fails = 0


def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


def say(uid, text, now=None):
    return line_bot.handle_chat(db, uid, text, now)


def quick_labels(m): return [i["action"]["label"] for i in m.get("quickReply", {}).get("items", [])]


m = say("U9", "我要查掛號")
check("沒綁定的人只會被引導去綁定", "綁定" in m["text"] and "quickReply" not in m and not SEEN_PROFILES)

m = say("U1", "你好")
check("問候回選單與快速回覆按鈕", "查詢掛號" in quick_labels(m) and "取消掛號" in quick_labels(m))
m = say("U1", "我膝蓋痛三天了")
check("說症狀不會進入問診，只回選單", "網頁" in m["text"] and "第 1" not in m["text"] and not db.tables.get("line_chat_state"))
m = say("U1", "我要掛林醫師")
check("要掛號不處理，請到網頁", "網頁" in m["text"] and not CALLS["book"])

m = say("U1", "查詢掛號")
check("查詢列出即將到來的掛號", "高醫師" in m["text"] and "林醫師" in m["text"])
check("查詢用的是已綁定病患的身分，沒向病患要身分證", SEEN_PROFILES and SEEN_PROFILES[-1] == ("A123456789", "1990-01-01") and "身分證" not in m["text"])

# 取消流程
m = say("U1", "取消")
check("取消：先問要取消哪一筆", "哪一筆" in m["text"] and "1" in quick_labels(m))
check("對話狀態有存起來", len(db.tables["line_chat_state"]) == 1)
saved = json.dumps(db.tables["line_chat_state"][0], ensure_ascii=False)
check("對話狀態不含身分證、生日、手機", "A123456789" not in saved and "1990" not in saved and "0912345678" not in saved)
m = say("U1", "2")
check("取消：選了第 2 筆會要求確認", "確定要取消" in m["text"] and "林醫師" in m["text"] and not CALLS["cancel"])
m = say("U1", "確定取消")
check("取消：確認後才真的取消（第 12 號）", CALLS["cancel"] == [12])
check("取消完成後狀態被清掉", not db.tables["line_chat_state"])

# 取消後說「不要」
say("U1", "取消掛號"); say("U1", "1"); m = say("U1", "不要取消")
check("取消：說不要就不取消", CALLS["cancel"] == [12] and "保留" in m["text"])

# 改期流程
say("U1", "改時間"); m = say("U1", "1")
check("改期：選了第 1 筆會問想改到什麼時候", "改到什麼時候" in m["text"])
m = say("U1", "最快的")
check("改期：提出新時段並要求確認", "確定要改" in m["text"] and not CALLS["reschedule"])
m = say("U1", "確定")
check("改期：確認後才真的改（第 11 號改到新時段）", CALLS["reschedule"] and CALLS["reschedule"][-1][0] == 11 and D2 in CALLS["reschedule"][-1][1])

# 流程中途說奇怪的話不會跑去問診
say("U1", "取消掛號"); m = say("U1", "我膝蓋痛")
check("流程中途說症狀，仍留在選第幾筆", "第幾筆" in m["text"])
m = say("U1", "重新開始")
check("說重新開始回選單並清掉狀態", "查詢掛號" in quick_labels(m) and not db.tables["line_chat_state"])

# 過期
say("U1", "取消掛號")
later = datetime.now(timezone.utc) + timedelta(minutes=line_bot.CHAT_TTL_MINUTES + 1)
m = say("U1", "1", later)
check("超過 30 分鐘沒動作，狀態過期，改回選單", "查詢掛號" in quick_labels(m))
check("快速回覆不超過 13 個、標籤不超過 20 字", all(len(l) <= 20 for l in quick_labels(m)) and len(quick_labels(m)) <= 13)

# 聊天助理出錯
line_bot.set_chat_handler(lambda s, t, p: 1 / 0)
try:
    r = line_bot.handle_chat(db, "U1", "查詢掛號")
    check("聊天助理出錯會往上丟（由 webhook 回「系統忙碌」）", False)
except ZeroDivisionError:
    check("聊天助理出錯會往上丟（由 webhook 回「系統忙碌」）", True)

# ===== 經過 webhook（簽章、replyToken、LINE 重送）=====
import base64, hashlib, hmac, os
os.environ["LINE_CHANNEL_SECRET"] = "test-secret"
from fastapi.testclient import TestClient
import app as app_module
app_module.supabase = db
line_bot.set_chat_handler(chat_agent_handler)
SENT = []
line_bot.line_request = lambda path, payload, retry_key=None: SENT.append((path, payload))
client = TestClient(app_module.app)


def post(events, secret="test-secret"):
    body = json.dumps({"events": events}).encode()
    sig = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return client.post("/api/line/webhook", content=body, headers={"x-line-signature": sig})


def event(text, token="t1", redelivery=False):
    return {"type": "message", "replyToken": token, "source": {"type": "user", "userId": "U1"}, "message": {"type": "text", "text": text},
            "deliveryContext": {"isRedelivery": redelivery}}


db.tables["line_chat_state"] = []
r = post([event("查詢掛號")])
check("webhook：簽章正確，回覆帶快速回覆按鈕", r.status_code == 200 and SENT and SENT[-1][0] == "reply" and "quickReply" in SENT[-1][1]["messages"][0])
check("webhook：用的是這次事件的 replyToken", SENT[-1][1]["replyToken"] == "t1")
n = len(SENT)
r = post([event("查詢掛號", "t2", redelivery=True)])
check("webhook：LINE 重送的事件不再處理", len(SENT) == n)
r = post([event("查詢掛號")], secret="wrong")
check("webhook：簽章錯誤回 401、不回覆", r.status_code == 401 and len(SENT) == n)
line_bot.set_chat_handler(lambda s, t, p: 1 / 0)
r = post([event("查詢掛號", "t3")])
check("webhook：聊天出錯時回「系統忙碌」，不是回 500", r.status_code == 200 and "暫時忙碌" in SENT[-1][1]["messages"][0]["text"])
print("全部通過" if not fails else f"{fails} 項失敗")
raise SystemExit(1 if fails else 0)

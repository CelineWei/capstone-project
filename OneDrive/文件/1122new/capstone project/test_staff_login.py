"""醫院方登入頁（/staff）離線測試：用假的 admin_users 表，不連 Supabase。python test_staff_login.py"""
import types

from fastapi.testclient import TestClient

import app as app_module
from set_admin_password import hash_password

USERS = {"dr": hash_password("good-password")}


class FakeTable:
    def __init__(self):
        self.user = None

    def select(self, *_):
        return self

    def eq(self, _col, value):
        self.user = value
        return self

    def execute(self):
        return types.SimpleNamespace(data=[{"password": USERS[self.user]}] if self.user in USERS else [])


app_module.supabase = types.SimpleNamespace(table=lambda name: FakeTable())
client = TestClient(app_module.app, follow_redirects=False)
fails = 0


def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


r = client.get("/staff")
check("/staff 登入頁不用登入就能開", r.status_code == 200 and "診所人員登入" in r.text)
check("沒登入 /api/staff/me 回 401", client.get("/api/staff/me").status_code == 401)
check("沒登入、API 呼叫（非瀏覽器）仍回 401", client.get("/api/admin/today").status_code == 401)
r = client.get("/api/admin/today", headers={"accept": "text/html"})
check("沒登入、瀏覽器開後台頁面會導到 /staff", r.status_code == 303 and r.headers["location"] == "/staff")

r = client.post("/api/staff/login", json={"username": "dr", "password": "wrong"})
check("密碼錯誤回 401", r.status_code == 401 and "staff_session" not in r.headers.get("set-cookie", ""))

r = client.post("/api/staff/login", json={"username": "dr", "password": "good-password"})
cookie = r.headers.get("set-cookie", "")
check("登入成功", r.status_code == 200 and r.json()["username"] == "dr")
check("cookie 是 HttpOnly 且 SameSite=strict", "HttpOnly" in cookie and "SameSite=strict" in cookie)
check("登入後 /api/staff/me 回帳號", client.get("/api/staff/me").json().get("username") == "dr")
check("登入後可開今日看診頁", client.get("/api/admin/today").status_code == 200)
check("登入後可開診所設定頁", client.get("/api/admin/clinic").status_code == 200)
check("登入後也可開 admin API", client.get("/api/admin/clinic/data").status_code in (200, 500, 503) and client.get("/api/admin/clinic/data").status_code != 401)

token = client.cookies.get("staff_session")
other = TestClient(app_module.app, follow_redirects=False)
other.cookies.set("staff_session", token[:-3] + "xyz")
check("簽章被竄改的 cookie 無效", other.get("/api/staff/me").status_code == 401)

old_hash = USERS["dr"]
USERS["dr"] = hash_password("new-password")
check("改密碼後舊 cookie 自動失效", client.get("/api/staff/me").status_code == 401)
USERS["dr"] = old_hash

import base64
creds = base64.b64encode(b"dr:good-password").decode()
check("原本的 Basic 帳密仍可用", TestClient(app_module.app).get("/api/admin/today", headers={"authorization": "Basic " + creds}).status_code == 200)

r = client.post("/api/staff/logout")
check("登出會清掉 cookie", r.status_code == 200 and "staff_session=" in r.headers.get("set-cookie", ""))
client.cookies.clear()
check("登出後 /api/staff/me 回 401", client.get("/api/staff/me").status_code == 401)

for _ in range(5):
    client.post("/api/staff/login", json={"username": "locked", "password": "x"})
r = client.post("/api/staff/login", json={"username": "locked", "password": "x"})
check("連續失敗會鎖定（429）", r.status_code == 429)
print("全部通過" if not fails else f"{fails} 項失敗")
raise SystemExit(1 if fails else 0)

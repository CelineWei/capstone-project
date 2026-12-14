"""離線測試（依醫師訪談修改的功能）：醫師修改／備註、個人背景、多部位、問題方向。
不呼叫真實 Supabase、LINE 或 OpenAI。執行：python -m unittest test_doctor_review -v"""
import copy
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.pop('SUPABASE_URL', None)
os.environ.pop('SUPABASE_SERVICE_ROLE_KEY', None)
os.environ.pop('OPENAI_API_KEY', None)
with patch("dotenv.load_dotenv", return_value=False):
    import app
from fastapi.testclient import TestClient


class Query:
    def __init__(self, db, name):
        self.db, self.name, self.filters, self.patch = db, name, [], None
    def select(self, *a, **k): return self
    def eq(self, k, v): self.filters.append(lambda r: r.get(k) == v); return self
    def in_(self, k, vs): self.filters.append(lambda r: r.get(k) in vs); return self
    def order(self, *a, **k): return self
    def update(self, data): self.patch = data; return self
    def _rows(self): return [r for r in self.db.rows.setdefault(self.name, []) if all(f(r) for f in self.filters)]
    def execute(self):
        rows = self._rows()
        if self.patch is not None:
            for r in rows: r.update(copy.deepcopy(self.patch))
        return SimpleNamespace(data=copy.deepcopy(rows), count=len(rows))


class Database:
    def __init__(self, rows): self.rows = rows
    def table(self, name): return Query(self, name)


RAW = {"emergency_screen": "以上都沒有", "urgent_screen": "以上都沒有", "injury": "沒有受傷",
       "pain": "右膝內側痛 5 分", "mainComplaint": "右膝蓋痛",
       "other_parts": "腰背、腳麻", "bg_occupation": "長時間站立或走動", "bg_exercise": "偶爾運動", "bg_history": "近一年跌倒過"}


def make_db():
    return Database({
        "appointments": [{"id": "A1", "appointment_no": 1, "patient_id": "P1", "department": "關節重建科", "doctor": "曾醫師",
                          "appointment_date": "2026-11-06", "time_slot": "下午 14:00-15:00", "status": "confirmed", "created_at": "2026-11-05T10:00:00"}],
        "patients": [{"id": "P1", "patient_no": "0001", "name": "王小明", "birth_date": "1960-01-01", "id_number": "A123456789"}],
        "triage_records": [{"appointment_id": "A1", "patient_id": "P1", "body_part": "膝關節", "main_complaint": "右膝蓋痛",
                            "qa_answers": copy.deepcopy(RAW), "ai_suggestion": "", "created_at": "2026-11-05T10:00:00"}],
        "clinic_questions": [], "clinic_knowledge": [],
    })


class DoctorReviewTests(unittest.TestCase):
    def setUp(self):
        self.db = make_db()
        self.p = patch.object(app, "supabase", self.db); self.p.start()
        app.app.dependency_overrides[app.verify_admin] = lambda: "admin"
        self.client = TestClient(app.app)
    def tearDown(self):
        self.p.stop(); app.app.dependency_overrides.clear()

    def today(self):
        r = self.client.get("/api/admin/today-data?date=2026-11-06")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["items"][0]

    def test_summary_has_direction_background_other_parts(self):
        it = self.today()
        self.assertEqual(it["direction"], "關節")
        self.assertEqual(it["gender"], "男")                 # 身分證第二碼 1
        self.assertNotIn("A123456789", str(it))              # 身分證字號不傳到畫面
        self.assertEqual(it["other_parts"], "腰背、腳麻")
        self.assertEqual({b["value"] for b in it["background"]}, {"長時間站立或走動", "偶爾運動", "近一年跌倒過"})
        keys = [q["key"] for q in it["qa"]]
        self.assertNotIn("bg_occupation", keys); self.assertNotIn("other_parts", keys)

    def test_doctor_edit_keeps_original_and_note(self):
        r = self.client.post("/api/admin/triage/A1/review", json={"edits": {"pain": "右膝外側痛 5 分"}, "note": "安排膝關節 X 光", "main_complaint": "右膝外側痛"})
        self.assertEqual(r.json()["status"], "success", r.text)
        stored = self.db.rows["triage_records"][0]["qa_answers"]
        self.assertEqual(stored["pain"], "右膝內側痛 5 分")            # 病患原話沒有被覆蓋
        self.assertEqual(stored["_doctor"]["edits"]["pain"], "右膝外側痛 5 分")
        it = self.today()
        pain = next(q for q in it["qa"] if q["key"] == "pain")
        self.assertEqual(pain["answer"], "右膝外側痛 5 分")
        self.assertEqual(pain["original"], "右膝內側痛 5 分")
        self.assertEqual(it["main_complaint"], "右膝外側痛")
        self.assertEqual(it["doctor_review"]["main_complaint_original"], "右膝蓋痛")
        self.assertEqual(it["doctor_review"]["note"], "安排膝關節 X 光")
        # 改回原樣＝取消修改
        self.client.post("/api/admin/triage/A1/review", json={"edits": {"pain": "右膝內側痛 5 分"}})
        self.assertNotIn("pain", self.db.rows["triage_records"][0]["qa_answers"]["_doctor"]["edits"])

    def test_cannot_edit_unknown_or_internal_keys(self):
        self.client.post("/api/admin/triage/A1/review", json={"edits": {"_doctor": "x", "not_a_key": "y"}})
        self.assertEqual(self.db.rows["triage_records"][0]["qa_answers"]["_doctor"]["edits"], {})

    def test_review_requires_login(self):
        app.app.dependency_overrides.clear()
        r = self.client.post("/api/admin/triage/A1/review", json={"note": "x"})
        self.assertIn(r.status_code, (401, 303))

    def test_patient_never_sees_doctor_note(self):
        self.client.post("/api/admin/triage/A1/review", json={"note": "病人不可看到"})
        hist = app.build_patient_history({"id": "P1", "name": "王小明"})
        self.assertNotIn("_doctor", hist["data"][0]["qa_answers"])
        self.assertNotIn("_doctor", hist["last_triage"]["qa_answers"])

    def test_patient_cannot_inject_internal_keys(self):
        self.assertEqual(app.patient_answers({"pain": "痛", "_doctor": {"note": "假的"}}), {"pain": "痛"})

    def test_ai_summary_rows_and_edit(self):
        rows = {r["key"]: r for r in self.today()["ai_summary"]}
        self.assertIn("右膝蓋痛", rows["chief"]["value"])
        self.assertIn("右膝內側痛 5 分", rows["pain"]["value"])
        self.assertEqual(rows["other"]["value"], "腰背、腳麻")
        self.assertIn("近一年跌倒過", rows["history"]["value"])
        self.assertIn("長時間站立或走動", rows["lifestyle"]["value"])
        self.client.post("/api/admin/triage/A1/review", json={"summary_edits": {"pain": "右膝內側痛，上下樓梯加劇", "bogus": "x"}})
        rows = {r["key"]: r for r in self.today()["ai_summary"]}
        self.assertEqual(rows["pain"]["value"], "右膝內側痛，上下樓梯加劇")
        self.assertEqual(rows["pain"]["original"], "右膝內側痛 5 分")
        self.assertNotIn("bogus", self.db.rows["triage_records"][0]["qa_answers"]["_doctor"]["summary_edits"])
        # 改回系統原本的內容＝取消修改
        self.client.post("/api/admin/triage/A1/review", json={"summary_edits": {"pain": "右膝內側痛 5 分"}})
        self.assertNotIn("pain", self.db.rows["triage_records"][0]["qa_answers"]["_doctor"]["summary_edits"])

    def test_summary_only_uses_patient_words(self):
        rows = app.build_ai_summary({"pain": "（略過）", "duration": "一週內", "onset": "跌倒或碰撞後", "onset__text": "上週在浴室滑倒"}, "腰痛", "腰椎")
        r = {x["key"]: x["value"] for x in rows}
        self.assertNotIn("pain", r)                       # 略過的題目不會出現
        self.assertEqual(r["onset"], "一週內；跌倒或碰撞後（原話：上週在浴室滑倒）")

    def test_doctor_followup_answers(self):
        it = self.today()
        miss = [q["key"] for q in it["missing_questions"]]
        self.assertIn("duration", miss)
        self.assertNotIn("pain", miss)                                   # 病患已回答的不列入
        dur = next(q for q in it["missing_questions"] if q["key"] == "duration")
        self.assertTrue(dur["options"])                                  # 有選項可以直接點
        self.client.post("/api/admin/triage/A1/review", json={"added": {"duration": "一週以上", "pain": "醫師不能覆蓋", "not_in_bank": "x"}})
        stored = self.db.rows["triage_records"][0]["qa_answers"]
        self.assertEqual(stored["_doctor"]["added"], {"duration": "一週以上"})
        self.assertNotIn("duration", stored)                             # 病患原始回答維持原樣
        it = self.today()
        row = next(q for q in it["qa"] if q["key"] == "duration")
        self.assertEqual((row["answer"], row["source"]), ("一週以上", "doctor"))
        self.assertNotIn("duration", [q["key"] for q in it["missing_questions"]])
        onset = next(r for r in it["ai_summary"] if r["key"] == "onset")
        self.assertIn("一週以上（醫師補問）", onset["value"])

    def test_followup_screen_rules(self):
        rec = self.db.rows["triage_records"][0]
        # 病患已明確回答「以上都沒有」的警訊題，補問不能覆蓋
        self.client.post("/api/admin/triage/A1/review", json={"added": {"urgent_screen": "有上述至少一項"}})
        self.assertNotIn("urgent_screen", rec["qa_answers"].get("_doctor", {}).get("added", {}))
        # 病患回答「不確定」的警訊題，醫師補問後警訊判斷跟著更新
        rec["qa_answers"]["urgent_screen"] = "不確定"
        self.assertIn("urgent_screen", [q["key"] for q in self.today()["missing_questions"]])
        self.client.post("/api/admin/triage/A1/review", json={"added": {"urgent_screen": "有上述至少一項"}})
        self.assertEqual(self.today()["clinical_summary"]["risk"]["level"], "urgent")

    def test_history_digest(self):
        # 上次同部位：疼痛 7 分、有醫師備註、提過骨質疏鬆
        self.db.rows["appointments"].append({"id": "A0", "appointment_no": 9, "patient_id": "P1", "department": "關節重建科", "doctor": "曾醫師",
            "appointment_date": "2026-10-20", "time_slot": "早上", "status": "confirmed", "created_at": "2026-10-19T10:00:00"})
        self.db.rows["triage_records"].append({"appointment_id": "A0", "patient_id": "P1", "body_part": "膝關節", "main_complaint": "膝蓋痛",
            "qa_answers": {"pain": "右膝痛 7 分", "risk_history": "骨質疏鬆", "_doctor": {"note": "安排膝關節 X 光", "by": "admin"}},
            "created_at": "2026-10-19T10:00:00"})
        d = self.today()["history_digest"]
        self.assertEqual(d["visit_count"], 1)
        self.assertEqual(d["repeats"][0], {"body_part": "膝關節", "times": 1, "same_as_now": True})
        pain = next(c for c in d["compare"] if c["label"] == "疼痛分數")
        self.assertEqual((pain["before"], pain["now"]), ("7分", "5分"))
        self.assertEqual(d["last_note"]["note"], "安排膝關節 X 光")
        self.assertIn("骨質疏鬆", d["history_flags"]); self.assertIn("近一年跌倒過", d["history_flags"])
        self.assertEqual(d["timeline"][0]["date"], "2026-10-20")

    def test_history_digest_first_visit(self):
        d = self.today()["history_digest"]
        self.assertEqual((d["visit_count"], d["compare"], d["last_note"]), (0, [], None))

    def test_rules_unaffected_by_new_fields(self):
        from clinical_demo import assess
        # 膝關節的病史題已移到注意事項：注意事項的「過去病史」有填（近一年跌倒過）→ 請醫師確認（review）
        self.assertEqual(assess(app.effective_answers(RAW), "膝關節")["level"], "review")
        self.assertEqual(assess({**app.effective_answers(RAW), "bg_history": "都沒有"}, "膝關節")["level"], "routine")
        self.assertEqual(assess({**app.effective_answers(RAW), "emergency_screen": "有上述至少一項"}, "膝關節")["level"], "emergency")


if __name__ == "__main__":
    unittest.main()

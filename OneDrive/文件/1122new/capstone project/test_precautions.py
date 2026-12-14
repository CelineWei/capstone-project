"""患者注意事項（過敏、慢性病、病史、治療史、家族史）"""
import unittest
from test_doctor_review import DoctorReviewTests, app


class PrecautionTests(DoctorReviewTests):
    def test_precautions_levels_and_past_fill(self):
        rec = self.db.rows["triage_records"][0]["qa_answers"]
        rec.update({"bg_allergy": "有：盤尼西林", "bg_chronic": "糖尿病", "bg_treatment": "還沒治療過"})
        self.db.rows["appointments"].append({"id": "A0", "appointment_no": 9, "patient_id": "P1", "department": "關節重建科", "doctor": "曾醫師",
            "appointment_date": "2026-10-01", "time_slot": "早上", "status": "confirmed", "created_at": "2026-09-30T10:00:00"})
        self.db.rows["triage_records"].append({"appointment_id": "A0", "patient_id": "P1", "body_part": "膝關節", "main_complaint": "膝痛",
            "qa_answers": {"bg_family": "骨質疏鬆、痛風"}, "created_at": "2026-09-30T10:00:00"})
        p = {x["key"]: x for x in self.today()["precautions"]["items"]}
        self.assertEqual(p["bg_allergy"]["level"], "red")
        self.assertEqual(p["bg_chronic"]["level"], "amber")
        self.assertEqual(p["bg_treatment"]["level"], "ok")
        self.assertEqual(p["bg_family"]["value"], "骨質疏鬆、痛風")
        self.assertEqual(p["bg_family"]["from_date"], "2026-09-30")
        self.assertEqual(p["bg_history"]["value"], "近一年跌倒過")

    def test_anticoagulant_is_red(self):
        self.db.rows["triage_records"][0]["qa_answers"]["bg_chronic"] = "高血壓、正在吃抗凝血劑（血液稀釋）"
        p = {x["key"]: x for x in self.today()["precautions"]["items"]}
        self.assertEqual(p["bg_chronic"]["level"], "red")

    def test_doctor_can_add_and_edit_precautions(self):
        r = self.client.post("/api/admin/triage/A1/review", json={"added": {"bg_allergy": "阿斯匹靈"}, "edits": {"bg_history": "曾經骨折"}})
        self.assertEqual(r.status_code, 200, r.text)
        p = {x["key"]: x for x in self.today()["precautions"]["items"]}
        self.assertEqual(p["bg_allergy"]["value"], "阿斯匹靈")
        self.assertEqual(p["bg_history"]["value"], "曾經骨折")
        raw = self.db.rows["triage_records"][0]["qa_answers"]
        self.assertEqual(raw["bg_history"], "近一年跌倒過")       # 原始回答保留
        # 病患已填的欄位不能用「補充」覆蓋
        self.client.post("/api/admin/triage/A1/review", json={"added": {"bg_history": "亂改"}})
        p = {x["key"]: x for x in self.today()["precautions"]["items"]}
        self.assertEqual(p["bg_history"]["value"], "曾經骨折")

    def test_summary_includes_new_fields(self):
        self.db.rows["triage_records"][0]["qa_answers"].update({"bg_allergy": "有：盤尼西林", "bg_treatment": "做過復健／物理治療"})
        it = self.today()
        text = " ".join(r["value"] for r in it["ai_summary"])
        self.assertIn("盤尼西林", text); self.assertIn("復健", text)


del DoctorReviewTests
if __name__ == "__main__":
    unittest.main()

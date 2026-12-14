"""語音辨識「從修正中學習」：抽規則、累計、要核准才生效、醫師修正也會學"""
import os, tempfile, unittest
from test_doctor_review import DoctorReviewTests, app
import asr_learning


class AsrLearningTests(DoctorReviewTests):
    def setUp(self):
        super().setUp()
        fd, self.path = tempfile.mkstemp(suffix=".json"); os.close(fd); os.remove(self.path)
        self.old = asr_learning.STORE_PATH; asr_learning.STORE_PATH = self.path
    def tearDown(self):
        asr_learning.STORE_PATH = self.old
        if os.path.exists(self.path): os.remove(self.path)
        super().tearDown()

    def test_extract(self):
        self.assertEqual(asr_learning.extract_pairs("我有通風", "我有痛風"), [{"from": "通風", "to": "痛風"}])
        self.assertEqual(asr_learning.extract_pairs("腳懷扭傷", "腳踝扭傷"), [{"from": "腳懷", "to": "腳踝"}])
        self.assertEqual(asr_learning.extract_pairs("疼痛7分", "疼痛5分"), [])            # 只改數字不學
        self.assertEqual(asr_learning.extract_pairs("膝蓋痛", "右邊肩膀很痛三天了"), [])    # 整句重寫不學

    def test_feedback_needs_approval(self):
        for _ in range(2):
            self.client.post("/api/asr/feedback", json={"heard": "我的半月版破了", "corrected": "我的半月板破了"})
        self.assertEqual(self.client.get("/api/asr/rules").json()["rules"], [])     # 還沒核准不生效
        data = self.client.get("/api/admin/asr/data").json()
        self.assertEqual(data["pending"][0]["count"], 2)
        key = data["pending"][0]["key"]
        r = self.client.post("/api/admin/asr/decide", json={"key": key, "action": "approve", "from_text": "半月版", "to_text": "半月板"}).json()
        self.assertEqual(r["status"], "success")
        self.assertEqual(self.client.get("/api/asr/rules").json()["rules"], [{"from": "半月版", "to": "半月板"}])
        self.assertIn("半月板", asr_learning.prompt_terms())
        self.client.post("/api/admin/asr/decide", json={"key": key, "action": "disable"})
        self.assertEqual(self.client.get("/api/asr/rules").json()["rules"], [])

    def test_reject_stops_counting_and_one_char_rule_refused(self):
        self.client.post("/api/asr/feedback", json={"heard": "我有通風", "corrected": "我有痛風"})
        key = self.client.get("/api/admin/asr/data").json()["pending"][0]["key"]
        bad = self.client.post("/api/admin/asr/decide", json={"key": key, "action": "approve", "from_text": "通", "to_text": "痛"}).json()
        self.assertEqual(bad["status"], "error")
        self.client.post("/api/admin/asr/decide", json={"key": key, "action": "reject"})
        self.client.post("/api/asr/feedback", json={"heard": "我有通風", "corrected": "我有痛風"})
        d = self.client.get("/api/admin/asr/data").json()
        self.assertEqual(d["pending"], []); self.assertEqual(d["rejected"][0]["count"], 1)

    def test_patient_cannot_claim_doctor_source(self):
        self.client.post("/api/asr/feedback", json={"heard": "腳懷扭傷", "corrected": "腳踝扭傷", "source": "doctor"})
        self.assertEqual(self.client.get("/api/admin/asr/data").json()["pending"][0]["sources"], {"patient": 1})

    def test_doctor_edit_is_learned(self):
        self.client.post("/api/admin/triage/A1/review", json={"edits": {"pain": "右膝內側痛 5 分，有痛風"}})
        self.db.rows["triage_records"][0]["qa_answers"]["pain"] = "右膝內側痛 5 分，有通風"
        self.client.post("/api/admin/triage/A1/review", json={"edits": {"pain": "右膝內側痛 5 分，有痛風。"}})
        pend = self.client.get("/api/admin/asr/data").json()["pending"]
        self.assertTrue(any(p["from"] == "通風" and p["sources"].get("doctor") for p in pend), pend)


del DoctorReviewTests
if __name__ == "__main__":
    unittest.main()

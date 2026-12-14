"""「不確定看哪科」AI 追問的離線測試（假 OpenAI，不需要金鑰、不連資料庫）：python test_ai_interview.py"""
import json
import types

import ai_interview as ai
from clinical_demo import assess, summarize

CALLS = []


def fake(choice):
    def create(**kw):
        CALLS.append(kw)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=json.dumps(choice, ensure_ascii=False)))])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


CH = [{"content": "部位：膝關節。症狀：上下樓梯疼痛。建議：減少爬樓梯。"}, {"content": "部位：膝關節。症狀：卡卡、軟腳。建議：由骨科醫師評估。"}]
SCREENS = {"emergency_screen": "以上都沒有", "urgent_screen": "以上都沒有"}
T1 = [{"q": "上下樓梯時會更痛嗎？", "a": "會"}]
T2 = T1 + [{"q": "膝蓋有沒有卡卡的感覺？", "a": "偶爾"}]
PERSONAL = {"上次問診日期": "2026-10-20", "上次部位": "膝關節", "上次主訴": "膝蓋痛", "上次回答": ["一週以上"]}
fails = 0


def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


def run(choice, turns=(), personal=None, chunks=CH):
    return ai.next_question("膝關節", "膝蓋痛", SCREENS, list(turns), chunks, personal, fake(choice))


ok = {"action": "ask", "question": "痛的時候是整天都痛，還是走路才痛？", "options": ["整天", "走路才痛"], "basis": "knowledge", "source": 1}
r = run(ok)
check("有依據的短問題被採用", r["action"] == "ask" and r["source"] == 1 and r["options"] == ["整天", "走路才痛"])
check("知識片段編號不存在 → fallback", run({**ok, "source": 9})["action"] == "fallback")
check("知識片段編號不是整數 → fallback", run({**ok, "source": "1"})["action"] == "fallback")
check("沒有上次紀錄卻說依據 history → fallback", run({**ok, "basis": "history", "source": None})["action"] == "fallback")
h = run({**ok, "basis": "history", "source": None, "question": "上次提到的膝蓋痛，現在有比較好嗎？"}, personal=PERSONAL)
check("有上次紀錄時，history 追問被採用", h["action"] == "ask" and h["basis"] == "history")
check("history 追問沒有點出「上次」→ fallback", run({**ok, "basis": "history", "source": None, "question": "這次的膝蓋痛持續多久了？"}, personal=PERSONAL)["action"] == "fallback")
check("沒有依據類型 → fallback", run({**ok, "basis": "猜的"})["action"] == "fallback")
check("一題問兩個問題 → fallback", run({**ok, "question": "哪一側痛？痛幾分？"})["action"] == "fallback")
check("問個資 → fallback", run({**ok, "question": "可以告訴我您的手機號碼嗎？"})["action"] == "fallback")
check("診斷或用藥建議 → fallback", run({**ok, "question": "您可能得了退化性關節炎嗎？"})["action"] == "fallback")
check("太長的問題 → fallback", run({**ok, "question": "請問" + "您的膝蓋疼痛" * 12 + "嗎？"})["action"] == "fallback")
check("重複問過的題目 → fallback", run({**ok, "question": "上下樓梯時會更痛嗎？"}, turns=T1)["action"] == "fallback")
check("問太少就 done → fallback", run({"action": "done"}, turns=T1)["action"] == "fallback")
check("問夠了可以 done", run({"action": "done"}, turns=T2)["action"] == "done")
n = len(CALLS)
check("達到題數上限就結束，不呼叫模型", run(ok, turns=T2 + T2)["action"] == "done" and len(CALLS) == n)
check("格式不對 → fallback", ai.next_question("膝關節", "膝蓋痛", SCREENS, [], CH, None, fake("不是物件"))["action"] == "fallback")
check("模型出錯 → fallback", ai.next_question("膝關節", "膝蓋痛", SCREENS, [], CH, None, types.SimpleNamespace(chat=None))["action"] == "fallback")
o = ai.validate({**ok, "options": ["只有一個"]}, [], 2, False)
check("選項少於 2 個就不給選項", o and o["options"] is None)

CALLS.clear()
ai.next_question("肩關節", "肩膀痛", SCREENS, [], CH, PERSONAL, fake(ok))
check("上次是別的部位就不帶入個人化紀錄", "上次問診紀錄\": null" in CALLS[0]["messages"][1]["content"])
ai.next_question("未明", "不太舒服", SCREENS, [], CH, PERSONAL, fake(ok))
check("部位未明時仍可帶入上次紀錄", "一週以上" in CALLS[1]["messages"][1]["content"])

# 呼叫模型時，上次紀錄不含個資、問題裡有知識片段
CALLS.clear()
p = ai.personal_context({"last_triage": {"body_part": "膝關節", "main_complaint": "膝蓋痛 手機0912345678 A123456789", "appointment_date": "2026-10-20",
                                        "qa_answers": {"mainComplaint": "x", "duration": "一週以上", "weight__text": "原話", "ai_1__q": "題目", "ai_1": "會痛"}, "doctor": "王醫師", "department": "x"}})
check("上次紀錄去掉電話與身分證格式", "0912" not in json.dumps(p, ensure_ascii=False) and "A123" not in json.dumps(p, ensure_ascii=False))
check("上次紀錄不含醫師、題目文字與原話欄位", "王醫師" not in json.dumps(p, ensure_ascii=False) and "題目" not in json.dumps(p, ensure_ascii=False) and "原話" not in json.dumps(p, ensure_ascii=False))
check("上次紀錄有日期、部位與回答", p["上次問診日期"] == "2026-10-20" and "一週以上" in p["上次回答"] and "會痛" in p["上次回答"])
check("沒有上次問診就回 None", ai.personal_context({"last_triage": None}) is None and ai.personal_context(None) is None)
ai.next_question("膝關節", "膝蓋痛", SCREENS, [], CH, p, fake(ok))
sent = CALLS[0]["messages"][1]["content"]
check("送出的資料包含知識片段與上次紀錄", "上下樓梯疼痛" in sent and "一週以上" in sent)

# 題目文字不能被當成病患的話掃描警訊；AI 追問的回答仍會掃描
a = {"emergency_screen": "以上都沒有", "urgent_screen": "以上都沒有", "ai_1": "會痛", "ai_1__q": "最近有發燒、快速惡化的情況嗎？"}
check("AI 題目文字（含發燒）不會誤觸警訊", assess(a, "膝關節")["level"] not in ("emergency", "urgent"))
a2 = {**a, "ai_1": "昨天開始發燒，快速惡化"}
check("AI 追問的回答有警訊仍會被抓到", assess(a2, "膝關節")["level"] in ("emergency", "urgent"))
s = summarize("膝關節", {"emergency_screen": "以上都沒有", "urgent_screen": "以上都沒有", "ai_1": "走路才痛", "ai_1__q": "痛的時候是整天都痛，還是走路才痛？"})
check("摘要顯示 AI 追問的題目與回答", any(x["label"].startswith("痛的時候") and x["value"] == "走路才痛" for x in s["patient_report"]))
print("全部通過" if not fails else f"{fails} 項失敗")
raise SystemExit(1 if fails else 0)

"""問診「一句話答多題」的離線測試（假 OpenAI，不需要金鑰、不連資料庫）：python test_answer_extractor.py"""
import json
import types

import answer_extractor as e
from clinical_demo import POLICIES, summarize

CALLS = []


def fake(answers):
    def create(**kw):
        CALLS.append(kw)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=json.dumps({"answers": answers})))])
    return types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))


QS = [{"key": q["key"], "question": q["question"], "options": q.get("options") or []} for q in POLICIES["膝關節"]["questions"]]
by = {q["key"]: q for q in QS}
opt_q = next(q for q in QS if q["key"] not in ("emergency_screen", "urgent_screen") and q["options"])
free_q = next((q for q in QS if not q["options"]), None)
neg_q = next((q for q in QS if any(o.startswith("沒有") for o in q["options"]) and q["key"] not in ("emergency_screen", "urgent_screen")), None)
TEXT = "左膝蓋走路會痛大概兩個禮拜了，前幾天跌倒之後比較明顯"
fails = 0


def check(name, cond):
    global fails
    print(("PASS " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


good = opt_q["options"][0]
r = e.extract_answers("膝關節", QS, [], TEXT, fake({opt_q["key"]: good}))
check("一句話可抽出對應題的答案", r == {opt_q["key"]: good})

r = e.extract_answers("膝關節", QS, [opt_q["key"]], TEXT, fake({opt_q["key"]: good}))
check("已經回答過的題目不會被再抽取", r == {})

r = e.extract_answers("膝關節", QS, [], TEXT, fake({"emergency_screen": "以上都沒有", "urgent_screen": "以上都沒有"}))
check("警訊篩檢題永遠不由 AI 代答", r == {})

if free_q:
    r = e.extract_answers("膝關節", QS, [], TEXT, fake({free_q["key"]: "右邊"}))
    check("沒有選項的題目不代答", r == {})

r = e.extract_answers("膝關節", QS, [], TEXT, fake({opt_q["key"]: "選項以外的文字"}))
check("模型回選項以外的文字會被拒絕", r == {})

r = e.extract_answers("膝關節", QS, [], TEXT, fake({"不存在的題目": good}))
check("模型回不存在的題目代碼會被忽略", r == {})

if neg_q:
    neg = next(o for o in neg_q["options"] if o.startswith("沒有"))
    r = e.extract_answers("膝關節", QS, [], TEXT, fake({neg_q["key"]: neg}))
    check("「沒有」類選項需要原話有否定字眼", r == {})
    r = e.extract_answers("膝關節", QS, [], "膝蓋痛兩週，沒有卡住也沒有腫起來，也不會軟腳", fake({neg_q["key"]: neg}))
    check("原話有否定字眼時可代答「沒有」類選項", r == {neg_q["key"]: neg})

n = len(CALLS)
r = e.extract_answers("膝關節", QS, [], "不能承重，腳發紫冰冷", fake({opt_q["key"]: good}))
check("原話已命中急症規則就不抽取", r == {} and len(CALLS) == n)
r = e.extract_answers("膝關節", QS, [], "痛", fake({opt_q["key"]: good}))
check("太短的話不呼叫模型", r == {} and len(CALLS) == n)
n = len(CALLS)
r = e.extract_answers("膝關節", [q for q in QS if q["key"] in ("emergency_screen", "urgent_screen")], [], TEXT, fake({"emergency_screen": "以上都沒有"}))
check("只剩警訊題時不呼叫模型", r == {} and len(CALLS) == n)
r = e.extract_answers("膝關節", QS, [], TEXT, types.SimpleNamespace(chat=None))
check("模型出錯就回空，照原本逐題問", r == {})
r = e.extract_answers("膝關節", QS, [], TEXT, fake("不是物件"))
check("格式不對就回空", r == {})

s = summarize("膝關節", {"emergency_screen": "以上都沒有", "extraNote": "最近有在吃抗凝血藥"})
check("摘要顯示病患補充", any(x["key"] == "extraNote" and "抗凝血藥" in x["value"] for x in s["patient_report"]))
s2 = summarize("膝關節", {"emergency_screen": "以上都沒有"})
check("沒有補充就不多出欄位", not any(x["key"] == "extraNote" for x in s2["patient_report"]))
print("全部通過" if not fails else f"{fails} 項失敗")
raise SystemExit(1 if fails else 0)

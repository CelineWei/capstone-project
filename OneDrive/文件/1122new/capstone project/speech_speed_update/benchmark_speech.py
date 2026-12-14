"""Compare identical recordings before/after updating a local backend."""
import argparse
import json
from pathlib import Path
import statistics
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def normalize(text):
    value=unicodedata.normalize("NFKC",text).lower()
    return "".join(c for i,c in enumerate(value) if not c.isspace() and
                   (not unicodedata.category(c).startswith("P") or
                    (c in ".:/-" and i>0 and i+1<len(value) and value[i-1].isdigit() and value[i+1].isdigit())))


def cer(reference, transcript):
    a,b=normalize(reference),normalize(transcript)
    if not a:return None
    row=list(range(len(b)+1))
    for i,c in enumerate(a):
        nextrow=[i+1]
        for j,d in enumerate(b):
            nextrow.append(min(nextrow[j]+1,row[j+1]+1,row[j]+(c!=d)))
        row=nextrow
    return round(row[-1]/len(a)*100,2)


def main():
    p=argparse.ArgumentParser(description="同一錄音的本機辨識速度／CER 比較；不儲存逐字稿。")
    p.add_argument("--audio",required=True)
    p.add_argument("--lang",choices=["zh","taigi"],default="taigi")
    p.add_argument("--reference",default="")
    p.add_argument("--runs",type=int,default=3)
    p.add_argument("--base",default="http://127.0.0.1:8000")
    p.add_argument("--output",default="")
    args=p.parse_args()
    if not 1<=args.runs<=10:p.error("runs must be 1..10")
    path=Path(args.audio);data=path.read_bytes()
    if len(data)>10*1024*1024:p.error("audio must be <=10 MB and <=45 seconds")
    mime={".wav":"audio/wav",".mp4":"audio/mp4",".m4a":"audio/mp4",".ogg":"audio/ogg",".webm":"audio/webm"}.get(path.suffix.lower(),"application/octet-stream")
    rows=[]
    for i in range(args.runs):
        request=Request(args.base.rstrip("/")+"/api/asr?lang="+args.lang,data=data,headers={"Content-Type":mime},method="POST")
        start=time.perf_counter()
        try:
            with urlopen(request,timeout=600) as response:result=json.load(response)
        except HTTPError as error:
            try:message=json.load(error).get("message",str(error))
            except Exception:message=str(error)
            raise SystemExit(message) from None
        except URLError:
            raise SystemExit("無法連線後端，請確認後端已啟動，並檢查 --base 網址。") from None
        elapsed=time.perf_counter()-start
        if result.get("status")!="success":raise SystemExit(result.get("message","辨識失敗"))
        row={"run":i+1,"wall_seconds":round(elapsed,4),"cer_percent":cer(args.reference,result.get("text","")) if args.reference else None,
             "audio_seconds":result.get("duration_seconds"),"device":result.get("device"),"beam_size":result.get("beam_size"),
             "quality_retry":result.get("quality_retry"),"timing":result.get("timing")}
        rows.append(row);print(json.dumps(row,ensure_ascii=False))
    report={"language":args.lang,"runs":rows,"first_seconds":rows[0]["wall_seconds"],
            "warm_median_seconds":statistics.median(r["wall_seconds"] for r in rows[1:]) if len(rows)>1 else None,
            "note":"首輪可能含下載／載入。CER 不是醫療語意正確率；需另檢查左右、否定與數字。"}
    if args.output:Path(args.output).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=="__main__":main()

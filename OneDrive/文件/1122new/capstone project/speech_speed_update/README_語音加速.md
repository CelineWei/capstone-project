# 國台語語音加速更新

以你提供的 **1114.zip** 為基準，保留目前的 **Breeze-ASR-26 INT8** 台語辨識與 **MMS-nan** 本機台語朗讀，不改掛號、問診分流、病患帳號、RAG 或 LINE。
本包只安裝 5 個語音相關檔案。**不替換 index.html、app.py、taigi_text.py、taigi_pronunciations.json 或 .env，也不覆蓋先前補過的讀音。**

## 安裝

1. 在原本後端視窗按 **Ctrl+C**。
2. 解壓縮，把整個 **speech_speed_update** 資料夾放進目前專案，與 app.py 同一層。
3. 點兩下子資料夾裡的 **install_speech_speed.bat**。
4. 安裝程式會先比對版本並備份到 **speech_speed_backup_日期時間**。如果你的語音程式比這次上傳的版本新，會停止，不會強行覆蓋。
5. 用原本方式啟動後端：

```bat
python -m uvicorn app:app --reload
```

6. 網頁按 **Ctrl+F5**。開啟 [語音檢查頁](http://127.0.0.1:8000/speech-check)，按「檢查引擎狀態」。

手動安裝的等效指令（在 app.py 所在資料夾執行）：

```bat
python speech_speed_update\apply_speech_speed.py --project .
```

**不需重新下載台語模型，也不需要重裝語音套件。**本包不自動安裝 CUDA、變更顯示卡驅動或修改原後端的依賴版本。

## 改善了什麼

| 部分 | 這次的變更 |
| --- | --- |
| 辨識運算 | 不再固定 CPU；自動偵測 CTranslate2 可用的 NVIDIA GPU。GPU 載入或運算失敗時，改回 CPU INT8 重做該次辨識，不拼接失敗的部分結果。 |
| 切換語言 | 可用 RAM 足夠時，CPU 同時保留國語、台語模型，減少重載。RAM 不明或不足時保留一個；GPU 保留一個，避免顯示記憶體壓力。 |
| 解碼搜尋 | 未自行設定 TAIGI_ASR_BEAM 時，預設從 5 改為 3；出現低分或重複訊號時重跑 5。這是速度與辨識品質的取捨，不保證文字完全相同。原本明確設定的 TAIGI_ASR_BEAM 仍會保留。 |
| 停頓等待 | 台語預設從 2.2 秒改為 1.8 秒，國語從 1.7 秒改為 1.3 秒。可在檢查頁調長，避免說話較慢的人被切斷。 |
| 朗讀等待 | 相同句子合成成功後，保留音檔於記憶體；再次播放不必重跑模型。快取最多 16 MB／48 段，關閉後端即消失，不寫音檔快取到磁碟。 |
| 讀音修正 | 讀音字典內容改變後，舊音訊不會被誤用。這次不更動既有讀音對照。 |
| 播放速度 | 預設 1.08 倍，台語音訊使用保留音高的播放設定；國語使用瀏覽器語速設定。可在檢查頁改回正常或較慢。 |
| 計時 | 辨識回應新增解碼、模型載入、推論與總耗時，推論計時包含真正迭代生成文字的時間。 |

「重播同一句」可用快取省去合成；**第一次遇到的新題目仍需合成**。模型首次載入／下載也仍需等待。
沒有把所有題目改成串流播放，也沒有為了有聲音就省略未收錄的字或改用國語代替台語。

## 你可以怎麼調

到 **/speech-check**：

- 「朗讀速度」：較慢 0.9、正常 1、稍快 1.08、快 1.2。
- 「台語說話停頓」：較短 1.4、一般 1.8、較長 2.2、慢慢說 2.8 秒。
- 「預先載入所選語言模型」：把模型先載進記憶體，再開始錄音。若尚未下載，第一次仍會下載。

語速和停頓保存在此瀏覽器。回病患端重新整理後生效；其他裝置需要各自設定。

如果辨識結果變差，可在原本 .env **增加／修改單行**恢復較大的搜尋範圍，不要覆蓋整個 .env：

```dotenv
TAIGI_ASR_BEAM=5
```

若想固定 CPU，或減少記憶體占用，可選用：

```dotenv
SPEECH_ASR_DEVICE=cpu
SPEECH_ASR_CACHE_MODELS=1
```

修改 .env 後重啟後端。未設定時採自動裝置、依可用 RAM 決定快取數量。

## 看懂 GPU 狀態

檢查頁的 `asr.runtime.loaded.taigi.device` 才是已載入台語模型實際使用的裝置：

- `cuda`：這個模型目前使用 GPU。
- `cpu`：使用 CPU。可能沒有支援的顯示卡、CUDA 函式庫未就緒，或 GPU 已發生錯誤並退回 CPU。
- 模型尚未載入時，`loaded` 可能為空；可先按預載按鈕。

`fallback_reason` 會顯示無法使用 GPU 的原因代碼，沒有把路徑、金鑰或病患文字放在狀態中。
**有 NVIDIA 顯示卡不代表 CUDA 函式庫一定齊全**。CPU 版 Torch 的安裝也不等於 CTranslate2 的 GPU 環境已完成。
本次有測試 GPU 失敗處理，但未在你的電腦或實體 NVIDIA GPU 上跑辨識，因此不能承諾一定會啟用 GPU或快幾倍。

## 用相同錄音比較

可在更新前後，分別用同一段音檔執行（後端需保持開啟）：

```bat
python speech_speed_update\benchmark_speech.py --audio test.wav --lang taigi --runs 3 --reference "我的右膝蓋痛三天，沒有跌倒，左腳不會麻。" --output after.json
```

更新前可把輸出改成 before.json。第一輪可能含下載／載入，要另外看第 2、3 輪的中位數。
報告只存時間、CER 與裝置資訊，不寫出辨識逐字稿。CER 不等於醫療語意正確率，仍要人工核對**左右、否定、天數、姓名與號碼**。
也可用 /speech-check 的錄音或上傳功能觀察新版回傳的 timing。

本包的程式測試涵蓋 GPU 載入／生成器錯誤回退、記憶體快取限制、解碼品質重試、實際 MMS 音訊快取、取消、語速與既有路由。
**你的麥克風、Windows／CUDA 環境、Breeze-ASR-26 的實際速度與準確度仍需要現場量測。**沒有宣稱在你的電腦已快幾倍，也沒有保證準確度完全不變。

## 還原

停止後端，把下方備份名稱改成實際名稱，再執行：

```bat
python speech_speed_update\apply_speech_speed.py --project . --restore speech_speed_backup_日期時間
```

重啟後端、重新整理網頁。還原後依舊版語速與停頓運作；新版瀏覽器偏好仍會保留，但舊版程式不讀取它。

## 技術來源

- [faster-whisper 官方：CPU／GPU、量化與生成器推論](https://github.com/SYSTRAN/faster-whisper)
- [CTranslate2 官方 API](https://opennmt.net/CTranslate2/python/ctranslate2.html)
- [沿用的 Breeze-ASR-26 INT8 轉換模型](https://huggingface.co/WizardForest/faster-whisper-Breeze-ASR-26-int8)

台語合成仍使用既有 MMS-nan，原有非商業用途授權與發音限制沒有改變。

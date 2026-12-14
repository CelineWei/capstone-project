# 本機免費台語朗讀更新

這是接在你已安裝的國台語語音更新後面的補充包。
**台語改為本機 MMS 模型；不用雅婷、不用 API 金鑰、不按次付費。**

程式與安裝套件需要儲存空間、電腦運算與電力；第一次需連網下載。
模型是閩南語模型，並非經台灣骨科資料訓練的專用模型。模型授權為 **CC-BY-NC-4.0，限非商業用途**，本包用於專題測試；不能直接當成商業診所的授權方案。

## 你現在要做的事

1. 在原本後端視窗按 **Ctrl+C** 停止後端。
2. 解壓縮本包，把整個 **local_taigi_update** 資料夾放進：
   `C:\Users\USER\Desktop\1108`。
3. 開啟該子資料夾，點兩下 **install_local_taigi.bat**。
   它會先備份七個語音相關檔，再建立專用環境、安裝 CPU 套件、下載模型並產生試聽檔。
4. 完成後，在原本命令提示字元執行：

```bat
cd /d C:\Users\USER\Desktop\1108
python -m uvicorn app:app --reload
```

5. 開啟 [語音檢查頁](http://127.0.0.1:8000/speech-check)，按「檢查引擎狀態」。
   `tts.provider` 應為 `local-mms`；`installed_not_verified` 表示已安裝、尚未合成，真正合成成功後會顯示 `ready`。
6. 選「台語」，填「你好，請問哪裡痛？」，按「依選定語言朗讀」。
   回病患端時按 **Ctrl+F5**，再測試台語問診提示。

如果安裝時顯示版本不同，會停止覆蓋；請提供目前的語音檔，不要硬蓋新版。
若雙擊批次檔沒有成功，也可以在 1108 目錄手動執行：

```bat
python local_taigi_update\apply_local_taigi.py --project .
python local_taigi_update\setup_local_tts.py --project .
```

安裝失敗可修正後重跑，不會安裝雅婷或變更任何付費設定。

## 不會修改的部分

- **index.html 不替換**，原本掛號、問診、帳號、RAG 與 LINE 流程不改。
- **app.py 與 .env 不改**，也不需要新增金鑰。原本有雅婷金鑰也不會呼叫它。
- 國語、台語的語音辨識程式保持原樣；這次只改台語合成與語音檢查頁。
- 原後端的 Python 套件不升級：Torch、Transformers、Taibun 裝在專案內的 **_speech_tts_env** 專用環境。
- 模型放在 **_speech_models\mms-tts-nan**。合成時會自動啟動一個本機子程序，無需多開伺服器或設定新埠口。
- 不修改 SQL、Supabase、知識庫、資料庫或 LINE 通知排程。

## 這個模型怎麼讀中文

MMS-nan 使用帶聲調的白話字（POJ）拼音，直接丟中文會略過中文字，不能那樣接。
本版先以本機 Taibun 字典轉換讀音，再套用少量骨科詞彙對照，送入模型合成。
轉換只用於發音，不會改掉畫面、病歷、問答或掛號資料。

這是**字典式轉讀音，不是完整國語轉台語翻譯**。多音字、語序、腔口和醫療專有名詞仍可能讀錯，不能保證所有任意中文都能自然朗讀。
例如「髖」目前沒有足夠可靠的對照，會顯示未收錄，保留文字，不會猜讀或悄悄略過。
含英文字母的證件號碼、LINE 等也不猜讀；個人資料以畫面核對為主。
阿拉伯數字以逐位方式讀出，不擅自推測年齡、日期或補齊號碼。

可先試聽包內 **local_taigi_demo.wav**、**orthopedic_test.wav**。
它們是用真正的本機模型產生，不是音效或模擬回應；但生成成功不代表已經通過台語發音驗收。

## 校對與檢查

先由熟悉台語的人聽「你好，請問哪裡痛？」以及「我的右膝蓋痛三天，沒有跌倒，左腳不會麻。」
重點是左右、否定、天數和部位，不要只看播放器有聲音。

若懂白話字，可在檢查頁的「台語輸入格式」改為 **白話字 POJ**，輸入已校對讀音直接測試，例如：

```text
Lí-hó, lí tó-ūi thiàn?
```

這裡使用模型支援的普通 `n` 表示鼻化，不是台羅數字調號模式。
常用對照放在 **taigi_pronunciations.json**；修改發音不影響原始資料，修改後重啟後端。其他字典讀音和示範對照不代表醫師或台語專家已核准。

安裝程式最後還會在專案目錄產生 **local_taigi_demo.wav**，可直接開啟確認你的電腦確實產生聲音。

## 驗證範圍與限制

開發環境已用實際模型完成離線 CPU 合成，並驗證從 FastAPI API 到常駐子程序的音訊回傳；沒有使用雅婷金鑰。
也測試本機未安裝、模型缺失、錯誤文字、取消播放、辨識流程保持原樣等情境。
**你的 Windows 電腦、麥克風和台語母語者的聽感驗收，仍需要在安裝後實測。**
首次載入會較慢；模型安裝後，合成使用 `local_files_only=True` 與離線模式，不會將文字送往模型網站。
語音辨識原本的首次模型下載機制保持不變。

## 還原本次改動

停止後端，將備份目錄改成安裝時顯示的名稱：

```bat
python local_taigi_update\apply_local_taigi.py --project . --restore local_taigi_backup_日期時間
```

這會恢復本次更新前的語音檔，不會變動原來其他模組。
專用環境和模型會保留，便於下次重新使用；不會自動刪除你的資料。

## 來源與授權

- **Meta MMS-nan**：[官方模型](https://huggingface.co/facebook/mms-tts-nan)，模型作者 Vineel Pratap 等人，模型授權 [CC-BY-NC-4.0](https://creativecommons.org/licenses/by-nc/4.0/)。本版固定 revision `f28526a6caaf9dc55e030da83008c933f6a1978b`。
- **Taibun**：[官方程式](https://github.com/andreihar/taibun)，程式 MIT，字典資料 CC-BY-SA-4.0。資料源含 Taiwanese-Chinese Online Dictionary、iTaigi，經 ChhoeTaigi。套件在安裝時下載，本包不重包其字典資料。
- **教育部臺灣台語常用詞辭典**：參考[跤頭趺](https://sutian.moe.edu.tw/zh-hant/su/10132/)、[疼](https://sutian.moe.edu.tw/zh-hant/su/6340/)等公開讀音事實。少量發音對照為本程式示範，未複製完整辭典或原版音檔。
- **PyTorch**：CPU 套件下載自[官方套件庫](https://download.pytorch.org/whl/cpu/torch/)，不需要顯示卡。

「免 API 費」不等於任意商業授權，也不代表已驗證醫療發音正確率。

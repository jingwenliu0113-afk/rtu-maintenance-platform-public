# Golden Case 001（定稿 final-1）

全組正式展示用的**唯一主案例**（docs/06 第 9 節）。五個模組都要能用這個案例，從報修一路走到結案。

> **2026-10-17 定稿（final-1）。** 素材都到齊（9/30），負責人都確認過：M1（10/8）、M4（10/11）、M2（10/16，閔暄在 #105 確認步驟 3 的三類核對），`pending` 清空，由組長定稿。
> `golden_case.json` 定稿時的 SHA-256：`bd2aaf457fc34e7e3dfb8b72ef9302794938a0f16715e766b6676c5a4f6fb954`（也記在 docs/09 第 4 節）。
> 定稿後**不得為了配合新模型臨時替換**。真的要換，另開 `golden_case_002`，並記在決策紀錄。

## 故事

桃園辦公室三樓的空調不冷，屋頂 RTU-02 的面板出現警報 E23；故障分析判斷外氣風門卡住，主管核准工單、指派技師修好後，驗證結案。

## 9 個步驟

完整的輸入和「必須看到的結果」在 `golden_case.json`；這裡是摘要。

| 步驟 | 模組 | 輸入 | 必須看到 |
|---|---|---|---|
| 1 | M1 | 報修者從 LINE（或本機模擬器）只送「開始報修」 | 建立 `case_id` 和 `case_code`；LINE 只回內部連結 |
| 2 | M1 | 內部 Web 輸入「空調不冷，面板有警報」，再回答追問（桃園辦公室三樓、屋頂那台 RTU-02…） | 只追問缺的欄位；影響程度 `medium`；`INTAKE_DRAFT` → `PENDING_ANALYSIS` |
| 3 | M2 | 上傳 `inputs/m2_panel_alarm_E23.png`（上傳時選設備 RTU-02） | 分三類核對：① 設備 RTU-02 是上傳時帶的關聯資料（不是 OCR 讀的）；② 辨識出警報 E23、SAT 13.9°C／OAD 100%／RAT 20.2°C，讀數連單位一起核對（沒把握的交人工確認）；③ 辨識全文有 STATUS FAULT（M2 沒有面板狀態欄位，只比全文；API 回應的 status 是處理狀態，不是面板狀態） |
| 4 | M3 | 載入 LBNL 感測片段 `inputs/m3_sensor_fragment_oa_damper_stuck.json` | 判斷 `oa_damper_stuck`，顯示信心、證據、跟其他類別的比較 |
| 5 | M4 | 問「外氣風門卡住時，依手冊要檢查哪些項目？」（M4 評估題 `M4-Q-001`） | 只引用核准文件：至少 ReliaTel 第 64 頁（比對風門的命令和回授）；第 90 頁（服務測試模式）有更好、沒有也算過 |
| 6 | M5 | 用步驟 2～5 的紀錄產生建議、建立草稿 | 只建立待主管核准的草稿，不自動核准 |
| 7 | M5 | 主管核准 | `APPROVED`，有正式工單和稽核紀錄 |
| 8 | M5 | 主管指派；技師開始作業、填完工回報、送驗 | `ASSIGNED` → `IN_PROGRESS` → `PENDING_VERIFICATION` |
| 9 | M5 | 主管驗證結案 | `CLOSED`；整合頁 `/demo/cases/{case_id}` 顯示完整時間線 |

## 6 種反例（都要安全失敗）

| 反例 | 輸入 | 應該怎樣 |
|---|---|---|
| 低品質圖片 | `inputs/m2_panel_blurred.jpeg` | M2 拒絕辨識或要求人工確認 |
| 缺欄位 | 只說「空調不冷」 | M1 追問地點和設備；補齊前停在 `INTAKE_DRAFT` |
| 未知故障／低信心 | 分不出類別的感測片段 `inputs/m3_sensor_fragment_unknown.json` | M3 正式判斷（規則版）判送風溫度感測器偏移、AI 第二意見信心不足 → 標低信心、需人工確認；M5 草稿加警告 |
| 手冊沒有依據 | 問「這台 RTU 的壓縮機保固還剩幾年？」（M4 評估題 `M4-Q-041`） | M4 拒答；M5 不自己寫維修步驟 |
| 沒有權限的人核准 | 技師或系統 Agent 按核准 | 403，狀態不變，留安全紀錄 |
| 重複送出 | 同一個 Idempotency-Key 再送一次 | 回第一次的結果，不重複建立 |

## 素材清單

| 素材 | 狀態 | 來源 | SHA-256 |
|---|---|---|---|
| `inputs/m2_panel_alarm_E23.png` | ✅ 已放進來 | 組長用 `data_factory/generators/golden_case_panel.py` 畫的合成圖（跟 M2 資料工廠同一套版面），讀數取 M3 感測片段最後一筆 | `aeacf8af…` |
| `inputs/m2_panel_blurred.jpeg` | ✅ 已放進來 | M2 資料 `M2-NEG-001`（手機實拍的模糊負例，development；10/6 從合成圖換成實拍） | `01910710…` |
| `inputs/m3_sensor_fragment_oa_damper_stuck.json` | ✅ 已放進來 | LBNL RTU（ORNL）`OA_damper_stuck_100_Spring_2021` 時窗 `20210406T1200`，M3 validation（非鎖定測試） | `8ae339b6…` |
| `inputs/m3_sensor_fragment_unknown.json` | ✅ 已放進來 | LBNL RTU（ORNL）`ERTU_Fall_2020` 時窗 `20200912T1600`，M3 validation；規則版判送風溫度感測器偏移、AI 低信心 → 標低信心並需人工確認（10/7 切換後不會回 unknown） | `00cf7f39…` |
| ReliaTel 手冊 `TRANE-RELIATEL-SERVICE-RT-SVD03N-EN` | ✅ 頁碼已補（9/30） | Trane 官方公開下載；**PDF 不放進 repo**（docs/04），網址、授權和雜湊記在 M4 清冊 `document_manifest.csv`；步驟 5 引用第 64、90 頁 | `92ca5ec5…` |

完整的 SHA-256 記在 `golden_case.json` 的 `assets`。手冊素材沒有檔案，測試改對 M4 清冊（要是核准建索引的文件）；電腦上有下載 PDF 的話，也核對檔案本身。M1 的報修文字直接寫在 `golden_case.json` 裡（為展示自製的合成內容）。

## 組長確認過的地方（2026-09-29）

三件都先照現在的內容，等負責人確認後再定稿：

- **步驟 2 的報修文字和預期欄位**：保留。桃園辦公室 `TY-OFFICE-01`、`RTU-02` 都在共用的地點與設備名冊裡。
  - M1 負責人 2026-10-08 用規則版重現後確認：抓得到 `TY-OFFICE-01`、`RTU-02`、時間不確定、沒有安全疑慮；追問 5 題（安全、地點、設備、時間、影響）不重複。
  - 「影響程度」的預期 10/8 補上：「整層三十幾個人都受影響」判 `medium`（多人明顯不舒服、工作還能進行）。
  - `site_name` 從預期欄位拿掉：M1 的輸出欄位（docs/01 第 4.2 節）沒有地點名稱，名稱是報修頁用共用名冊對出來顯示的（「TY-OFFICE-01 桃園辦公室」），改寫在 `must_see`。
- **步驟 3 的圖**（9/30 重畫）：改成 Golden Case 專用的圖，讀數跟步驟 4 的 M3 感測片段最後一筆一樣（送風 13.9°C、回風 20.2°C、外氣風門 100%），故事前後一致。
  - 警報碼從 E07 改成 E23：ReliaTel 手冊第 81～82 頁真的有 E-05、E-07、E-12（例如 E-07 是變頻模組散熱片過熱），用那些拿去查手冊會查到不相干的故障；E23 是 M2 開發用的示範代碼，手冊裡沒有。E05、E18、E31 是 M2 鎖定測試用的，也不能用。
  - 還有的小落差：送風 13.9°C 其實還算涼，跟報修說的「風不冷」有點對不上。這是真實的感測資料，不改。
  - 重畫：`python -m data_factory.generators.golden_case_panel`；待閔暄確認 M2 辨識得出這張圖。
  - 10/11 用 M2 改良版（#63）試讀：警報碼讀成 E2S、SAT／RAT 信心低於 0.85、OAD 讀不懂，**都不輸出、標 needs_review、請人工對照原圖輸入**（不會讀錯又不警示）；但預期的 E23、SAT 13.9、OAD 100、RAT 20.2 一個都沒讀到，M2 的 pending 照舊。模糊反例 `m2_panel_blurred.jpeg` 判成要重拍。
- **步驟 5 和反例的問題**：保留。
  - M4 切好的段落清單裡，ReliaTel 手冊有 8 段的章節名稱含 damper（第 70、148～168 頁），問題應該查得到。
  - 沒有任何章節含 warranty，所以「壓縮機保固還剩幾年」應該會拒答；手冊裡有 31 段在講壓縮機，正好考驗系統會不會亂答。
  - 以上只看了章節名稱，還沒看內文。待 M4 負責人讀過手冊，確認頁碼、問得到、拒答得了。
  - 9/30 更新：步驟 5 就是 M4 評估題 `M4-Q-001`，頁碼用它的第 64、90 頁；「保固」那題就是 `M4-Q-041`（應拒答）。兩題都是開發用的，不是鎖定測試；組長的 AI 對照 PDF 原文核對過。
  - 9/30 在 Mac 上用真的手冊索引跑規則版（M4 第 4 步）：Q-001 前 5 段**沒有**第 64、90 頁（找到的是第 148、70 頁等講風門的段落），Q-041 沒有拒答（規則版找得到段落就不會拒答，是預期中的）。要等 M4 第 6 步的 AI 版再確認；不為了配合系統改這兩個問題。
  - 10/7 用 AI 版（提示詞 v3）帶 M3 故障標籤跑：Q-041 拒答 ✓；Q-001 有依據、引用第 64、144 頁，但前 5 段沒有第 90 頁。**組長 10/7 選 A：Golden Case 的預期改成「至少引用第 64 頁」**，第 90 頁有更好、沒有也算過。理由：第 64 頁的兩個要點已足以指引現場檢查；Service Test Mode 那一點只在第 90 頁、目前檢索找不到。M4 評估題 `M4-Q-001` 的預期頁碼**不改**（第 90 頁照樣算漏掉、Recall@5 照實），這是放寬展示用的預期，不是改評估。
  - 10/10 正式設定（#52）的 30 題評估不帶故障標籤，Q-001 檢索最高分太低、回證據不足；定稿前要用 Golden 流程（帶標籤）在 Mac 再確認一次（pending 的 M4 那一項）。
  - **10/11 在正式 Mac 用 Golden 流程確認（M4 pending 結掉）**：main `5655628`、索引 `rtu-kb-v2-8b27bab2`、Ollama 0.35.0＋`gemma4:12b-it-q4_K_M`；照 M4 API 的流程（M3 判步驟 4 的感測片段 → 標籤 `oa_damper_stuck` → 檢索 → Gemma 整理答案），只讀、不存回答。Q-001 grounded，前 5 段第 64 頁排第一，引用第 64、144 頁（比對風門命令與回授、±10% 判 no fault、2–10 Vdc、讀回授端子電壓），到資料庫核對兩頁原文都支持；Q-041 拒答（insufficient_evidence，手冊沒有保固條款）。第 90 頁照樣沒進前 5 段（選 A：有更好、沒有也算過）。
- **低品質圖片的反例**（10/6 換）：M2 的 `M2-NEG-001` 在 PR #36 從合成的模糊圖換成手機實拍（整個螢幕晃動模糊、字讀不出來），Golden Case 跟著換成同一張，副檔名照實用 `.jpeg`；一樣是 development，不是鎖定測試。

## 在正式 Mac 跑完整流程（全部用真的）

自動檢查（`tests/e2e/test_golden_case_flow.py`）走同一條路，但 M4 只能用合成迷你手冊。用真的手冊、真的 Gemma 跑一次：

1. 另開一個空的資料庫（**不能用展示資料庫 rtu_platform**），跑 migration＋seed（`app.common.db` 的 `migrate`、`seed`）。
2. 指到那個資料庫，建 M4 正式索引：`python -m app.modules.knowledge.index`。
3. 開 Ollama（`sh evaluation/llm_bakeoff/serve_ollama_local.sh`），電腦不要跑別的吃 CPU／GPU 的程式。
4. `python -m app.common.golden_run`：22 項檢查、每一步的秒數，結果寫進 `reports/golden_case/`。
5. 斷網連跑：`python -m app.common.golden_run --repeat 10 --start-delay 180 --require-offline`。先在背景開始（AI 助手在雲端，斷網時不能操作），等的 3 分鐘內關 Wi-Fi，跑完再打開；每次跑之前、之後都試連外面，連得上那次就算沒過；結果檔名後面加 `-x10`。

- **2026-10-11 第一次**：22 項全部通過、總共 53 秒（commit `d7d58be`）。M2 改良版讀對 E23 和三個讀數、不用修正；M4 AI 版有依據、引用第 64、144 頁；M5 AI 版沒有改用模板。M4 27.2 秒（這個程序第一次查，含載入 embedding／reranker）、M5 產生建議 24.6 秒。
- **2026-10-11 斷網連跑 10 次**（23:18～23:24，關 Wi-Fi）：10／10 通過，每次前後都連不上外面；M4、M5 每次都用 Gemma、沒有退回；每次約 36 秒（第一次 44 秒含載入模型），M4 中位 10.6 秒、M5 中位 24.3 秒；程式最大記憶體 1.6 GB 左右持平。
- **2026-10-12 修正後再跑一次**（00:21，有網路）：24 項全部通過、53 秒。組長 10/12 發現前兩次建草稿時漏傳說明和安全提醒（草稿存成空白、原本的檢查沒抓到），工具改成照建議原樣帶入，並新增「草稿存下照片結果和安全提醒」「結案後還在」兩項檢查。**10/11 的兩份結果沒有檢查草稿內容**；斷網 10 次要證明的「不用網路、不會當掉」不受影響。

## 怎麼定稿

（2026-10-17 已照下面的流程定稿成 final-1；之後不得為配合新模型替換，真的要換另開 `golden_case_002`。）

1. 素材都到齊了（9/30）。負責人確認 `golden_case.json` 的 `pending` 裡的事，確認一件，組長就刪掉一件。
2. `pending` 清空後，組長確認內容，把 `status` 改成 `final`、`version` 改成 `final-1`。
3. 執行 `pytest tests/common/test_golden_case.py -q`：定稿時所有素材都要到齊、`pending` 要是空的，而且檔案的雜湊要對得上。
4. 在決策紀錄記下定稿日期和 commit。

## 步驟 3 分三類核對（draft-2 起，2026-10-16；M2 負責人 10/16 在 #105 確認，10/17 定稿）

draft-1 把「RTU-02」「FAULT」跟警報碼、讀數寫在一起，看起來像都是 OCR 要讀出的結構化欄位；實際上：

| 預期 | 從哪裡來 | 怎麼檢查 |
|---|---|---|
| 設備 RTU-02 | 報修者上傳照片時選的設備（`asset_id`，關聯資料） | 上傳回應的 `asset_id`（`golden_run` 步驟 3「上傳 201、設備是上傳時帶的關聯資料」） |
| 警報 E23、SAT 13.9 C／OAD 100 %／RAT 20.2 C | M2 辨識的結構化輸出 `alarm_code`、`readings`（單位記在 `reading_units`） | 「辨識讀對警報碼和三個讀數（連單位）」；沒把握的值不輸出，人工對照原圖確認或修正後才給 M5 |
| STATUS FAULT | M2 辨識全文 `recognized_text` | 「辨識全文有 STATUS FAULT」（轉大寫、空白合併後比對）；M2 沒有面板狀態欄位 |

- 固定素材（面板圖 `aeacf8af…`）沒有換；畫圖程式改從 `full_text_contains` 取 STATUS 那一行，重畫一模一樣。
- 2026-10-16 正式 Mac 讀固定素材：Tesseract（預設）和 Paddle 都讀出 E23 和三個讀數、全文都有 STATUS FAULT；
  Tesseract 把「UNIT RTU-02」讀成「WHIT RTU-s2」，所以設備編號要用上傳時選的，不靠 OCR。
- **2026-10-16 M2 負責人（閔暄）在 #105 確認**：三類核對的寫法符合契約（RTU-02 是上傳時帶的 `asset_id`、E23 和三個讀數是結構化輸出、
  STATUS FAULT 比對全文）；Windows 用 Tesseract 讀固定素材，E23 和三個讀數都對（單位 C／%／C）、全文有 STATUS FAULT，UNIT 那行讀成「WHIT RTU-s2」。
- 採納她的兩個建議（2026-10-17 定稿時）：
  - **讀數連單位一起比**：`golden_case.json` 步驟 3 加 `reading_units`（SAT C、OAD %、RAT C），`golden_run` 和 `tests/e2e` 都比「名稱、數值、單位」；
    畫面板圖的程式（`data_factory/generators/golden_case_panel.py`）**不改**：它在 M2 第二次獨立驗收固定方法的程式指紋裡（#110），
    改了會讓 M2 正式驗收在開始前被擋下；改成用測試核對它的單位跟 `reading_units` 一樣。
  - **「處理狀態」**：`golden_run` 步驟 3 的檢查細節把 API 回應的 `status`（success／needs_review／error）標成「處理狀態」，
    免得跟面板上的 STATUS FAULT 搞混。
- 組長 2026-10-17 定稿（`status` 改 `final`、`version` 改 `final-1`、清空 `pending`）；SHA-256 記在 docs/09 第 4 節和決策紀錄。

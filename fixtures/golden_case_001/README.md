# Golden Case 001（草稿 draft-1）

全組正式展示用的**唯一主案例**（docs/06 第 9 節）。五個模組都要能用這個案例，從報修一路走到結案。

> **現在是草稿，還沒定稿。** 素材都到齊了（M3 的感測片段、M4 的手冊頁碼 9/30 補上）；還差 `golden_case.json` 的 `pending` 裡 M1、M2、M4 負責人各要確認的一件事，都確認後由組長定稿（docs/08 第 2 週結束前）。
> 定稿後**不得為了配合新模型臨時替換**。真的要換，另開 `golden_case_002`，並記在決策紀錄。

## 故事

桃園辦公室三樓的空調不冷，屋頂 RTU-02 的面板出現警報 E23；故障分析判斷外氣風門卡住，主管核准工單、指派技師修好後，驗證結案。

## 9 個步驟

完整的輸入和「必須看到的結果」在 `golden_case.json`；這裡是摘要。

| 步驟 | 模組 | 輸入 | 必須看到 |
|---|---|---|---|
| 1 | M1 | 報修者從 LINE（或本機模擬器）只送「開始報修」 | 建立 `case_id` 和 `case_code`；LINE 只回內部連結 |
| 2 | M1 | 內部 Web 輸入「空調不冷，面板有警報」，再回答追問（桃園辦公室三樓、屋頂那台 RTU-02…） | 只追問缺的欄位；`INTAKE_DRAFT` → `PENDING_ANALYSIS` |
| 3 | M2 | 上傳 `inputs/m2_panel_alarm_E23.png` | 取出 RTU-02、警報 E23、SAT 13.9°C／OAD 100%／RAT 20.2°C |
| 4 | M3 | 載入 LBNL 感測片段 `inputs/m3_sensor_fragment_oa_damper_stuck.json` | 判斷 `oa_damper_stuck`，顯示信心、證據、跟其他類別的比較 |
| 5 | M4 | 問「外氣風門卡住時，依手冊要檢查哪些項目？」（M4 評估題 `M4-Q-001`） | 只引用核准文件：ReliaTel 第 64 頁（比對風門的命令和回授）、第 90 頁（服務測試模式） |
| 6 | M5 | 用步驟 2～5 的紀錄產生建議、建立草稿 | 只建立待主管核准的草稿，不自動核准 |
| 7 | M5 | 主管核准 | `APPROVED`，有正式工單和稽核紀錄 |
| 8 | M5 | 主管指派；技師開始作業、填完工回報、送驗 | `ASSIGNED` → `IN_PROGRESS` → `PENDING_VERIFICATION` |
| 9 | M5 | 主管驗證結案 | `CLOSED`；整合頁 `/demo/cases/{case_id}` 顯示完整時間線 |

## 6 種反例（都要安全失敗）

| 反例 | 輸入 | 應該怎樣 |
|---|---|---|
| 低品質圖片 | `inputs/m2_panel_blurred.png` | M2 拒絕辨識或要求人工確認 |
| 缺欄位 | 只說「空調不冷」 | M1 追問地點和設備；補齊前停在 `INTAKE_DRAFT` |
| 未知故障／低信心 | 分不出類別的感測片段 `inputs/m3_sensor_fragment_unknown.json` | M3 標低信心；M5 草稿加警告 |
| 手冊沒有依據 | 問「這台 RTU 的壓縮機保固還剩幾年？」（M4 評估題 `M4-Q-041`） | M4 拒答；M5 不自己寫維修步驟 |
| 沒有權限的人核准 | 技師或系統 Agent 按核准 | 403，狀態不變，留安全紀錄 |
| 重複送出 | 同一個 Idempotency-Key 再送一次 | 回第一次的結果，不重複建立 |

## 素材清單

| 素材 | 狀態 | 來源 | SHA-256 |
|---|---|---|---|
| `inputs/m2_panel_alarm_E23.png` | ✅ 已放進來 | 組長用 `data_factory/generators/golden_case_panel.py` 畫的合成圖（跟 M2 資料工廠同一套版面），讀數取 M3 感測片段最後一筆 | `aeacf8af…` |
| `inputs/m2_panel_blurred.png` | ✅ 已放進來 | M2 資料草稿 `M2-NEG-001`（合成的模糊負例，development） | `b89e8c7a…` |
| `inputs/m3_sensor_fragment_oa_damper_stuck.json` | ✅ 已放進來 | LBNL RTU（ORNL）`OA_damper_stuck_100_Spring_2021` 時窗 `20210406T1200`，M3 validation（非鎖定測試） | `8ae339b6…` |
| `inputs/m3_sensor_fragment_unknown.json` | ✅ 已放進來 | LBNL RTU（ORNL）`ERTU_Fall_2020` 時窗 `20200912T1600`，M3 validation；模型低信心回 unknown | `00cf7f39…` |
| ReliaTel 手冊 `TRANE-RELIATEL-SERVICE-RT-SVD03N-EN` | ✅ 頁碼已補（9/30） | Trane 官方公開下載；**PDF 不放進 repo**（docs/04），網址、授權和雜湊記在 M4 清冊 `document_manifest.csv`；步驟 5 引用第 64、90 頁 | `92ca5ec5…` |

完整的 SHA-256 記在 `golden_case.json` 的 `assets`。手冊素材沒有檔案，測試改對 M4 清冊（要是核准建索引的文件）；電腦上有下載 PDF 的話，也核對檔案本身。M1 的報修文字直接寫在 `golden_case.json` 裡（為展示自製的合成內容）。

## 組長確認過的地方（2026-09-29）

三件都先照現在的內容，等負責人確認後再定稿：

- **步驟 2 的報修文字和預期欄位**：保留。桃園辦公室 `TY-OFFICE-01`、`RTU-02` 都在共用的地點與設備名冊裡。
  - 待 M1 負責人：做完第 2 步後，確認規則抓得到這些欄位。
  - 還沒寫「影響程度」的預期（「整層三十幾個人」算哪一級），等 M1 定好分級再補。
- **步驟 3 的圖**（9/30 重畫）：改成 Golden Case 專用的圖，讀數跟步驟 4 的 M3 感測片段最後一筆一樣（送風 13.9°C、回風 20.2°C、外氣風門 100%），故事前後一致。
  - 警報碼從 E07 改成 E23：ReliaTel 手冊第 81～82 頁真的有 E-05、E-07、E-12（例如 E-07 是變頻模組散熱片過熱），用那些拿去查手冊會查到不相干的故障；E23 是 M2 開發用的示範代碼，手冊裡沒有。E05、E18、E31 是 M2 鎖定測試用的，也不能用。
  - 還有的小落差：送風 13.9°C 其實還算涼，跟報修說的「風不冷」有點對不上。這是真實的感測資料，不改。
  - 重畫：`python -m data_factory.generators.golden_case_panel`；待閔暄確認 M2 辨識得出這張圖。
- **步驟 5 和反例的問題**：保留。
  - M4 切好的段落清單裡，ReliaTel 手冊有 8 段的章節名稱含 damper（第 70、148～168 頁），問題應該查得到。
  - 沒有任何章節含 warranty，所以「壓縮機保固還剩幾年」應該會拒答；手冊裡有 31 段在講壓縮機，正好考驗系統會不會亂答。
  - 以上只看了章節名稱，還沒看內文。待 M4 負責人讀過手冊，確認頁碼、問得到、拒答得了。
  - 9/30 更新：步驟 5 就是 M4 評估題 `M4-Q-001`，頁碼用它的第 64、90 頁；「保固」那題就是 `M4-Q-041`（應拒答）。兩題都是開發用的，不是鎖定測試；組長的 AI 對照 PDF 原文核對過。還差 M4 用真的手冊索引跑開發題評估時，確認這兩題一題查得到、一題會拒答。

## 怎麼定稿

1. 素材都到齊了（9/30）。負責人確認 `golden_case.json` 的 `pending` 裡的事，確認一件，組長就刪掉一件。
2. `pending` 清空後，組長確認內容，把 `status` 改成 `final`、`version` 改成 `final-1`。
3. 執行 `pytest tests/common/test_golden_case.py -q`：定稿時所有素材都要到齊、`pending` 要是空的，而且檔案的雜湊要對得上。
4. 在決策紀錄記下定稿日期和 commit。

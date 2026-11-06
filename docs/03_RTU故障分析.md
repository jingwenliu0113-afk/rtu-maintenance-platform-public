# 03｜RTU 故障分析責任契約

> 專題：企業 AI 維運案件協作平台——以商用空調 RTU 異常處理為驗證場景  
> 契約屬性：個人小專題核心交付契約  
> 功能凍結日：2026-10-25  
> 正式發表日：2026-11-10

## 1. 契約原則

1. 本模組解決的是「從 RTU 感測時序資料辨識異常類型並提出可追溯證據」的業務問題，不以使用多少種 AI 技術作為成果。
2. 本案是以公開資料完成的**教學型概念驗證（PoC）**，所有準確率、延遲與效益只代表本專題測試條件，不得宣稱為實際場域、特定品牌設備或產業部署保證。
3. 下列核心範圍與必交物不得刪除。模型、特徵工程或套件可在不改變固定輸入輸出及驗收方式的前提下更換；更換須留下原因與比較結果。
4. Owner 對本模組負最終責任至 2026-11-10；不得因程式已合併或 10/25 功能凍結而把修錯、Mac 驗證、講稿或彩排責任轉給組長。

## 2. 業務問題與成功定義

維運主管收到案件後，只有原始警報、照片或一段 RTU 感測紀錄，人工判讀耗時且容易受經驗差異影響。本模組應：

- 將指定時窗的 RTU 資料判斷為四個已知狀態之一，或在證據不足時輸出 `unknown`。
- 顯示信心分數、資料品質與主要判斷依據，讓主管能複核，而不是只給一個黑箱標籤。
- 透過固定 API 把分析結果交給知識查證及工單模組。
- 允許人工覆核與更正，但不得覆寫原始模型輸出；更正須進稽核紀錄。

### 使用者故事

> 身為維運主管，我希望在案件頁看到 RTU 時序資料的異常分類、信心與主要證據，以便快速決定是否需要查證維修手冊或建立工單；當資料不足時，系統必須承認無法判定，而不是猜測。

## 3. 核心範圍

### 必做

- 使用 LBNL **實驗型 RTU 子資料集**建立可重現的資料處理流程。
- 建立非 AI／簡單規則 baseline 及至少一個監督式 ML 或 DL 分類模型。
- 比較 baseline 與 AI 方法，並提供四類別、逐類別及低信心機制的評估。
- 提供資料品質檢查、信心校準、低信心／未知輸出與可解釋證據。
- 實作固定 API、獨立操作頁、測試、README、失敗案例及 Mac M4 正式展示驗收。

### 標籤範圍

訓練及標準測試的 ground truth 僅包含：

| API 值 | 畫面名稱 |
|---|---|
| `normal` | 正常 |
| `oa_damper_stuck` | 外氣風門卡住 |
| `incorrect_economizer_setpoint` | Economizer／控制設定異常 |
| `supply_air_temperature_sensor_bias` | 送風溫度感測器偏移 |

`unknown` 是推論階段的**拒答／保留判斷結果**，用於低信心、欄位缺漏、資料品質不合格或分布外輸入；不得把沒有標註依據的資料任意標成第五個故障類別來訓練。

## 4. 固定輸入、輸出與 API 契約

### 4.1 共通規則

- `case_id` 為全平台共同 UUID，禁止自行建立另一套案件編號。
- 時間使用含時區的 ISO 8601；正式展示資料統一使用 `Asia/Taipei` 顯示。
- 百分比欄位以 `0–100` 表示；溫度統一攝氏。
- API 路徑固定使用 `/api/v1`；欄位若要增加只能以 optional 方式增加，不能自行改名或刪除。
- 專案版 OpenAPI 是唯一介面真相；本文件範例若與經組長核准的 OpenAPI 有格式差異，以 OpenAPI 為準，但不得刪除本契約的語意欄位或安全要求。
- 所有成功回應共用 envelope：`request_id`、`case_id`（只有非案件範圍端點可為 null）、`module`、`status`、`data`、`confidence`（可為 null）、`evidence`、`needs_human_review`、`warnings`、`model_version`、`processing_ms`、`created_at`。
- 錯誤回應共用 envelope：`request_id`、`case_id`（可為 null）、`module`、`status="error"`、`error.code`、`error.message`、`error.details`、`error.retryable`、`trace_id`、`created_at`。

### 4.2 建立分析

`POST /api/v1/cases/{case_id}/fault-analyses`

```json
{
  "telemetry_dataset_id": "lbnl-rtu-experimental-v1",
  "telemetry_window_id": "exp_case_001_window_01",
  "observations": [
    {
      "timestamp": "2026-09-21T09:00:00+08:00",
      "outdoor_air_temp_c": 30.2,
      "return_air_temp_c": 25.1,
      "mixed_air_temp_c": 27.4,
      "supply_air_temp_c": 15.8,
      "oa_damper_command_pct": 42.0,
      "fan_status": 1,
      "cooling_call": 1,
      "economizer_enabled": 1
    }
  ],
  "source_evidence_ids": ["uuid-of-module-02-evidence"]
}
```

規則：

- `telemetry_dataset_id`、`telemetry_window_id` 與 `observations` 至少要有可解析的資料來源；正式展示一律保留資料版本與時窗 ID。
- 上列 canonical 欄位是整合契約；原始 LBNL 欄位只能在 adapter 中映射，不能讓其他模組依賴原始欄名。
- 無法安全映射的欄位必須回報缺失，不得用常數或未揭露的估算冒充真實量測。

成功回應 `201 Created`：

```json
{
  "request_id": "uuid",
  "case_id": "uuid",
  "module": "rtu_fault_analysis",
  "status": "success",
  "confidence": 0.87,
  "data": {
    "fault_analysis_id": "uuid",
    "label": "oa_damper_stuck",
    "low_confidence": false,
    "data_quality": {
      "status": "pass",
      "missing_ratio": 0.01
    },
    "class_probabilities": {
      "normal": 0.04,
      "oa_damper_stuck": 0.87,
      "incorrect_economizer_setpoint": 0.06,
      "supply_air_temperature_sensor_bias": 0.03
    }
  },
  "evidence": [
    {
      "type": "model_feature",
      "id": "fault-analysis-uuid:oa_damper_command_pct",
      "feature": "oa_damper_command_pct",
      "direction": "supports",
      "importance": 0.31,
      "summary": "命令值變動但混合空氣溫度反應有限"
    }
  ],
  "needs_human_review": false,
  "warnings": [],
  "model_version": "rtu-fault-v1.0.0",
  "processing_ms": 184,
  "created_at": "2026-09-21T09:05:00+08:00"
}
```

若拒答，頂層 `status` 必須為 `needs_review`、`data.label` 必須為 `unknown`，且 `data.low_confidence` 與頂層 `needs_human_review` 必須為 `true`；並在頂層 `warnings` 或 `data.abstention_reason` 說明原因。信心閾值由 validation set 決定並寫入 model card，不得看過 test set 後調整。

### 4.3 查詢與人工覆核

- `GET /api/v1/cases/{case_id}/fault-analyses/latest`
- `GET /api/v1/fault-analyses/{fault_analysis_id}`
- `POST /api/v1/fault-analyses/{fault_analysis_id}/reviews`

人工覆核輸入固定含 `review_label`、`review_note`、`actor_id`；真正身分與 `supervisor` 權限只取自已驗證 session，body 的 `actor_id` 必須相符且不得作為授權依據。回應須同時保留 `model_label` 與 `review_label`。人工覆核不回灌正式模型，除非另有版本化訓練流程。

## 5. 資料、切分與標註契約

### 唯一核心資料範圍

- 來源：LBNL 公開的 Experimental LBNL FDD Data Sets for RTU。
- 官方資料頁：<https://faultdetection.lbl.gov/dataset/rtu/>。
- 官方資料說明：<https://fdddata.lbl.gov/data/Simulated_LBNL_FDD_Data_Sets_RTU/LBNL_FDD_Data_Sets_RTU.pdf>。
- 只選用可對應 `normal` 與上述三種故障的實驗案例。
- 建立 `data_manifest.csv`：至少記錄來源檔、下載日期、檔案 hash、原始標籤、實驗案例／run ID、操作條件、故障強度、切分及授權／引用資訊。
- 建立 `column_mapping.yaml`：記錄原始欄名、單位、canonical 欄位、轉換規則與缺失處理。

### 禁止資料洩漏的切分

1. 以完整實驗案例／run／工況群組做 group split；同一實驗案例產生的所有時間列與滑動視窗只能存在於 train、validation、test 其中一組。
2. **禁止把時間列或重疊視窗隨機切分。**
3. 先鎖定 test manifest，再進行特徵工程與模型選擇；標準化、補值、特徵選擇及校準只能在 train／validation 擬合。
4. 建議比例為群組化 60%／20%／20%；若案例數無法精確分配，優先保證四類在 test 皆有代表案例，並在 README 說明實際群組數。
5. 所有結果需固定 random seed；提供可一鍵重建的 preprocessing 與 evaluation 指令。

### 額外拒答測試

以 test 的複本產生至少 12 個**只用於安全性／資料品質驗證**的案例，涵蓋缺欄、單位錯誤、時間戳倒序、極端離群、過短時窗與全常數訊號。它們不得被宣稱為真實未知故障標註。

## 6. Baseline 與 AI 方法

### 非 AI baseline（必做）

- 依物理直覺及公開文件建立可讀的 threshold／rule-based 判定；或使用不做自動特徵學習的簡單統計規則。
- 規則與閾值必須版本化，且只能使用 train／validation 決定。
- 與 AI 方法使用完全相同的 locked test manifest。

### AI 方法（必做）

- 優先採可在正式展示 Mac 穩定執行的表格／時序方法，例如 LightGBM、XGBoost、Random Forest 或小型 1D 模型；方法由 Owner 依 validation 結果決定。
- 必須有類別不平衡處理、機率輸出與 validation-based calibration／abstention threshold。
- 表格模型以 SHAP 或等價局部特徵貢獻產生回應中的 `evidence`（`type=model_feature`）；若使用不相容模型，須提供等價且可驗證的局部解釋。
- 解釋只能稱為「模型判斷依據」，不得稱為設備故障的因果證明。

## 7. 獨立頁面

路徑：`/demo/fault-analysis`

頁面至少包含：

- 選擇既有案件或載入 Golden Case。
- 顯示輸入資料版本、時窗、缺失與品質警告。
- 感測時序圖，至少能對照供風／回風／外氣溫度及風門命令。
- 四類機率、最終標籤、信心、低信心／未知醒目提示。
- 三項以上主要證據及「非因果診斷」提示。
- 主管人工覆核／更正欄位與稽核紀錄。
- 一鍵把 `fault_analysis_id` 交給模組 04／05，不得用複製貼上模擬整合。

## 8. 量化指標與最低驗收門檻

以下均使用鎖定且無洩漏的 test manifest；小數以未四捨五入數值判定：

| 指標 | 最低門檻 |
|---|---:|
| 四類 macro-F1 | ≥ 0.70 |
| 四類 macro PR-AUC（one-vs-rest） | ≥ 0.75 |
| 三個故障類別各自 recall | 每類 ≥ 0.60 |
| 校準後 Expected Calibration Error | ≤ 0.20 |
| 12 個資料品質／拒答案例正確阻擋率 | ≥ 80% |
| 固定 API schema 契約測試 | 100% 通過 |
| 正式 Mac Golden Case 單次熱啟動推論（不含頁面載入） | p95 ≤ 5 秒 |

另須報告 accuracy、每類 precision／recall／F1、confusion matrix、coverage 與 selective accuracy，以及相對 baseline 的差異。不得只報最好看的一項數字。

若 AI 未勝過 baseline，核心工作仍不得刪除：展示應使用經 test 驗證較穩定的方法作為正式判斷，同時如實呈現 AI 比較與失敗分析；不得改 test、隱藏 baseline 或捏造提升。

## 9. 失敗處理與人工降級

至少實作並示範下列三類失敗：

1. **缺欄／品質不良**：輸出 `unknown`、顯示缺失原因，允許主管補資料或人工判斷。
   - 例外（組長 2026-11-06 核准，看過 locked test 之後才加，沒有經過正式測試）：**整段沒有 `cooling_call`、其餘品質都合格**時，改用降級判斷 `method=rule_based_degraded`：只判 R1、R3，R2 標未檢查，不跑 AI 模型、不用常數補值；都沒中仍回 `unknown`（不判正常），有結果也一律 `low_confidence`、`needs_human_review`。只缺一部分 `cooling_call` 照原規則處理。有冷卻資料時流程不變，locked test 成績只代表有冷卻資料的情況（模組 REPORT 第 8 節）。
2. **低信心／類別接近**：不得硬選故障；顯示機率與「需人工複核」，工單模組不得把它當確診。
3. **模型或服務不可用**：回退至版本化 baseline，畫面清楚標示 `fallback_rule_based`；若 baseline 也無法處理則停止自動判斷。

另須處理欄位 schema 錯誤、模型版本遺失及人工覆核衝突。任何 fallback 都必須進 audit log，不得靜默切換。

## 10. 必交物

- 資料下載／匯入說明、`data_manifest.csv`、`column_mapping.yaml` 與來源引用。
- group split manifests（train／validation／test）及洩漏檢查測試。
- 非 AI baseline、AI 訓練、校準、推論與完整 evaluation 程式。
- 版本化模型、model card、環境／套件 lockfile、模型 hash。
- 固定 API、OpenAPI schema、unit／contract／integration tests。
- `/demo/fault-analysis` 獨立頁與共用案件頁整合。
- 至少三個失敗案例及一個 Golden Case；每個案例含預期結果。
- 指標表、confusion matrix、PR 曲線、校準圖與失敗分析。
- README：安裝、重建資料、訓練、測試、啟動、限制與 PoC 聲明。
- 3–4 分鐘個人展示講稿及備援截圖／預錄片段。

## 11. MacBook Pro M4 驗收

正式展示版本只依賴 Mac M4 Pro 48GB；5070 Ti／5080 不得成為現場必要條件。

- 使用 ARM64 相容套件；CPU／Metal 可執行，不含僅 CUDA 可載入的序列化物件。
- 由乾淨 clone、正式 artifact manifest 與 seed／migration 啟動成功。
- 斷開 5070、5080 及外部網路後，Golden Case 的資料處理、推論、頁面與 API 仍可完成。
- 連續跑 10 次不 crash、不殘留錯誤狀態，輸出 schema 一致。
- 以 Mac 實測並記錄啟動時間、模型載入時間、p50／p95 推論延遲及記憶體峰值。
- Owner 必須親自在 Mac 上完成一次獨立頁與一次全流程驗收，並由組長確認。

## 12. 每週 Gate

| 日期 | 不可延期的 Gate | 通過證據 |
|---|---|---|
| 分工後 3 天內 | 固定 API mock（回傳假資料）通過自動檢查 | OpenAPI／mock、自動檢查綠燈 |
| 分工後第 1 週 | 先完成資料清冊、欄位映射、四類標籤與 12 個拒答案例設計，並**鎖定 group split／test manifest**（之後不得更動）；再完成可重現的 baseline，AI v0 能完成 train→evaluate→API；獨立頁可顯示 mock／真實結果 | manifest、mapping、split 檔、資料洩漏測試、baseline 指標、模型 v0、API contract test、頁面錄影或截圖 |
| 分工後第 2 週 | 鎖定特徵與候選模型；完成校準、低信心機制、SHAP／等價解釋；接入共用 `case_id` | validation 比較表、model card draft、整合測試、首次 Mac 輕量驗證 |
| 分工後第 3 週 | 模型、閾值與校準凍結（test manifest 已於第 1 週鎖定），完成正式評分；完整指標、三個失敗案例、模組 04／05 串接及正式 Mac Golden Case 通過 | test 報告、failure report、E2E log、Mac 資源／延遲紀錄 |
| 10/25 | 核心功能凍結；全部必交物、測試、README、備援與個人講稿完成並合併 `main` | release tag、CI／本機測試報告、artifact hashes、Owner 自驗與組長確認 |

10/26–11/8 只允許修錯、效能／安全／穩定性／重現性改善、fallback、文件、簡報及彩排；不得新增功能、改資料切分、主要模型或 API schema。11/8 建立 `v1.0-demo` 後僅 P0 可修，且須建立新的 patch tag、重跑全部受影響測試與完整 Golden Case；既有 tag 不得移動。

## 13. 明確不做

- 不增加其他 RTU 故障類別，不混入 LBNL 其他模擬或實測子集作為核心成績。
- 不把同一實驗案例的時間列／重疊視窗拆到不同資料集。
- 不宣稱已完成真實空調現場驗證、預測性維護認證、根因證明或安全控制認證。
- 不讓模型自動停機、改設備參數、派工或略過主管核准。
- 不為追求分數手動挑選有利 test、刪除錯誤案例或用 test 調參。
- 不依賴遠端 GPU、雲端模型或現場網路完成正式推論。
- 不額外發展數位分身、即時 IoT 串流、跨品牌泛化或自動再訓練。

## 14. 分工與生效

本模組 owner 由組長指派，並以組長在 repo 公布的分工為準；公布即生效，不另簽名。題目選定後不得更換；核心範圍不得縮減；技術方法可經組長核准後調整，但固定 API、驗收方式與責任期限不變。

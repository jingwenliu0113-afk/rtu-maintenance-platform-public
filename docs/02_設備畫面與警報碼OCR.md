# 個人責任契約 02｜設備畫面與警報碼 OCR

> 專題：**企業 AI 維運案件協作平台——以商用空調 RTU 異常處理為驗證場景**  
> 文件性質：組員選題、開發、整合與驗收依據  
> 驗證定位：**教學與概念驗證（Proof of Concept, PoC）**。本契約的數據門檻只適用於本專題固定測試集，不代表商用 SLA、真實場域可靠度或產業效益保證。

---

## 0. 契約效力與責任邊界

1. 本題一經分配即不得換題；Owner 對本契約的核心範圍負責至 **2026/11/10 發表結束**。
2. 核心範圍與必交物不得自行刪除。技術方法若無法達標，可以提出替代方案，但必須：
   - 保留原 baseline 與比較結果；
   - 說明更換原因及證據；
   - 不改變固定輸入、輸出、API 與業務成果；
   - 經組長核准後才能更換。
3. Owner 負責自己模組的程式、資料、測試、文件、頁面、修錯與報告；本專題不設人工 reviewer。
4. 模組問題由 Owner 修正；跨模組問題由組長協調。Owner 不得把未完成核心功能轉交組長。
5. 每個實際開發日結束前須推送可追蹤進度；每週至少三次有意義的 commit。不得以空白、只改格式或無法執行的 commit 湊數。
6. 合併至 `main` 前，必須通過 GitHub Actions 自動契約測試，最後由組長核准。

---

## 1. 業務問題

設備告警常以控制面板、HMI 或儀表畫面呈現。現場人員若只拍照回傳，維運人員仍要人工辨識畫面、抄錄警報碼與讀值；模糊、反光、傾斜、裁切或字型特殊時，容易誤抄並延誤後續判斷。

本模組要將**設備畫面照片**轉成可追溯的文字、警報碼與數值證據，先判斷照片是否足以辨識；不確定時要求重拍或人工確認，絕不以高信心輸出猜測結果。輸出只作為案件證據，不能單獨視為故障診斷。

### 預期價值

- 減少人工轉錄警報碼與讀值的時間。
- 降低誤抄設備畫面的風險。
- 在進入故障分析前攔截不可讀照片。
- 以固定測試集量化辨識與拒答能力，而不是宣稱已通過真實工業現場驗證。

---

## 2. 使用者與使用者故事

### 主要角色

- **報修／現場人員**：上傳設備畫面照片，依品質提示重拍或確認辨識結果。
- **維運主管／技師**：查看原圖、畫面區域、OCR 文字、警報碼、讀值、信心及人工修改歷程。
- **後續故障分析模組**：可選擇引用已確認的 `evidence_id` 與 `alarm_code`，但不得把 OCR 當成唯一診斷依據。

### 使用者故事

1. 作為現場人員，我希望上傳照片後立即知道是否模糊、反光、傾斜或裁切，並收到可理解的重拍建議。
2. 作為維運人員，我希望系統辨識警報碼、文字與數值，同時能對照原圖位置與信心，再人工確認或修正。
3. 作為後續模組，我希望收到固定格式的 `evidence_id`、結構化讀值及品質狀態，而不是自行解析 OCR 字串。
4. 作為稽核者，我希望保留原始結果、人工修正、時間與版本，知道最終值是模型辨識或人工輸入。

---

## 3. 核心範圍（全部必做）

1. 接收與案件 `case_id` 綁定的設備畫面圖片，儲存雜湊、檔案資訊及證據識別碼。
2. 執行影像品質檢查：至少涵蓋模糊、過曝／反光、明顯傾斜、畫面裁切與非設備畫面。
3. 找出／校正設備螢幕區域，完成旋轉、透視、對比與去雜訊等必要前處理。
4. OCR 輸出原始文字、正規化文字、警報碼，以及畫面中可辨識的數值與單位。
5. 每個結構化欄位附信心與影像證據位置；低信心時不得硬填，應回傳 `null`、`needs_recapture` 或 `needs_human_review`。
6. 提供人工確認、修正、駁回及要求重拍功能；保留修改前後值與操作人。
7. 提供非 AI baseline、改良的 CV／OCR 方法、固定測試集、量化比較及至少三類失敗案例。
8. 全程地端處理；圖片、OCR 文字及結果不得送往雲端服務或 LINE。
9. 以 `case_id` 與 `evidence_id` 串接後續第三、第四、第五模組；不得直接寫入其他模組資料表。

---

## 4. 固定輸入與輸出

### 4.1 輸入限制

- `case_id`：既有 UUIDv4，由第一模組建立；本模組不得另建或改寫。
- 必做格式：JPEG、PNG、WebP。
- 單張圖片大小上限：10 MB；像素過小、解碼失敗或不支援格式須回傳可理解錯誤。
- 必須移除或避免展示不必要的 EXIF 位置資料。
- 圖片來源：`internal_web` 或測試資料；LINE 不得上傳設備照片。
- `asset_id` 可選；若提供，只作為關聯資料，不得用來強迫 OCR 輸出特定警報碼。

### 4.2 輸出欄位

| 欄位 | 型別／允許值 | 規則 |
|---|---|---|
| `evidence_id` | UUIDv4 | 每張原始圖片唯一，人工重跑不得另造原圖紀錄 |
| `case_id` | UUIDv4 | 必須等於輸入案件 |
| `sha256` | string | 原始檔雜湊，供去重及稽核 |
| `quality_status` | `readable`、`needs_recapture`、`unrelated` | 不可讀或無關圖片不得輸出高信心警報碼 |
| `quality_issues` | string array | `blur`、`glare`、`overexposed`、`skew`、`cropped`、`too_small`、`blank`（螢幕沒有顯示）、`screen_not_found`（系統自動找不到螢幕，只由系統輸出、不用於人工標註）等白名單值 |
| `screen_region` | polygon \| null | 影像座標；找不到時為 `null` |
| `screen_source` | `auto`、`manual` \| null | `screen_region` 的來源：`auto` 系統自動找螢幕（**自動找不到螢幕時也是 `auto`**，此時 `screen_region` 為 `null`、`quality_issues` 含 `screen_not_found`）；`manual` 使用者手動框選螢幕後重新辨識（第 10 節）；`null` 表示沒有找螢幕（baseline）或還沒辨識。只表示框選來源，**不代表辨識成功** |
| `raw_text` | string | 全文辨識引擎（主引擎）的原文，不改字、不刪字（形近字修正也不能改這裡）；同一行用空白、不同行用換行接起；沒讀字或結果為空時為空字串 |
| `recognized_text` | string | 完整全文：`raw_text` 經影像重辨識（第 7.2 節第 7 點）或 Paddle 形近字修正（`fieldfix-v1`）**逐字替換同一個字的位置**後的結果；沒有替換時等於 `raw_text`；沒讀字時為空字串。不得由 `alarm_code`、`readings` 拼回，也不得為了配合它們改寫或刪除其他文字 |
| `normalized_text` | string | 只對 `recognized_text` 做轉大寫、空白合併，不做其他修改 |
| `tesseract_text` | string \| null | 同一張轉正後螢幕的 Tesseract 原文。主引擎是 Tesseract 時等於 `raw_text`；沒跑 Tesseract（讀字前被擋、主引擎不是 Tesseract）或不保留文字（`unrelated`）時為 `null` |
| `text_source` | object \| null | 全文怎麼產生：`engine`（主引擎與版本）、`engine_mode`（版面模式）、`preprocess`（前處理版本，baseline 為 `null`）、`reread`（這張實際用到的重辨識／修正方法與版本，例如 `dotmatrix-v4`、`fieldfix-v1`；沒有任何重辨識或修正時為 `null`）、`composer`（文字組合版本）。沒有保留任何文字時為 `null` |
| `text_rereads` | object array | 機器重辨識與修正紀錄，每個被重辨識或修正的字一筆：`field`（例如 `SAT.value`）、`engine_text`（主引擎原字）、`engine_confidence`、`candidate_text`（重辨識候選字，認不出時為 `null`）、`confidence`（重辨識信心 0–1）、`bbox`（原圖座標）、`method`（修正來源：方法與版本，點陣重辨識 `dotmatrix-v4`、Paddle 形近字修正 `fieldfix-v1`；形近字修正的 `confidence` 沿用主引擎信心、`adopted` 一定是 `true`）、`position`（`{"line", "word"}`：在 `text_blocks` 第幾行第幾個字，從 0 起算）、`adopted`（是否換進 `recognized_text`）。沒有時為 `[]`。未經人工確認的候選不得當正式值 |
| `text_blocks` | object array | 跟 `recognized_text` 一致的每一行：`text`、`confidence`（該行最低字信心；重辨識採用的字用重辨識信心）、`bbox`（原圖座標），照閱讀順序；`"\n"` 接起所有 `text` 等於 `recognized_text`；沒有文字時為 `[]` |
| `alarm_code` | string \| null | 必須符合警報碼格式及信心門檻，否則為 `null` |
| `readings` | object array | 每筆含 `name`、`value`、`unit`、`confidence`、`bbox` |
| `field_confidence` | object | `alarm_code`、各 reading 與文字區塊的 0–1 信心 |
| `review_status` | `unreviewed`、`confirmed`、`corrected`、`rejected` | 由人工覆核操作更新 |
| `model_version` | string | 照這張實際用到的設定，包含 OCR 引擎、前處理、重辨識（沒有重辨識時寫 `reread-none`）、文字組合、解析規則與把關規則（`gate-v1`）版本；固定假資料為 `mock-v0` |

`raw_text`、`recognized_text`、`text_blocks` 的關係：主引擎讀出的每個字只有兩種結果——原字保留，或被重辨識採用的候選字（或形近字修正後的字）替換在**同一個位置**；字的數量、順序、行都不變。被替換、修正和認不出的字都記在 `text_rereads`（原字、修正後的字、修正來源）。

---

## 5. 固定 API 契約

OpenAPI 文件是唯一介面真相。所有端點使用 `/api/v1`；任何欄位或端點變更皆須先更新 OpenAPI、契約測試與版本紀錄，再經組長核准。

### 5.1 必做端點

| Method | Path | 用途 |
|---|---|---|
| `POST` | `/api/v1/cases/{case_id}/evidence/images` | 上傳圖片、驗證檔案、計算雜湊並建立 `evidence_id` |
| `POST` | `/api/v1/evidence/{evidence_id}/ocr` | 執行品質檢查、畫面校正、OCR 與結構化解析；選填 body `{"screen_region": [[x, y] × 4]}` 用人工框選的螢幕範圍重新辨識（第 10 節） |
| `GET` | `/api/v1/evidence/{evidence_id}` | 取得原圖中繼資料、OCR 結果、信心與覆核狀態 |
| `PATCH` | `/api/v1/evidence/{evidence_id}/review` | 人工確認、修正、駁回或要求重拍，寫入稽核紀錄 |
| `GET` | `/api/v1/cases/{case_id}/evidence` | 列出案件證據，供後續模組依 `evidence_id` 引用 |

成功的 HTTP status：上傳圖片會建立新的 `evidence_id`，回 `201 Created`；OCR、人工修正與查詢都是對既有證據的動作或查詢，回 `200 OK`（`docs/06` 第 5.2 節）。

### 5.2 OCR 成功回應 envelope

```json
{
  "request_id": "uuid",
  "case_id": "uuid",
  "module": "evidence_ocr",
  "status": "success",
  "data": {
    "evidence_id": "uuid",
    "sha256": "hex-string",
    "quality_status": "readable",
    "quality_issues": ["skew"],
    "screen_region": [[120, 80], [920, 85], [900, 620], [130, 610]],
    "raw_text": "ALARM E07\nSAT 18.8 C",
    "recognized_text": "ALARM E07\nSAT 18.0 C",
    "normalized_text": "ALARM E07 SAT 18.0 C",
    "tesseract_text": "ALARM E07\nSAT 18.8 C",
    "text_source": {
      "engine": "tesseract-5.5.0",
      "engine_mode": "psm6",
      "preprocess": "pre-v4",
      "reread": "dotmatrix-v4",
      "composer": "text-v1"
    },
    "text_rereads": [
      {
        "field": "alarm_code",
        "engine_text": "E07",
        "engine_confidence": 0.95,
        "candidate_text": "E07",
        "confidence": 0.96,
        "bbox": [400, 200, 470, 240],
        "method": "dotmatrix-v4",
        "position": {"line": 0, "word": 1},
        "adopted": true
      },
      {
        "field": "SAT.value",
        "engine_text": "18.8",
        "engine_confidence": 0.90,
        "candidate_text": "18.0",
        "confidence": 0.91,
        "bbox": [390, 280, 470, 340],
        "method": "dotmatrix-v4",
        "position": {"line": 1, "word": 1},
        "adopted": true
      }
    ],
    "text_blocks": [
      {"text": "ALARM E07", "confidence": 0.93, "bbox": [310, 200, 470, 240]},
      {"text": "SAT 18.0 C", "confidence": 0.91, "bbox": [310, 280, 510, 340]}
    ],
    "alarm_code": "E07",
    "alarm_box": [400, 200, 470, 240],
    "readings": [
      {
        "name": "SAT",
        "value": 18.0,
        "unit": "C",
        "confidence": 0.91,
        "bbox": [310, 280, 510, 340]
      }
    ],
    "field_confidence": {"alarm_code": 0.96, "SAT": 0.91},
    "review_status": "unreviewed"
  },
  "confidence": 0.92,
  "evidence": [
    {"type": "image", "id": "uuid", "sha256": "hex-string"}
  ],
  "needs_human_review": true,
  "warnings": ["畫面已做透視校正，請人工確認警報碼。"],
  "model_version": "improved+screen-v2+quality-v4+pre-v4+tesseract-5.5.0+psm6+dotmatrix-v4+text-v1+regex-v2+gate-v1+thr-v4",
  "processing_ms": 1650,
  "created_at": "2026-09-21T09:12:00+08:00"
}
```

### 5.3 不可讀圖片回應規則

不可讀圖片仍使用成功 envelope，但必須：

- 頂層 `status="needs_review"`；
- `quality_status="needs_recapture"`；
- `alarm_code=null`、`readings=[]`；
- `needs_human_review=true`；
- `warnings` 提供具體重拍建議；
- 不得以影像檔名、資產編號或其他先驗資訊猜測畫面內容。

文字欄位：讀字前就被擋下（例如找不到螢幕、空白）時，`raw_text`、`recognized_text`、`normalized_text` 為空字串，`tesseract_text`、`text_source` 為 `null`，`text_blocks`、`text_rereads` 為 `[]`；讀字後才判定要重拍時，保留實際讀到的全文與重辨識紀錄（讓覆核者知道讀到什麼），但仍不輸出警報碼與讀值；`unrelated` 一律不保留文字（第 10 節）。

### 5.4 錯誤回應 envelope

```json
{
  "request_id": "uuid",
  "case_id": "uuid-or-null",
  "module": "evidence_ocr",
  "status": "error",
  "error": {
    "code": "IMAGE_DECODE_FAILED",
    "message": "圖片無法解碼，請改用 JPEG、PNG 或 WebP。",
    "details": {},
    "retryable": false
  },
  "trace_id": "uuid",
  "created_at": "2026-09-21T09:12:00+08:00"
}
```

### 5.5 人工修正規則

- 修正請求必須包含 `reviewer_id`、`decision`、修正值與理由；真正身分與權限只取自已驗證 session，body 的 `reviewer_id` 必須與 session actor 相符且不得作為授權依據。
- 保留模型原始結果，不得用人工值覆蓋到無法追溯。
- 後續模組預設只使用 `confirmed` 或 `corrected` 的結果；若使用未覆核結果，必須收到 `needs_human_review` 警示。
- 同一請求重送須具冪等性，不可重複建立稽核紀錄。

---

## 6. 資料集與標註責任

### 6.1 最低資料規模

Owner 必須建立 **120 張核心影像**，每張都必須經人工檢查，包含：

- 60 張由自製畫面產生器產生的乾淨／可控影像；
- 30 張針對獨立畫面、以手機重新拍攝的影像，涵蓋角度、距離、亮度與反光；
- 30 張不可讀或無關的負例，包括嚴重模糊、過曝、截斷、空白與非設備畫面。

固定切分：

- 開發／訓練與規則調整：70 張；
- 驗證與信心門檻調整：20 張；
- 組長保管的 holdout：30 張，其中至少 10 張乾淨可讀、10 張手機實拍、10 張不可讀／無關。

### 6.2 防止資料洩漏

- 必須先按「原始畫面模板、警報內容與拍攝批次」分組，再切分資料，最後才做資料增強。
- 同一張基底影像的旋轉、模糊、裁切或顏色變體不得分散到開發集與鎖定測試集。
- 資料增強圖只是衍生資料，必須和原始 `source_scene_id` 留在同一 split，不得計入 120 張獨立核心影像。
- 鎖定測試集須含未見過的畫面配置或拍攝批次；owner 核對標註後，正式評分完成前不得再用鎖定測試集調整規則、參數或門檻。

### 6.3 每張標註

- `scene_id`、來源、授權／自製證明與資料切分；
- `quality_status` 與 `quality_issues`；
- 螢幕區域 polygon 或明確標示「找不到」；
- 完整可見文字與標準化文字；
- 警報碼；沒有時明確標為 `null`；
- 可見數值的名稱、數值、單位與 bbox；
- 是否應重拍、是否需人工覆核；
- 圖片是否經合成或增強，以及增強參數。

Owner 必須逐張檢查全部 120 張核心影像；標註有疑義時由組長決定並留下紀錄。資料卡必須清楚說明：資料以自製／合成與有限重新拍攝為主，不能代表所有廠牌、字型、面板或現場光線。

---

## 7. Baseline 與 AI／CV 方法

### 7.1 非 AI baseline（必做）

以原始全圖直接進行 OCR，不做螢幕定位、透視校正或品質拒絕；再用固定正規表示式抽取警報碼與數值。Baseline 必須使用相同鎖定測試集與相同輸出 schema。

### 7.2 改良方法（必做）

1. 使用 OpenCV 進行方向修正、螢幕區域定位／人工框選備援、透視校正、對比增強及去雜訊。
2. 使用可在地端及 ARM64 執行的 OCR 引擎；優先採穩定的本地 OCR，禁止把雲端 OCR 當必要依賴。
3. 以領域字元白名單、警報碼格式與數值／單位 parser 做 deterministic 後處理，但不得把不確定字元硬改成特定代碼。
4. 使用驗證集設定信心門檻；低信心、品質不良或解析衝突時拒絕輸出警報碼。低信心的警報碼為 `null`；低信心的讀值不放進正式 `readings`，只在覆核頁顯示候選值並標示「需要人工確認」。門檻依 `calibrate.py` 的事先規則在方法固定後用驗證集選出（候選間隔 0.05、警報碼與讀值分開選、取輸出錯誤率 ≤ 5% 的門檻中最小者；沒有合格門檻就交人工）。
5. 比較至少兩組可重現設定：raw baseline 與「品質檢查＋影像前處理＋OCR＋結構化解析」完整流程。
6. 保存 OCR 引擎版本、前處理參數、解析規則版本與處理時間。
7. **點陣模板重辨識是新增的辨識方法**（`dotmatrix-v4`）：主引擎負責排版與找位置，警報碼、讀值名稱、數值與單位那幾個字再裁出原影像、用 5×7 點陣字型模板比對重新認。每個重辨識的字都記在 `text_rereads`（原字、候選字、信心、原圖位置、方法版本、是否採用），`raw_text` 保留主引擎原文。模板認不出來（沒採用）的警報碼或讀值**一律不輸出成正式值**、標 `needs_review`，跟信心門檻無關（`gate-v1`）；主引擎原字與候選只給覆核頁參考。
   - 限制：模板抄自本專題資料產生器（`data_factory/generators/generate_m2.py`）的字型，等於事先知道設備用哪一種點陣字型；對自製合成畫面有優勢，換成其他廠牌或字型不一定有效，要換模板。
   - 開發組用來設計切字與比對規則，信心門檻仍由驗證組選；開發組分數不能當正式驗收結果。

若採用神經網路 OCR／品質分類器，必須同時保留 CPU 可用或 Tesseract 類本機 fallback；正式展示不可依賴 5070 Ti 或 5080。

---

## 8. 獨立頁面驗收

至少提供下列可操作頁面：

1. **圖片上傳／拍攝頁**：預覽原圖、檔案限制、上傳狀態與品質回饋。
2. **OCR 覆核頁**：顯示原圖、螢幕 polygon／裁切圖、OCR 區塊、警報碼、數值、信心與警示；可以確認、修正、駁回或要求重拍。
3. **評估頁**：比較 baseline 與完整流程，顯示 CER、警報碼正確率、數值正確率、品質拒絕矩陣、版本及失敗案例。

前端統一使用 **FastAPI + Jinja2 + Bootstrap + 少量 JavaScript**；不得另建 React／Vue 前端。頁面必須能單獨展示，也必須嵌入共用整合導覽。

---

## 9. 量化指標與最低驗收門檻

> 所有門檻均以版本鎖定的 30 張 holdout 與指定腳本計算；只能稱為「本 PoC 測試結果」。不得以合成資料結果宣稱已達真實工廠、特定品牌或安全關鍵場域的準確率。

| 指標 | 定義 | 最低門檻 |
|---|---|---|
| 警報碼 exact-match accuracy | 在「可讀且確有警報碼」的鎖定測試影像中，正規化後完全一致的比例 | **≥ 90%** |
| Character Error Rate（CER） | 在可讀影像上，完整標準文字的字元錯誤率 | **≤ 12%** |
| 數值＋單位正確率 | 名稱、正規化數值與單位全部正確才計成功 | **≥ 85%** |
| 不可讀影像召回率 | 應重拍／無關圖片中，被系統正確拒絕的比例 | **≥ 90%** |
| 不可讀影像精確率 | 系統拒絕的圖片中，確實應重拍／無關的比例 | **≥ 80%** |
| 高信心錯誤率 | 警報碼錯誤但未標示人工覆核／重拍的比例 | **≤ 5%** |
| 相對 baseline 改善 | 警報碼正確率或 CER 至少一項的相對改善；另一項不可惡化超過 2 個百分點 | **≥ 10%** |
| Mac 單張延遲 | 模型暖機後、單一請求、固定測試圖的 p95 | **≤ 5 秒** |
| API 契約測試 | 上傳、OCR、查詢、覆核、錯誤與冪等測試 | **100% 通過** |

CER 報兩種，用**同一個正規化函式**（轉大寫、空白合併）、**同一份完整標準文字**、**同一組照片分母**（所有答案為可讀的照片）：

- **完整文字 CER**（主要，對應上表門檻）：正規化(`recognized_text`) 對正規化(完整標準文字) 的編輯距離 ÷ 標準文字字數，含點陣重辨識的貢獻。
- **Tesseract 原文 CER**（對照）：正規化(`tesseract_text`) 對同一份標準文字。主引擎不是 Tesseract 時，評估程式另外用同一批照片、同一套前處理跑 Tesseract 取得對照文字。
- 可讀照片被誤拒時仍留在分母：讀字前被擋＝空字串；讀字後被擋＝實際保留的全文（`unrelated` 不保留文字＝空字串）。不能只算成功輸出的內容。同時報誤拒率與輸出比例。

人工修正後的結果不得計入模型辨識指標；必須同時報告「模型原始結果」與「人工覆核後資料品質」。若完整流程未優於 baseline，不可隱藏結果，必須保留比較並使用品質拒絕與人工確認確保核心流程安全。

---

## 10. 已知失敗情境與人工降級

至少實作並展示以下降級，不得只有文件說明：

| 失敗情境 | 系統行為 | 人工降級 |
|---|---|---|
| 嚴重模糊、反光、過曝或裁切 | `needs_recapture`，不輸出警報碼與讀值 | 顯示具體重拍指示：靠近、對焦、避開反光、完整框入畫面 |
| 找不到螢幕或透視校正失敗 | 保留原圖及錯誤原因（`screen_not_found`），不套用錯誤 ROI | 讓使用者手動畫出螢幕區域後重新辨識：OCR 端點選填 `screen_region`（原圖座標四個角、順序不限）；先檢查權限再檢查座標（超出照片、連不成四邊形、框太小回 400 `INVALID_SCREEN_REGION`）；框選後照常做品質檢查；每次重跑另留一筆 OCR 紀錄；回應 `screen_source="manual"`、`model_version` 寫 `screen-manual`；評估的人工框選成績另外列（用標註框模擬人工輸入、不算模型原始成績、不用來判定達標） |
| OCR 低信心或警報碼格式衝突 | `alarm_code=null` 或標示需人工覆核，不用 regex 強行修正 | 人工對照原圖輸入，保留修正前後值 |
| OCR 引擎未載入、逾時或記憶體不足 | 回傳可重試錯誤，不丟失原圖與 `evidence_id` | 使用 CPU／穩定 OCR fallback；仍失敗則人工輸入 |
| 非設備畫面或可能含敏感內容 | 標示 `unrelated`，不送後續模型 | 人工刪除或改傳正確照片；日誌不保存可辨識影像內容 |
| 重複上傳相同檔案 | 以 `case_id + sha256` 偵測重複 | 顯示既有證據，讓使用者選擇沿用或明確建立新版本 |

最少三個失敗案例須進入正式發表備援清單，並附原圖、預期行為、實際結果與畫面。

---

## 11. 必交物（缺一即未完成）

- 可執行的模組原始碼及清楚的目錄結構。
- `/api/v1` OpenAPI 規格、JSON Schema、成功／錯誤範例及契約測試。
- 120 張核心資料、原始檔、標註、切分清單、data card、來源／授權與防資料洩漏說明。
- raw OCR baseline、完整 CV／OCR pipeline 與可重跑的評估腳本。
- 30 張 holdout 逐張輸出、混淆／錯誤分析、彙總指標與 baseline 比較。
- 圖片上傳頁、OCR 覆核頁、評估頁。
- 人工修正稽核紀錄與資料庫 migration／seed。
- 至少三個已實作的失敗／人工降級案例。
- 自動化單元測試、API 契約測試、整合測試與測試報告。
- `README`：安裝、啟動、影像格式、OCR 引擎、模型／規則版本、測試、限制、常見錯誤、備援操作。
- `.env.example`；不得包含任何真實密碼、token 或內部路徑。
- 3–5 分鐘個人展示流程、講稿、結果圖表與一頁限制說明。

---

## 12. MacBook Pro M4 Pro 正式驗收

正式展示的唯一必要運算設備是 **MacBook Pro M4 Pro／48GB**。本模組在 10/25 前必須通過：

1. 以 ARM64 相容環境啟動 API、OCR、PostgreSQL 與頁面，不依賴 5070 Ti、5080、雲端 OCR 或台中／宿舍網路。
2. 在斷網狀態完成：選既有 `case_id` → 上傳圖片 → 品質判斷 → OCR → 人工修正／確認 → 後續模組取得 `evidence_id`。
3. 從乾淨資料庫執行 migration 與 seed 後，固定 Golden Case 可重建相同結構化結果。
4. 連續處理固定 30 張 holdout 不崩潰、不漏失檔案，評估指標能由腳本重建。
5. 模型暖機後單張 p95 延遲符合第 9 節；首次載入時間須另外報告，不得混入或隱藏。
6. 完整流程中，同一 `case_id` 能產生 `evidence_id`，並被第三至第五模組引用；不可要求其他模組讀取本模組內部資料表。
7. 分工後第 3 週（G4）起參與每週 10–15 分鐘 Mac Golden Case 冒煙測試；失敗時由 Owner 當週修正。

---

## 13. 每週 Gate 與逾期處置

Gate 是「可執行成果」，不是口頭進度。未附程式、測試、資料或畫面視為未通過。

| 日期 | 必須完成並可驗收的成果 |
|---|---|
| **分工後 3 天內** | 第 5.1 節端點的 API mock（回傳假資料）通過自動檢查。 |
| **分工後第 1 週** | 凍結資料標註 schema 與警報碼／reading 輸出 schema；切分沿用資料產生時的標記並從此鎖定；至少 80 張核心資料完成；raw OCR baseline 可輸出合法格式；圖片上傳、儲存、雜湊、查詢與 raw OCR API 可用；第一版品質檢查、人工框選／覆核頁可操作；列出圖片安全與授權規則；單元及 API 契約測試進 CI。 |
| **分工後第 2 週** | 120 張核心資料完成（切分不變）；完整 CV／OCR pipeline 可運行並產生第一版指標；人工確認／修正與稽核完成；可用 `case_id`、`evidence_id` 串接共用 DB 及後續 mock API。 |
| **分工後第 3 週** | 組長用 30 張鎖定測試完成正式評分；所有最低門檻已有證據；至少三個失敗降級可操作；Mac ARM64 通過完整模組測試及主流程整合；文件與頁面進入修整。 |
| **10/25** | 功能凍結：全部必交物、測試、migration、seed、評估報告、README、備援、講稿與 Mac Golden Case 通過；建立可回復的 release tag。10/26 後只修錯、穩定、彩排，不新增核心功能。 |

任何 Gate 未通過時，組長可立即停止本模組的加分功能、指定協作者與要求書面恢復計畫；Owner 仍須完成、說明與驗收本模組。

---

## 14. 明確不做

- 不做 RTU 故障分類、根因判斷或維修建議；這些屬第三、第四模組。
- 不把警報碼直接等同於三類 RTU 故障；OCR 只提供證據。
- 不做一般物件偵測、零件瑕疵檢測、影片串流、熱像辨識、條碼盤點或人臉辨識。
- 不承諾支援所有設備品牌、字型、語言與極端現場條件。
- 不自動停機、重啟、改參數或操作任何實體設備。
- 不透過 LINE 接收或回傳圖片、OCR 文字、設備內容或模型判斷。
- 不使用雲端 OCR 或外部多模態 API 處理圖片。
- 不用人工修正後答案灌回模型原始指標，也不把合成資料成績宣稱為真實工廠準確率。
- 不在 10/25 後新增第二產業版本或其他加分功能。

---

## 15. 分工與生效

本模組 owner 由組長指派，並以組長在 repo 公布的分工為準；公布即生效，不另簽名。選題後不得更換；核心範圍不得縮減；方法變更須經組長核准；所有責任持續至 2026/11/10 發表結束。

---

## 16. 版本紀錄（第 4.2 節輸出欄位）

| 日期 | 變更 | 依據 |
|---|---|---|
| 2026-10-05 | 新增 `alarm_box`、`text_blocks`；解析規則 `regex-v2` | 組長 10/5 |
| 2026-10-11 | 新增 `recognized_text`、`tesseract_text`、`text_source`、`text_rereads`；`raw_text` 定義為主引擎原文；`normalized_text` 改為只對 `recognized_text` 正規化；`text_blocks` 改為跟 `recognized_text` 一致；`model_version` 照實際設定（加 `text-v1`，沒有重辨識寫 `reread-none`）；第 7.2 節第 7 點點陣模板是新增辨識方法與限制；第 9 節兩種 CER | 組長 10/10 第 D、E 點、10/11 定案 |
| 2026-10-11 | 新增 `screen_source`（`auto`／`manual`／`null`）；OCR 端點新增選填 body `screen_region`（人工框選螢幕） | 組長 10/10 第 6 步做法、10/11 同意（第 3 點） |
| 2026-10-11 | 把關規則 `gate-v1`：點陣模板認不出來的警報碼／讀值獨立攔下、不輸出，標 `needs_review`（不靠信心門檻）；`model_version` 加 `gate-v1` 一段 | 組長 10/11 第 2 點（在 c44dbac 重現門檻 0.00 時仍輸出） |
| 2026-10-11 | 把關規則 `gate-v2`：同時讀到「ALARM NONE」和其他警報列（有代碼或讀不懂）判成衝突，警報碼不輸出、標 `needs_review`；`model_version` 的把關段改寫 `gate-v2` | 組長 10/11 第 5 點（ALARM NONE 與 E 碼衝突） |
| 2026-10-13 | 誤擋修正：`quality-v5`（螢幕銳利度 0.40～0.56 先讀字，設備關鍵字讀到 3 種以上才可讀，可讀時 `quality_issues` 標 `blur` 並提醒人工對照原圖；裁切要貼邊的字旁邊有同一行的字才算）、`pre-v5`（沒讀齊設備關鍵字時強制平場校正再讀一次）、`gate-v3`（標 `blur`、或平場校正再讀時，信心低於 0.46 的警報碼、讀值不輸出）。輸出欄位不變；首次正式結果（holdout 10/13）保留 | 組長 10/13（正常手機照片被誤擋，只用 development 和補拍照片修） |
| 2026-10-14 | 選用讀字引擎：環境變數 `RTU_OCR_ENGINE=paddle` 改用 PaddleOCR（PP-OCRv6_small 找字＋認字），一起換成 Paddle 的設定：不做點陣重認、形近字修正 `fieldfix-v1`、模糊直接擋的門檻 0.30（品質版本寫 `quality-v5p`）、門檻 `thr-e9b-1`、自動找不到螢幕時用整張照片讀到的字推螢幕框（找螢幕那一段寫 `screen-text-v1`，`screen_source` 仍是 `auto`）。預設（沒設）跟以前完全一樣；輸出欄位不變 | 使用者 10/14（降低整體錯誤率；validation 比較見 REPORT 第 11 節） |
| 2026-10-14 | Paddle 模式修正：① Paddle 出錯時整張照片改走 Tesseract 的完整管線（點陣重辨識、Tesseract 的模糊門檻與信心門檻、同一個人工框），引擎版本加 `+fallback`（`model_version`、`text_source.engine`）；之前只換讀字器、沿用 Paddle 的設定，會跳過點陣重辨識。② `raw_text` 保留 Paddle 原文；形近字修正 `fieldfix-v1` 只放進 `recognized_text`，每個改過的字記在 `text_rereads`（`method` 寫 `fieldfix-v1`），`text_source.reread` 照實際方法寫。欄位不增減；Paddle 模式正常時 `model_version` 不變 | 組長 10/14 PR #99 複查（組長重現 SAT 12.0 輸出成 12.8；原輸出「0ad 35 x」被改成「OAD 35 %」） |
| 2026-10-17 | 預設讀字引擎改成 PaddleOCR：`RTU_OCR_ENGINE` 沒設（或設 `paddle`、其他值）就用 PaddleOCR，明確設 `tesseract` 才用 Tesseract；Paddle 沒裝或出錯時整張照片改走 Tesseract 完整管線（`+fallback`，原因記在 `details.engine_fallback`），Tesseract 保留作故障備援；方法、模型、門檻跟 acceptance-v002 固定、驗收的一樣 | 組長 10/17 定案（acceptance-v002-run1 五條切換成立） |

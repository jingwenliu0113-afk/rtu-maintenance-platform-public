# M3 RTU 故障分析

從 RTU 感測時序判斷四種狀態（正常、外氣風門卡住、Economizer 設定異常、送風溫度感測器偏移），
證據不足時回 `unknown`，並附資料品質與判斷依據，讓主管複核。契約：`docs/03_RTU故障分析.md`。

> **正式判斷是規則版（2026-10-07 起）**：locked test 上規則版 macro-F1 0.423 高於 AI 0.365，依 REPORT 6.1 第 5 條切換；
> **兩者都未達契約門檻 0.70**（組長核定「不改門檻、照實報告」，REPORT 6.2）。
> 正式標籤用規則版的判斷（信心是 null）；AI 每次照算，四類機率、前兩名、判斷依據放在 `data.ai_comparison` 當第二意見。
> 兩個方法判斷不一樣或 AI 沒把握時，`low_confidence` 與 `needs_human_review` 都是 true，原因寫在 `warnings`（REPORT 6.3）。

> **PoC 聲明**：資料來自美國勞倫斯柏克萊國家實驗室（LBNL）公開、在 ORNL 實驗設施量測的 RTU 資料集。
> 準確率只代表這份測試資料的結果，**未經真實現場驗證**，不代表任何品牌設備或實際場域的表現。
> 模型輸出的依據只是「模型判斷依據」，不是故障的因果證明。
> 資料授權：**CC BY 4.0**（Creative Commons Attribution 4.0 International），標在 OpenEI 的資料頁
> （https://data.openei.org/submissions/5763 ，data.gov 目錄同樣標示；2026-10-10 查證）；引用 DOI 10.25984/1881324
> （Granderson, J., et al. *LBNL Fault Detection and Diagnostics Datasets*. LBNL, 2022, OEDI）。
> 9/28 只查了 LBNL 資料頁與 DataCite，都沒有列出授權，所以 `data_manifest.csv` 的 `license` 欄當時照實寫「未標示」並附 DOI 引用
> （組長 2026-09-30 回覆第 13 點），這次沒有改清冊。

## 檔案

| 檔案 | 內容 |
|---|---|
| `router.py` | 6 支 API（`/api/v1`，一律回 SuccessEnvelope／ErrorEnvelope；要登入） |
| `pages.py`、`templates/fault_analysis/` | 展示頁 `/demo/fault-analysis`（套共用版型；Jinja2＋Bootstrap＋Chart.js） |
| `service.py` | 分析流程（只做計算）：品質檢查 → 規則版（正式判斷）＋AI 對照（第二意見）→ 不一致或 AI 沒把握時標需要人工確認 |
| `store.py` | 共用 PostgreSQL：`fault_analyses`、`audit_logs`、`idempotency_keys`（寫法照 M5） |
| `telemetry.py` | 感測資料入口：CSV 解析、依案件抓事發前兩小時的資料（判斷本身仍在 `service.analyze`） |
| `simulate_bms.py` | 模擬 BMS：把展示資料送進匯入接口的小程式（不做真的 BMS 協定） |
| `quality.py` | 資料品質檢查（缺欄、單位、時間順序、離群、過短、常數、取樣間隔…） |
| `features.py` | 時窗特徵（API 與訓練共用） |
| `baseline.py` | 非 AI 規則版（也是 fallback） |
| `model.py` | 模型載入與判斷依據（逐節點貢獻） |
| `pipeline/` | 資料轉換、清冊、訓練、評估、範例與 Golden Case 素材、Mac 驗收（離線用） |
| `artifacts/` | 規則門檻、模型清單、凍結的模型檔 `rf_model.pkl`（組長 10/2 要求放進 repo，用 `git add -f` 加入） |
| `samples/` | 展示頁的範例時窗（只用 validation） |
| `static/` | Chart.js 4.4.4（MIT，斷網展示用；Bootstrap 用共用的 `/static/vendor/bootstrap/`） |
| `REPORT.md`、`MODEL_CARD.md` | 評估報告、模型說明 |
| `requirements-compare.txt` | 只有重跑「三種模型比較」（`pipeline/compare_models.py`）才需要的套件；API／展示不需要 |

## API

| 方法與路徑 | 成功 | 誰可以用 | 說明 |
|---|---|---|---|
| `POST /api/v1/cases/{case_id}/fault-analyses` | 201 | 主管 | 分析一段時窗；案件要存在；拒答時 `status=needs_review`、`label=unknown` |
| `POST /api/v1/cases/{case_id}/fault-analyses/from-telemetry` | 201 | 主管 | 不帶 body。依報修的設備和事發時間，抓 `telemetry_readings` 事發前兩小時的資料分析；流程同上，`data.telemetry_source` 記設備、時間範圍、`is_demo`。**找不到資料也回 201**，留下 unknown 紀錄 |
| `POST /api/v1/telemetry-readings/import` | 201 | 主管 | 匯入一台設備的 CSV（multipart：`file`、`site_code`、`asset_id`、`telemetry_dataset_id`、`is_demo`） |
| `GET /api/v1/cases/{case_id}/fault-analyses/latest` | 200 | 主管、稽核 | 該案件最新一筆（含覆核紀錄與稽核時間軸） |
| `GET /api/v1/fault-analyses/{fault_analysis_id}` | 200 | 主管、稽核 | 單筆；**M4、M5 用這支引用 M3 結果** |
| `POST /api/v1/fault-analyses/{fault_analysis_id}/reviews` | 200 | 只有主管 | 保留 `model_label` 與 `review_label`；`actor_id` 必須是登入的人；可帶 `based_on_review_id` 防止互相覆蓋 |

- 「誰在操作」一律取自登入 session（docs/06 第 3 節）；沒登入 401，角色不對 403，**被擋下的會在共用稽核紀錄留下 `security_rejection`**。
- `data` 主要欄位：`fault_analysis_id`、`label`、`model_label`、`low_confidence`、`abstention_reason`、
  `method`（`rule_based`／`fallback_rule_based`／`rule_based_degraded`／`none`；10/7 以前存的分析可能是 `random_forest`）、`data_quality`、
  `class_probabilities`（正式判斷是規則版，所以是 null）、`baseline`、
  `ai_comparison`（AI 第二意見：`label`、`confidence`、`class_probabilities`、`top2`、`evidence`、`explanation`、`abstained`、`abstention_reason`；
  AI 模型不能用時是 null）、`decision_trail`（拒答、fallback、第二意見不一致的判斷過程）、`reviews`、`audit_events`（這筆分析的稽核時間軸）。
- 頂層 `evidence`：規則版的依據（`source=rule_baseline`）＋AI 對照的依據（`source=ai_comparison`）＋感測時窗。
- POST 都接受 `Idempotency-Key` 標頭（共用的 `idempotency_keys` 表）：同一個人用同一個 key 重送，回傳第一次的結果。
- 錯誤碼：`CASE_NOT_FOUND`、`FAULT_ANALYSIS_NOT_FOUND`（404）、`FORBIDDEN`（403）、`REVIEW_CONFLICT`、
  `IDEMPOTENCY_KEY_REUSED`（409）、缺欄位 `INVALID_REQUEST`（400）。

### 感測資料入口（組長 M3 計畫第 2、3 項）

- **CSV 格式**：表頭是 `timestamp`＋canonical 欄位（`outdoor_air_temp_c`、`return_air_temp_c`、`mixed_air_temp_c`、`supply_air_temp_c`、
  `oa_damper_command_pct`、`fan_status`），加上選填的 `cooling_call`、`economizer_enabled`。`timestamp` 要 ISO 8601 帶時區，溫度攝氏，風門 0–100，狀態 0/1；
  格子可以留空（存 NULL，不補值）；UTF-8，上限 10 MB。
- **格式不對整份不收**（400）：`TELEMETRY_CSV_ENCODING`、`TELEMETRY_CSV_EMPTY`、`TELEMETRY_CSV_COLUMNS`（缺欄、不認得的欄、重複欄）、
  `TELEMETRY_CSV_ROWS`（`details.errors` 列出前 20 個問題的行號和欄位，`details.error_count` 是總數）、`TELEMETRY_CSV_TOO_LARGE`。設備不在名冊回 404 `ASSET_NOT_FOUND`。
- **重複不覆蓋**：同設備同時間已有資料就跳過，回應的 `duplicate_rows` 和 `warnings` 會寫。
- **匯入只看檔案本身**：筆數、取樣間隔仍由品質檢查判。5 分鐘一筆的資料可以匯入，但按按鈕時會被 `quality-v4` 擋下並回 unknown，這是對的（門檻沒改）。
- **事發前兩小時**：`[事發時間 − 120 分鐘, 事發時間)`，不含事發當下；時間來自 `case_inputs` 的 `observed_at`，精度來自 `intake_drafts`。
  精度是 `approx` 時照常分析並加警告；只到日期（`day`）時抓不出來，留下 unknown 紀錄。
- **找不到資料**：沒有報修資料、缺地點／設備／事發時間、時間沒有時區、時間只到日期、這段時間沒有資料，都回 201、`label=unknown`、`method=none`，
  原因寫在 `abstention_reason`（開頭「找不到感測資料：」），案件狀態不變，報修流程不中斷。
- **展示資料**：`is_demo` 一定要明確填。時窗裡只要有一筆是展示資料，整筆分析就標 `telemetry_source.is_demo=true`，`warnings` 和頁面都會寫明，
  不能當準確度；`pipeline/` 完全不讀這張表，所以也不會進訓練或評估。

### 模擬 BMS（組長 M3 計畫第 4 項）

把 LBNL 真實實驗片段的時間整段平移到事發前，當成現場 BMS 傳來的資料送進匯入接口：

```bash
python -m app.modules.fault_analysis.simulate_bms --list
python -m app.modules.fault_analysis.simulate_bms --base-url http://127.0.0.1:8000 --site TY-PLANT-01 --asset RTU-01 --incident 2026-09-21T14:00:00+08:00
```

- 沒指定 `--sample` 就用 Golden Case；只開放 golden、validation 組，quality 組是刻意改壞的反例，不能送。
- 最後一筆在事發前一分鐘，每筆間隔和數值都不變；LBNL 沒有的訊號（`economizer_enabled`）留空，不補值。
- `is_demo` 固定是 `true`，沒有選項可以關掉；`telemetry_dataset_id` 會加上 `+simulated-bms`。內容不是這台設備的真實量測，不能當準確度。
- 跟真的匯入一樣走 HTTP 接口，用 Demo 的主管帳號登入，要先開好服務。

### 資料存在哪

| 資料 | 位置 | 說明 |
|---|---|---|
| 分析結果 | `fault_analyses` | 一次一列、只新增不修改（模型原判一定保留）；原始 observations 放在 `data`，API 回應不含 |
| 建立分析、主管覆核、被擋下的操作 | `audit_logs`（`app/common/audit.py`） | 覆核只寫成稽核事件（`fault_analysis_review`），整合頁的「人工決策」看得到 |
| 防重複送出 | `idempotency_keys` | 跟 M5 同一套 |
| 匯入的感測資料 | `telemetry_readings` | 同設備同時間只留一筆；展示資料 `is_demo=true`；匯入動作在 `audit_logs` 記 `telemetry_import`（沒有案件） |

### 什麼時候會回 unknown

1. 資料品質不合格（缺欄、單位、時間順序、離群、過短、常數、取樣間隔不對…）
2. 風機沒運轉
3. 規則版判「正常」或「Economizer 設定異常」，但整段外氣都高於切換點、風門沒異常打開：兩者在物理上無法區分
4. 規則版（正式判斷）無法使用：停止正式判斷，AI 對照只供參考
5. AI 模型與規則版都無法使用：停止自動判斷
6. 整段沒有冷卻資料，R1、R3 都沒成立：R2 沒檢查，不能判正常（`method=rule_based_degraded`，REPORT 第 8 節）
7. 按「用設備資料分析」但找不到資料（上面「感測資料入口」）

### 什麼時候標「需要人工確認」（不是 unknown，但 `low_confidence` 與 `needs_human_review` 是 true）

1. 規則版與 AI 對照的判斷不一樣
2. AI 沒把握：低於拒答門檻（validation 決定的 0.60）、前兩名太接近，或 AI 認為這段時間看不出來
3. AI 模型不能用（`fallback_rule_based`）：只有規則版的判斷，沒有第二意見
4. 整段沒有冷卻資料（`rule_based_degraded`）：只判 R1、R3，R2 未檢查，沒有 AI 對照；這條路沒有經過正式測試（REPORT 第 8 節）

### 給 M4、M5

- 拿到 `fault_analysis_id` 後呼叫 `GET /api/v1/fault-analyses/{fault_analysis_id}`，或直接讀 `fault_analyses` 表。
- `label == "unknown"`、`low_confidence == true` 或 `needs_human_review == true` 時，**不可以當成確診**。
- 主管覆核過的話看 `data.latest_review_label`；`data.model_label` 永遠是模型原判。

## 第一次設定（Windows Command Prompt，照根目錄 README）

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -c constraints.txt
```

`requirements.txt`／`constraints.txt` 已經包含 M3 要用的 numpy、pandas、scikit-learn（組長已加進共用清單，見根目錄 README），不用再另外裝。

共用資料庫（Docker Desktop 裝好後）：

```
copy .env.example .env
docker compose up -d --wait
python -m app.common.db migrate
python -m app.common.db seed
```

## 從零重建（資料與模型）

1. 下載官方資料（約 292 MB，放在 `data_factory\work\m3\`，不進 Git），擷取四類並依 case file 切分：

   ```
   python -m data_factory.pipelines.prepare_m3 --download --output data_factory/releases/draft-v001/m3
   ```

   網路不穩時可以先用瀏覽器下載 https://fdddata.lbl.gov/data/Simulated_LBNL_FDD_Data_Sets_RTU/LBNL_FDD_Data_Sets_RTU.zip
   放到 `data_factory\work\m3\`，再把上面的 `--download` 換成 `--archive data_factory/work/m3/LBNL_FDD_Data_Sets_RTU.zip`。
   缺少任何一類會直接失敗，不會換成別的資料。

2. 產生資料清冊與欄位對照表：

   ```
   python -m app.modules.fault_analysis.pipeline.build_manifest
   ```

3. 訓練規則版與 AI 模型（只用 train／validation）：

   ```
   python -m app.modules.fault_analysis.pipeline.fit_baseline
   python -m app.modules.fault_analysis.pipeline.train
   ```

   `train` 訓練完會印出模型檔（`artifacts/rf_model.pkl`）的 SHA-256（同一個值也寫進 `artifacts/model_manifest.json` 的
   `artifact.sha256`）。**注意：重新訓練會覆蓋 repo 裡凍結的模型檔。**跑 locked test 的正式分數一律用凍結的檔
   （SHA-256 見 MODEL_CARD.md），不要先跑訓練；從零重建只用來確認流程可以重現。

3.5. **三種模型比較（Random Forest／LightGBM／XGBoost，可選，只是離線比較，不影響部署模型）**：

   ```
   pip install -r app/modules/fault_analysis/requirements-compare.txt
   python -m app.modules.fault_analysis.pipeline.compare_models
   ```

   規則寫在 REPORT.md 附錄 A（比較之前先定好，不因結果修改）：三種模型各自 18 組超參數網格，
   只用 train 訓練、只用 validation 挑超參數與比較，完全不讀 test；比較未校準 validation macro-F1，
   只有比 Random Forest 高 0.03 以上才換。結果寫進 `reports/validation/model_comparison.json`，摘要見 REPORT.md
   「三種模型比較（validation）」。**lightgbm、xgboost、narwhals 只有跑這個比較才需要，API 執行與其他測試都不需要**，
   不加進根目錄 `requirements.txt`／`constraints.txt`（組長 2026-09-30 回覆：展示用不到，不加進共用清單）。
   沒有這些套件時，`compare_models` 這支程式仍然「import 得進來」，只有真的執行比較才會噴錯；對應的測試也會自動跳過。

4. 產生展示範例與 Golden Case 素材，並跑 validation 評估：

   ```
   python -m app.modules.fault_analysis.pipeline.build_samples
   python -m app.modules.fault_analysis.pipeline.evaluate --split validation
   ```

   **14 個資料品質反例從 9/28 產生後就固定**，已經在 repo 的 `data_factory/releases/draft-v001/m3/quality_cases.jsonl`，
   **不用重跑** `pipeline.quality_cases`（它是從 test 時窗的複本加工的；案例固定後不再修改，也不再依它們調整品質規則，見 REPORT 第 4 節）。

   `build_samples` 會寫 `fixtures/golden_case_001/inputs/m3_sensor_fragment_*.json`，並在 `golden_case.json` 填上來源與 SHA-256。
   **Golden Case 定稿（`golden_case.json` 的 status=final）後，`build_samples` 會直接擋下、不寫任何檔案**；
   要換片段須另開 `golden_case_002`（docs/06 第 9 節）。

5. **正式分數（只有組長跑）**：

   ```
   python -m app.modules.fault_analysis.pipeline.evaluate --split test --confirm-locked-test
   ```

   owner 開發時不可以跑 test；看過 test 結果後，不得再調整模型、特徵、門檻或品質規則。

## 測試與啟動

```
pytest -v app\modules\fault_analysis
fastapi dev app/main.py
```

- 要用資料庫的測試（API、頁面）用 `_test` 資料庫；本機沒啟動資料庫會跳過，GitHub 自動檢查一定會跑。
- 打開 http://127.0.0.1:8000/demo/fault-analysis ，上方切換成「主管 A」→ 選案件 → 選「Golden Case」→「執行分析」。
- 沒有模型檔時，需要模型的測試會自動略過，API 會自動退回規則版。
- **展示「模型不可用」**（Mac、Windows 都一樣）：
  1. 打開專案根目錄的 `.env`，把 `M3_MODEL_PATH=` 填成一個不存在的檔案，例如 `M3_MODEL_PATH=not_exist.pkl`
  2. **重新啟動伺服器**：在跑 `fastapi dev app/main.py` 的終端機按 Ctrl+C，再執行一次。`.env` 只在啟動時讀一次，不重開不會生效
  3. 再執行分析，畫面的方法顯示 `fallback_rule_based`，並出現「AI 對照無法使用（原因），只有規則版 rule-baseline-v1 的判斷、沒有第二意見，請人工確認」的警告；稽核紀錄也看得到這次 fallback
- **展示「規則版也不可用」**：再把 `M3_RULES_PATH=` 填成不存在的檔案（例如 `not_exist.json`）並重開伺服器，系統會停止自動判斷、回 unknown。
- 展示完把兩行改回空白（`M3_MODEL_PATH=`、`M3_RULES_PATH=`），再重開伺服器。空值等於沒設定，會用 repo 裡的模型與規則門檻。
- 注意：如果終端機裡已經設定了同名的環境變數，它會優先於 `.env`。展示前後可以用 `echo $M3_MODEL_PATH`（Windows：`echo %M3_MODEL_PATH%`）確認是空的。
- **展示「低信心」與「資料品質」失敗**：在「資料品質反例」群組選對應的範例。

## Mac 驗收（docs/03 第 11 節）

```
python -m app.modules.fault_analysis.pipeline.mac_smoke
```

需要資料庫在跑；用 `_test` 資料庫，不會動到展示資料。連跑 10 次 Golden Case 完整流程（分析 → 查詢 → 覆核 → 頁面），
量啟動時間、模型載入、p50／p95、記憶體峰值，並檢查斷網需要的檔案與「頁面沒有用 CDN」；紀錄存到 `reports/mac_smoke/`。

## 限制

- 資料量小（validation 每個故障類別只有 3 個 case file、normal 只有 1 個），指標變動大；多數契約門檻在 validation 上未達標，詳見 `REPORT.md`。
- 只分析風機運轉中的 2 小時時窗；關機時段回 `unknown`。
- `fan_status`、`cooling_call` 由功率推算；`economizer_enabled` 資料中沒有，不使用。

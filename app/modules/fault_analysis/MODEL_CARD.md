# Model Card｜rtu-fault-rf-v1.0.0

> 教學型概念驗證（PoC）。資料來自美國勞倫斯柏克萊國家實驗室（LBNL）公開的 ORNL 實驗型 RTU 資料，
> 準確率只代表本專題測試條件，**未經真實現場驗證**，不可當成設備故障的確診或因果證明。

> **2026-10-07 起這個模型不是正式判斷**：locked test 上 AI macro-F1 0.365、規則版 0.423（REPORT 6.2），依 REPORT 6.1 第 5 條，
> 正式判斷改用規則版 `rule-baseline-v1`（信心是 null）。這個模型照常執行，結果放在回應的 `data.ai_comparison` 當第二意見；
> 兩者判斷不一樣或這個模型沒把握時，系統標「需要人工確認」（REPORT 6.3）。模型檔、校準、拒答門檻都沒有改。

## 用途

- 輸入一段 2 小時、風機運轉中的 RTU 感測時窗（canonical 欄位，見 `data_factory/releases/draft-v001/m3/column_mapping.yaml`）。
- 輸出四類之一：`normal`、`oa_damper_stuck`、`incorrect_economizer_setpoint`、`supply_air_temperature_sensor_bias`；證據不足時輸出 `unknown`。
- 供維運主管複核用。**不可**自動停機、改設備參數、派工或略過主管核准；M5 不得把 `unknown` 或低信心結果當確診。

## 版本與檔案

| 項目 | 值 |
|---|---|
| 模型版本 | `rtu-fault-rf-v1.0.0` |
| 演算法 | `RandomForestClassifier(n_estimators=300, class_weight="balanced", max_depth=None, min_samples_leaf=5, max_features="sqrt", random_state=20260928)` |
| 校準 | isotonic（在 validation 上擬合） |
| 規則 baseline／fallback | `rule-baseline-v1`（`artifacts/baseline_rules.json`） |
| 特徵 | `features-v2`（19 個物理特徵，見 `features.py`） |
| 品質規則 | `quality-v4`（`quality.py`；筆數、取樣間隔、時間跨度與訓練時窗一致：每分鐘一筆、2 小時、至少 114 筆） |
| 模型檔 | `artifacts/rf_model.pkl`（scikit-learn pickle，純 CPU，Mac ARM64 可載入；凍結的這個檔已用 `git add -f` 放進 repo，見下段） |
| sha256 | `11f251b7c1a42c04c2fdcf53a61c6f059bbeb88d8701b432dec72a6a04e07943`（Windows／Python 3.14／scikit-learn 1.8.0 訓練） |
| 完整訓練紀錄 | `artifacts/model_manifest.json` |

**凍結的模型檔直接放在 repo 裡**（組長 10/2 要求；repo 的 `.gitignore` 擋 `*.pkl`，只有這一個檔用 `git add -f` 加入）：
`artifacts/rf_model.pkl`，SHA-256 `11f251b7c1a42c04c2fdcf53a61c6f059bbeb88d8701b432dec72a6a04e07943`。locked test 用的就是這個檔，**跑 test 前不要執行訓練**（會覆蓋它）。
scikit-learn 1.8.0（constraints.txt 固定）的 pickle 是純 CPU 格式，Mac ARM64 可以直接載入；版本不同時程式會拒絕載入並改用規則版。

任何電腦也都可以照 README「從零重建」用固定 seed 重新訓練（同一環境重訓兩次 sha256 相同，已驗證）；
換作業系統或套件版本時 sha256 可能不同，那是另一個模型，不能拿來代替凍結的檔案跑正式分數。

- 模型檔記錄訓練時的 scikit-learn 版本；載入環境版本不同時**不使用模型**，自動退回規則版並寫 audit，
  避免 pickle 在不同版本下「載得進來但算出不同結果」。
- 推論固定單執行緒，確保同一輸入每次輸出完全相同（評估指標可重現）。

## 訓練資料

- 來源：LBNL FDD Data Sets — RTU 壓縮檔中的 `ORNL_RTU/`，共 52 個 case file（normal 4、各故障 16）。
- 切分：沿用 `data_factory` 的 `data_manifest.jsonl`，以整個 case file 為單位，約 60／20／20：train 29、validation 10、test 13。
- train：825 個時窗（2 小時，每 30 分鐘一個，只在 train 內重疊）；validation：118 個（不重疊）。
- 不使用 `Field RTU/`、`Simulated RTU/` 的資料（契約第 13 節）。

## 門檻怎麼決定

| 門檻 | 決定方式 | 用到的資料 |
|---|---|---|
| 超參數 | 18 組小網格，選 validation macro-F1 最高者 | train 訓練、validation 挑選 |
| 校準方法 | sigmoid／temperature／isotonic 三選一：selective accuracy ≥ 0.85 下 coverage 最大 | validation |
| 拒答門檻 | 最高機率 < **0.60** → `unknown`（同上規則） | validation |
| 不可觀測規則 | 傾向 normal／Economizer 但外氣整段高於切換點＋1.5°C、風門沒異常打開 → `unknown`（先定規則再評估一次，不調參） | 只用物理推理；切換點來自 train |
| 規則版門檻 | 網格搜尋 train macro-F1 最大 | 只有 train |
| Economizer 切換點 10°C | 正常檔中「風門打開比例」由 88% 降到 21% 的外氣溫度 | 只有 train |
| 品質規則 | 物理範圍；混合空氣容許 3°C、與訓練時窗一致（每分鐘一筆、跨度 ≤ 2 小時、至少 114 筆）、風門不可為 0–1 比例，都以真實時窗 0 誤擋確認 | train＋validation |

test 在開發期間完全沒有使用（`model_manifest.json` 的 `test_used: false`）。

## Validation 表現（詳見 REPORT.md）

macro-F1 0.567、macro PR-AUC 0.644、ECE：validation 0.088（校準器看過同一份資料，偏樂觀）、39 檔分組交叉驗證 0.264（較實際，超過門檻 0.20）；
兩道拒答後 coverage 20.3%、selective accuracy 100%（只有信心門檻時為 35.6%／92.9%）。
**多數契約門檻在 validation 上沒有達到**；規則版 macro-F1 0.405。

## Locked test 表現（正式分數，詳見 REPORT 6.2）

2026-10-07 由組長在 Mac 用凍結的模型檔（SHA-256 同上）跑過唯一一次，之後不再跑。test 13 個檔、97 個時窗。

| 指標 | 契約門檻 | 這個模型 | 規則版 |
|---|---:|---:|---:|
| 四類 macro-F1 | ≥ 0.70 | 0.365 | 0.423 |
| macro PR-AUC | ≥ 0.75 | 0.445 | － |
| ECE | ≤ 0.20 | 0.247 | － |
| 三類故障 recall（風門卡住／Economizer／感測偏移） | 各 ≥ 0.60 | 0.259／0.036／0.571 | 0.481／0.250／0.893 |

- **這個模型和規則版都沒有達到契約門檻**；**驗收處置**由組長 10/7 核定「不改門檻、照實報告」。
- 依 REPORT 6.1 第 2 條，規則版 macro-F1 較高，正式判斷改用規則版，這個模型改當第二意見（本文件開頭）。
- Economizer recall 只有 0.036：校準在 test 上把 58 個 Economizer 時窗改成 normal（REPORT 6.2「照實記錄的觀察」、第 4 節第 6 點）。

## 為什麼選 Random Forest（三種模型比較）

組長要求比較 Random Forest、LightGBM、XGBoost（契約 docs/03 第 6 節）。規則在比較之前就先定好，寫在
REPORT.md 附錄 A，不因結果修改：三種模型各自 18 組超參數網格，只用 train 訓練、
只用 validation 挑超參數，完全不讀 test；比較指標是各自最佳超參數在 validation 上的**未校準** macro-F1；
只有比 Random Forest 高 0.03 以上才換。

| | Random Forest（採用） | LightGBM | XGBoost |
|---|---:|---:|---:|
| 未校準 validation macro-F1（比較指標） | 0.4730 | 0.4742 | 0.4750 |

LightGBM 領先 0.0012、XGBoost 領先 0.0020，都遠低於 0.03 的門檻，依規則維持 Random Forest。
在 validation 只有 118 個時窗、10 個 case file 的情況下，這種差距很可能只是抽樣運氣，不足以支持換模型。
完整比較（含校準後全部指標、超參數搜尋）見 `reports/validation/model_comparison.json` 與 REPORT.md
「三種模型比較（validation）」；重跑：`python -m app.modules.fault_analysis.pipeline.compare_models`
（需要先 `pip install -r app/modules/fault_analysis/requirements-compare.txt`，只有做這個比較才需要，不影響部署的 API）。

## 判斷依據（evidence）

用 tree path decomposition（逐節點貢獻）：bias＋各特徵貢獻＝Random Forest 輸出的機率，有測試驗證相加一致。
回應中列出最多 3 項支持、2 項反對的特徵。它們只是「模型判斷依據」，**不是故障的因果證明**。
**依據解釋的是校準前的 Random Forest**（組長 10/5 審查 PR #27）：貢獻相加等於校準前模型對該類別的機率，
不是畫面上校準後的信心；isotonic 校準沒有逐特徵相加的分解，所以採「明確標示＋揭露限制」：
- 依據一律針對 AI 輸出的類別；`data.ai_comparison.explanation` 寫明解釋的是哪個模型、校準前／後機率、校準前最傾向的類別與限制（10/7 以前在 `data.explanation`）；展示頁的「AI 對照的判斷依據」也寫明。
- 校準改變了類別（校準前最傾向 A、輸出 B）時，依據和 AI 的類別對不上 → 頁面在 AI 對照區顯示警告；AI 的類別與信心不變。
- validation：118 個時窗有 91 個被校準改變類別，全部被拒答；有輸出類別的 24 個都一致（校準器用 validation 學的，偏樂觀）。詳見 REPORT 第 3 節。

## 已知限制

1. **normal 太少**：train 只有 2 個 normal 檔（春、冬），validation 只有 1 個（秋）；季節與類別高度混淆。
2. **Economizer 設定異常只在外氣落在正確與故障設定值之間時可觀測**（train＋validation 84 個時窗約 9 個），其他時段本質上無法與正常區分，recall 很低。
3. **風門卡在 10%** 與正常最小開度相同，只有在冷天才能區分。
4. 送風溫度偏移 ±2°C（依 LBNL 文件；先前誤寫 °F）在 2 小時時窗內看不出穩定的偏移。
5. `fan_status`、`cooling_call` 是由功率推算（已在 column_mapping 揭露）；`economizer_enabled` 無來源，不使用。
6. 時間戳假設為美國東部當地時間（ORNL 位於田納西州，每天 07:00 開機）；畫面轉為 Asia/Taipei 顯示。
7. 人工覆核不回灌模型；要更新模型必須走新的版本化訓練。
8. **沒有冷卻資料時的降級判斷（`method=rule_based_degraded`）是看過正式測試（locked test）之後才加的，沒有經過正式測試**：
   只判 R1、R3，R2 標未檢查，都沒中回 unknown（不判正常），不跑隨機森林，不用常數補值，一律低信心、需要人工確認。
   正式測試沒有重跑，正式分數 0.423 不變，也不能代表這條路的效果。詳見 REPORT 第 8 節。
9. **R1 的最小開度寫死 10%**（`MIN_POSITION_PCT`，來自 LBNL 文件），換一棟大樓可能誤判。降級判斷沒有 R2 和 AI 對照，這個風險更需要人工確認。
   Building 59 上，判成 R1 的段有 31.6% 停在 28%，幾乎都在 2018 年，看起來當時的最小開度不是 10%；這是資料上的現象，算不出誤判幾段。詳見 REPORT 第 10 節。
10. **感測資料入口（`POST /cases/{case_id}/fault-analyses/from-telemetry`）只換資料來源**，判斷方式不變；匯入的資料如果來自別的大樓，正式分數不能代表它的表現。`is_demo=true` 的展示資料不能當準確度，也不放進訓練或評估。詳見 REPORT 第 9 節。
11. **Building 59 離線統計不是準確度**：這棟大樓沒有標準答案，52,608 段只統計判成什麼（unknown 86.0%、R1 5,226 段、R3 2,153 段），不能寫準確率，正式分數也不能代表它的表現。詳見 REPORT 第 10 節，出處在 [`reports/building59/`](reports/building59/README.md)。

# M3 RTU 故障分析｜評估報告

> **狀態：開發期報告，只含 validation。** 正式分數由組長用鎖定的 test 執行：
> `python -m app.modules.fault_analysis.pipeline.evaluate --split test --confirm-locked-test`，
> 跑完後把結果填進最下方「正式分數」一節。owner 開發期間沒有跑過 test。
>
> 教學型概念驗證（PoC）：資料來自 LBNL 公開的 ORNL 實驗型 RTU 資料，所有數字只代表本專題測試條件，
> 未經真實現場驗證，不代表任何品牌設備或實際場域的準確率。

- 模型：`rtu-fault-rf-v1.0.0`（Random Forest＋validation isotonic 校準），sha256 `11f251b7…07943`
- 規則版：`rule-baseline-v1`（門檻只用 train 決定）
- 品質規則：`quality-v4`；特徵：`features-v2`
  （quality-v4，10/1：組長審查 PR #22 時指出 v3 的「至少 30 筆、取樣間隔 5 分鐘以內」跟訓練時窗不一致，改成跟訓練時窗相同：每分鐘一筆、2 小時、至少 114 筆。這是為了對齊訓練時窗，不是依 14 個品質反例調整的。改完後模型檔、規則版門檻、所有 validation 分數都不變；validation 的 118 個真實時窗沒有被誤擋。）
- 重跑：`python -m app.modules.fault_analysis.pipeline.evaluate --split validation`（結果在 `reports/validation/`）

## 1. 資料與切分

| | case files | 2 小時時窗 | normal | 風門卡住 | Economizer 設定 | 送風感測偏移 |
|---|---:|---:|---:|---:|---:|---:|
| train（重疊時窗，每 30 分鐘一個） | 29 | 825 | 108 | 240 | 243 | 234 |
| validation（不重疊） | 10 | 118 | 55 | 21 | 21 | 21 |
| test（鎖定，未使用） | 13 | － | － | － | － | － |

- 切分沿用 `data_factory` 的 `data_manifest.jsonl`，以整個 case file 為單位，沒有任何隨機切分；`tests/test_split.py` 檢查三組沒有共用檔案或內容。
- 只分析風機運轉中的時窗（每天 07:00–22:00）。關機時段沒有回風／送風溫度，API 會回 `unknown`。
- Golden Case 時窗（`OA_damper_stuck_100_Spring_2021_20210406T1200`）來自 validation：Random Forest 沒有用它訓練，
  但 validation 參與了校準與門檻決定。
- validation 的 118 個運轉時窗中，品質檢查誤擋 **0** 個。

## 2. 契約第 8 節指標（validation）

| 指標 | 門檻 | AI（校準後） | 是否達標 |
|---|---:|---:|:---:|
| 四類 macro-F1 | ≥ 0.70 | **0.567** | ❌ |
| 四類 macro PR-AUC（one-vs-rest） | ≥ 0.75 | **0.644** | ❌ |
| 風門卡住 recall | ≥ 0.60 | 0.667 | ✅ |
| Economizer 設定 recall | ≥ 0.60 | **0.048** | ❌（主要原因見下：84 個時窗只有 2 個看得出來） |
| 送風感測偏移 recall | ≥ 0.60 | **0.476** | ❌ |
| 校準後 ECE | ≤ 0.20 | validation 0.088（偏樂觀）；39 檔交叉驗證 **0.264**（較實際） | ❌（以交叉驗證為準；見下） |
| 14 個資料品質／拒答案例阻擋率 | ≥ 80% | 100%（14/14；其中品質檢查直接擋下 13 個，1 個靠低信心拒答） | ✅ |
| 單次熱啟動推論 p95 | ≤ 5 秒 | 0.046 秒（Windows 開發機） | ✅（需 Mac 實測） |

⚠️ **ECE 不能只看 0.088**：契約規定用 validation 做校準與決定門檻，所以 0.088 是「用同一份資料校準又量」的結果，必然偏低，
不能單獨當成成績。用 train＋validation 39 個檔做分組交叉驗證（校準集與被評估的檔分開），ECE 是 **0.264**，比較接近實際，
超過門檻 0.20。正式的校準品質以 locked test 為準。（sigmoid 校準在交叉驗證可降到 0.211，仍高於 0.20，見第 3 節「校準方法比較」。）

**沒達門檻的主要原因：Economizer 設定錯誤在這份資料裡幾乎看不出來。** Economizer 設定錯誤只有在外氣溫度落在「故障設定值」
和「正確的 10°C」之間時，風門動作才會跟正常不同。只用外氣溫度和清冊裡的故障設定值判斷（不看模型結果；時窗內至少 15 分鐘落在兩個值之間），
train＋validation 的 **84 個 Economizer 時窗只有 2 個看得出來**，validation 的 21 個一個都沒有。
這是資料本身的限制，不是模型沒學好；門檻照契約不改。

## 3. 其他指標

### 每類 precision／recall／F1（AI，不拒答時）

| 類別 | precision | recall | F1 | 時窗數 |
|---|---:|---:|---:|---:|
| normal | 0.587 | 0.982 | 0.735 | 55 |
| oa_damper_stuck | 1.000 | 0.667 | 0.800 | 21 |
| incorrect_economizer_setpoint | 0.500 | 0.048 | 0.087 | 21 |
| supply_air_temperature_sensor_bias | 1.000 | 0.476 | 0.645 | 21 |
| **accuracy** | | | **0.669** | 118 |

### 混淆矩陣（列＝真實，欄＝預測；順序：normal、風門卡住、Economizer、感測偏移）

| | normal | 風門卡住 | Economizer | 感測偏移 |
|---|---:|---:|---:|---:|
| **AI** normal | 54 | 0 | 1 | 0 |
| 風門卡住 | 7 | 14 | 0 | 0 |
| Economizer | 20 | 0 | 1 | 0 |
| 感測偏移 | 11 | 0 | 0 | 10 |
| **規則版** normal | 13 | 0 | 14 | 28 |
| 風門卡住 | 0 | 14 | 0 | 7 |
| Economizer | 6 | 0 | 4 | 11 |
| 感測偏移 | 5 | 0 | 4 | 12 |

### 低信心拒答（coverage／selective accuracy）

拒答有兩道：

1. **信心門檻**（validation 決定）：最高機率 < 0.60 → `unknown`
2. **不可觀測規則**（物理規則，在看 validation 結果之前就先定好，只評估一次）：模型傾向 normal 或 Economizer，
   但整段時間外氣都高於切換點＋1.5°C、風門也沒異常打開 → 兩者在資料上無法區分 → `unknown`

| | 只有信心門檻 | 加上不可觀測規則（正式採用） |
|---|---:|---:|
| coverage | 35.6%（42/118） | **20.3%（24/118）** |
| selective accuracy | 92.9%（錯 3 個，都是 Economizer 被判成 normal） | **100%** |

- 代價：validation 的 55 個 normal 時窗全在溫暖時段，**全部改為拒答**（其中 15 個原本判對）。
  取捨理由：這些時段無法排除 Economizer 設定異常，說「正常」是過度宣稱；寧可交給人工確認。
- 最後做出判斷的 24 個：風門卡住 14、感測偏移 10，全對。
- 拒答的 94 個：normal 55、Economizer 21、感測偏移 11、風門卡住 7。

### 三種模型比較（validation）

組長要求比較 Random Forest、LightGBM、XGBoost（docs/03 第 6 節）。規則在跑任何 LightGBM／XGBoost 訓練、
看到任何結果之前就先定好，寫在 [`_m3_notes/09_三種模型比較的事先規則.md`](../../../_m3_notes/09_三種模型比較的事先規則.md)，
不因結果回頭修改：三種模型各自 18 組超參數網格（seed 20260928、單執行緒），只用 train 訓練、只用 validation
挑超參數，完全不讀 test；類別不平衡都用 balanced（Random Forest／LightGBM 用 `class_weight`，XGBoost 用
balanced sample weight）。挑超參數與比較模型都用**未校準**的 validation macro-F1（和原本挑 Random Forest
超參數同一個指標）；校準後的數字對每個模型都偏樂觀，不拿來選。**只有比 Random Forest 高 0.03 以上才換**；
若多個都達標，選最高的。

| | Random Forest（採用） | LightGBM | XGBoost |
|---|---:|---:|---:|
| 最佳超參數 | `max_depth=None, min_samples_leaf=5, max_features="sqrt"` | `num_leaves=7, min_child_samples=20, colsample_bytree=0.5` | `max_depth=6, min_child_weight=15, colsample_bytree=1.0` |
| **未校準 validation macro-F1（比較指標）** | **0.4730** | 0.4742（+0.0012） | 0.4750（+0.0020） |
| 校準方法 | isotonic | isotonic | isotonic |
| 校準後 macro-F1 | 0.5667 | 0.6169 | 0.6137 |
| 校準後 macro PR-AUC | 0.6438 | 0.6769 | 0.6886 |
| 校準後 ECE | 0.0876 | 0.2120 | 0.1521 |
| 風門卡住 recall | 0.667 | 0.667 | 0.667 |
| Economizer 設定 recall | 0.048 | 0.095 | 0.048 |
| 送風感測偏移 recall | 0.476 | 0.619 | 0.667 |
| coverage（兩道拒答後） | 20.3% | 5.9% | 24.6% |
| selective accuracy | 100% | 100% | 96.6% |

**決定：維持 Random Forest。** LightGBM、XGBoost 在比較指標上只領先 0.0012、0.0020，遠低於 0.03 的門檻；
validation 只有 118 個時窗、10 個 case file，這麼小的差距很可能只是抽樣運氣，依事先規則不換模型。

**誠實揭露（輸的指標也要寫）**：若只看**校準後**的數字，LightGBM 與 XGBoost 其實都比 Random Forest 好看——
macro-F1 高約 0.05、PR-AUC 高、送風感測偏移 recall 高不少（XGBoost 0.667 對 Random Forest 0.476）；
XGBoost 的 coverage 也比 Random Forest 高（24.6% 對 20.3%）。但校準是三個模型都各自在同一份 validation
上擬合的，本來就會讓每個模型的校準後數字偏樂觀，事先規則刻意不用這些數字選模型，只用選超參數當時同一套
（未校準）的 macro-F1，避免「校準器記住了這 118 個時窗」被誤認成模型本身比較好。ECE 反而是 Random Forest
最低（0.088 對 0.212、0.152），LightGBM／XGBoost 校準後的信心分數更不可靠；selective accuracy 上 XGBoost
略低於 100%（96.6%，兩個時窗拒答不夠、實際判錯）。整體來說三個模型在小樣本 validation 上互有領先，
沒有一個模型全面勝出，維持 Random Forest 是依事先規則、不是因為它每項指標都最好。

完整結果（含全部 18×3 組網格搜尋、三種校準方法候選）：
[`reports/validation/model_comparison.json`](reports/validation/model_comparison.json)；
重跑：`python -m app.modules.fault_analysis.pipeline.compare_models`（需要先
`pip install -r app/modules/fault_analysis/requirements-compare.txt`，只有做這個比較才需要，不影響部署的 API 與其他測試）；
已確認連跑兩次結果 byte-for-byte 相同。

### 額外訓練實驗（validation，2026-09-30）

組長說第 2 週 Gate 前可以試著改進，但要先寫好要試什麼、只用 train／validation、結果不管好壞都寫進報告。
跑之前先定好計畫與判讀規則，之後沒有修改：只有未校準 macro-F1 比現在的設定高 0.03 以上、超過「換 seed 的起伏」的 2 倍、
而且三種故障 recall 都沒有下降 0.05 以上，才算「值得考慮」。完全沒有讀 test。

共 30 次完整訓練並在 validation 評估，另外 90 次只用 train 的交叉驗證訓練。對照組就是現在的設定（未校準 macro-F1 0.473）。

| 組 | 試什麼 | 未校準 macro-F1（對照 0.473） | 看到什麼 |
|---|---|---|---|
| A | 同一設定換 10 個 seed | 平均 0.471，標準差 0.008 | 只換 seed 就會上下差約 0.01；差距小於約 0.016 都算運氣 |
| B | 類別權重 balanced／balanced_subsample／不加權 | 0.473／0.460／0.483 | 都在運氣範圍內；不加權時 Economizer recall 變成 0 |
| C | train 時窗間隔 15／30／60／120 分鐘 | 0.466／0.473／0.464／0.444 | 現在的 30 分鐘最好 |
| D | 樹的數量 100／300／600／1000 | 0.476／0.473／0.476／0.476 | 沒有差別 |
| E | 拿掉一組特徵：風門類／溫差類／Economizer 類 | 0.416／0.441／0.476 | 拿掉風門類掉最多；拿掉溫差類時感測偏移 recall 從 0.48 掉到 0.10 |
| F | 只用 train 做依 case file 分組的 5 折交叉驗證挑超參數 | 挑到 max_depth=4、min_samples_leaf=1、max_features=0.5，validation 0.446 | 挑到的組合不同但 validation 較差；5 折之間標準差 0.11，資料太少、評分不穩 |
| G | 拒答目標 selective accuracy 0.80／0.85／0.90／0.95（不重新訓練） | － | coverage 17.8%／20.3%／20.3%／20.3%，selective accuracy 都是 100% |

**結論：沒有任何設定符合「值得考慮」，維持現在的設定。**分數卡在 0.47 左右不是參數沒調好：
換 seed、權重、時窗、樹的數量都只在運氣範圍內變動；真正影響大的是特徵本身（風門、溫差特徵拿掉就明顯變差），
瓶頸是資料（normal 只有 4 個檔、Economizer 故障大多數時段看不出來）。
另外要注意：這一輪總共在 validation 上比較了 30 次，比較越多次，validation 分數越偏樂觀，所以只用來確認「沒有更好的設定」，不拿來挑新的模型。

每一次訓練的參數與結果：[`reports/validation/extra_experiments.jsonl`](reports/validation/extra_experiments.jsonl)
（同一支實驗程式連跑兩次，結果完全相同）。

### 第二輪改進實驗：39 個檔的分組交叉驗證（2026-10-01）

照組長 10/1 的建議與確認過的計畫：把 train＋validation 的 39 個檔（normal 3、三種故障各 12）做分組交叉驗證，
同一個檔不拆開；3 折（每折剛好 1 個 normal 檔、每種故障各 4 個檔），換 5 種切法，共 15 折。完全沒有讀 test。
換設定的條件事先定好：平均未校準 macro-F1 比對照組高 0.03 以上、高出幅度大於對照組標準差的一半、三種故障 recall 沒有下降 0.05 以上、ECE ≤ 0.20。
（這裡的交叉驗證只用來選設定；正式模型仍只用 train 訓練、用 validation 校準和定拒答門檻。）

| 設定 | 15 折平均未校準 macro-F1 | 跟對照組比 | 未校準 recall：風門卡住／Economizer／感測偏移 | 校準後 ECE |
|---|---|---|---|---|
| 對照組（現在的設定） | 0.554 ± 0.079 | － | 0.788／0.564／0.620 | 0.264 |
| H：normal 權重 ×2 | 0.538 | −0.016 | 0.755／0.519／0.573 | 0.269 |
| H：normal 權重 ×3 | 0.533 | −0.021 | 0.745／0.505／0.561 | 0.254 |
| H：normal 權重 ×5 | 0.529 | −0.025 | 0.738／0.500／0.546 | 0.240 |
| I：新的物理特徵（features-v3 候選，23＋7 個） | 0.557 | +0.003 | 0.779／0.567／0.615 | 0.235 |
| K：LightGBM | 0.562 | +0.008 | 0.810／0.586／0.612 | 0.227 |
| K：XGBoost | 0.499 | −0.055 | 0.743／0.531／0.575 | 0.222 |

- H 和 I 沒有同時改善，所以依計畫不做兩者的組合（J）。共比較 6 種設定、105 次交叉驗證評估。
- **結論：沒有設定符合換的條件，維持現在的設定。**最好的是 LightGBM（+0.008），遠低於 0.03，也小於切法造成的起伏。
- **照實說明 ECE**：交叉驗證下對照組的 ECE 是 0.264，超過契約的 0.20；上面第 2 節 validation 的 0.088 是用同一份 validation 校準後再量的，偏樂觀。
  正式的 test 上 ECE 有可能不到門檻。
- 注意：未校準的模型很容易把正常判成故障（交叉驗證中 415 個正常時窗有 337 個被判成故障），所以未校準的 recall 看起來偏高，
  不代表真的分得出來；正式判斷一定要經過校準和拒答門檻。

**Economizer 為什麼抓不到：「看得出來的時段」**（說明用，不是正式分數）。
Economizer 設定錯誤只有在外氣溫度落在「故障設定值」和「正確的 10°C」之間時，動作才會跟正常不同。
只用外氣溫度和清冊裡的故障設定值判斷（時窗內至少 15 分鐘落在兩個值之間），**39 個檔的 84 個 Economizer 時窗裡只有 2 個看得出來**
（都在 train）；validation 的 21 個 Economizer 時窗一個都沒有。也就是說，這份資料裡 Economizer 故障絕大多數時段在物理上跟正常一樣，
recall 低主要是資料本身看不出來，不是模型沒學好。

每一折的結果：[`reports/validation/round2_experiments.jsonl`](reports/validation/round2_experiments.jsonl)（同一支實驗程式連跑兩次結果相同）。

**校準方法比較（組長 10/1 追加，看過第二輪結果之後才加的）。**交叉驗證的 ECE 0.264 超過門檻，組長認為 isotonic 在資料少時容易過度擬合，
建議比較 sigmoid（Platt）。判斷標準在跑之前先寫好：交叉驗證 ECE 降到 0.20 以下、校準後 macro-F1 沒有變差（差 0.01 以內視為沒變）、
三種故障 recall 都沒有下降 0.05 以上，才改用 sigmoid。同一套 15 折，完全沒有讀 test。

| 校準方法（15 折平均） | ECE | 校準後 macro-F1 | recall：風門卡住／Economizer／感測偏移 | 有加「看不出來就不判斷」時的 coverage／selective accuracy |
|---|---|---|---|---|
| 固定 isotonic | 0.272 | 0.387 | 0.686／0.395／0.415 | 30.8%／69.1% |
| 固定 sigmoid | **0.211** | 0.399 | 0.707／0.481／0.450 | 20.8%／69.1% |
| 現在的做法（三種都試，照 train.py 的規則挑） | 0.264 | 0.398 | 0.698／0.452／0.408 | 33.2%／67.0% |

- **結論：維持現在的做法。**sigmoid 把 ECE 降到 0.211，macro-F1 和三種 recall 都沒有變差，但 ECE 仍高於 0.20，不符合換的條件。
- 照實說明：sigmoid 讓 ECE 改善了約 0.05，只差 0.011 就到門檻；代價是判斷的時段變少（coverage 33.2% → 20.8%）。
- 每一折的結果：[`reports/validation/calibration_compare.jsonl`](reports/validation/calibration_compare.jsonl)（連跑兩次結果相同）。

**不改變類別的校準（組長 10/1 追加，看過交叉驗證結果之後才加的）。**同一套 15 折裡，AI 校準前 0.554、系統實際輸出（校準後）0.398，
表示校準改變了判斷的類別（約 37.5% 的時窗類別被改掉）。所以試「類別照 Random Forest 原本的判斷，校準只用來算信心和決定拒答」。
判斷標準事先寫好：ECE 低於 0.20、macro-F1 不低於 0.524 且高於規則版 0.516、Golden Case 兩段結果正確。

| 15 折平均 | temperature 信心 | sigmoid 信心 | isotonic 信心 |
|---|---|---|---|
| macro-F1（三者類別相同） | 0.492 | 0.492 | 0.492 |
| ECE | 0.230 | 0.231 | 0.249 |
| 有加「看不出來就不判斷」時的 coverage／selective accuracy | 10.5%／90.3% | 21.7%／84.9% | 30.0%／71.6% |

- **結論：不符合，維持現在的做法。**ECE 0.230 沒有低於 0.20；macro-F1 0.492 低於 0.524，也低於規則版 0.516；
  temperature 版在正式式驗證時 Golden Case 主案例也被拒答（溫度參數在部分校準集上頂到上限，信心被壓到約 0.25）。
- 照實說明：這裡的類別來自只用約 2/3 訓練檔的內層模型，所以 macro-F1 比第二輪「校準前 0.554」低；兩個原因（訓練檔變少、校準改類別）沒有另外拆開。
- 每一折的結果：[`reports/validation/class_preserving_calibration.jsonl`](reports/validation/class_preserving_calibration.jsonl)（連跑兩次結果相同）。

### 與規則版比較

**先講結論（照實）：在同一套 15 折交叉驗證裡，系統實際輸出的 AI 判斷沒有贏過規則版。**
正式系統輸出的類別，是取**校準後**機率最高的類別（`service.py`），所以要拿這個跟規則版比。

| 39 檔分組交叉驗證（15 折平均） | 規則版 | AI 系統實際輸出（校準後） | AI 校準前（參考，系統不是這樣輸出） |
|---|---:|---:|---:|
| macro-F1 | **0.516** ± 0.047 | 0.398 ± 0.108 | 0.554 ± 0.079 |
| accuracy | 0.520 | 0.433 | 0.553 |
| 風門卡住／Economizer／感測偏移 recall | 0.833／0.279／0.635 | 0.698／0.452／0.408 | 0.788／0.564／0.620 |
| 誤報（415 段正常被判成故障） | 290 | 352 | 337 |
| 漏報（1250 段故障被判成正常） | 215 | 372 | 249 |

- 15 折裡 AI 系統輸出只贏規則版 3 折、輸 12 折。規則版的門檻只用每一折的訓練檔決定。
- 公平性說明：交叉驗證裡 AI 的校準需要另外留一份校準集，所以 AI 模型只用了約 2/3 的訓練檔，規則版用了全部；
  這對 AI 不利，但資料量無法把這個影響和「校準本身讓分類變差」分開。
- 校準前的 AI（0.554）比規則版好，校準後掉到 0.398，表示**是校準改變了判斷的類別**；「類別照原本、校準只算信心」也試過，一樣沒有達到標準（見第 3 節「不改變類別的校準」）。
- 依契約第 8 節，正式判斷要用「經 test 驗證較穩定的方法」：模型、門檻、校準凍結後，由組長在 Mac 上用鎖定的 test 跑一次，
  比較規則事先寫好，跑完決定正式用哪個。
- 每一折的結果：[`reports/validation/rule_vs_ai_cv.jsonl`](reports/validation/rule_vs_ai_cv.jsonl)。

下面是只看 validation（10 個檔）的比較。AI 的 0.567 是用 validation 自己校準、再自己量的，偏樂觀，不能單獨當成 AI 贏的證據：

| | 規則版 | AI | 差異 |
|---|---:|---:|---:|
| macro-F1 | 0.405 | 0.567 | +0.162 |
| accuracy | 0.364 | 0.669 | +0.305 |
| 風門卡住 recall | 0.667 | 0.667 | 0 |
| Economizer recall | 0.190 | 0.048 | **−0.142** |
| 感測偏移 recall | 0.571 | 0.476 | **−0.095** |
| 誤報：55 段正常被判成故障 | 42（76%） | 1（2%） | −41 |
| 漏報：63 段故障被判成正常 | 11 | 38 | **+27** |

只看 validation 時 AI 數字較好，主要贏在 normal（規則版把 normal 大量誤判為感測偏移與 Economizer），誤報從 76% 降到 2%；
**代價是漏報變多**（故障被說成正常：11 → 38 段），這也是加上拒答機制的原因；
但在 Economizer 與感測偏移兩類的 recall，**規則版反而比 AI 高**。

### 圖表

- PR 曲線：[reports/validation/pr_curves.svg](reports/validation/pr_curves.svg)（各類 AP：normal 0.71、風門卡住 0.76、Economizer 0.32、感測偏移 0.79）
- 校準圖：[reports/validation/calibration.svg](reports/validation/calibration.svg)

## 4. 失敗案例與原因

1. **Economizer 設定異常幾乎抓不到（recall 0.05）**
   例：`Inc_Eco_SP_-2_Summer_2021_20210615T1000`、`…T1800`，真實為 Economizer 設定，模型以 64–66% 信心判為 normal 且沒有拒答。
   原因：設定值偏移只有在外氣溫度落在切換點（約 10°C）附近才會表現出來。validation 的 Economizer 時窗平均有 99% 的時間外氣 > 11.5°C（每個時窗至少 88%），
   此時正常與故障的風門都停在最小開度，**資料上本質無法區分**。只看信心門檻時仍有 3 個被有把握地判成 normal；
   加上「不可觀測規則」後，這些時窗都改為拒答（見第 3 節）。

2. **validation 的 normal 與 train 的 normal 分布不同**
   train 的 normal 只有 2 個檔（2021 春、2022 冬），validation 的 normal 是 2020 秋。沒校準前，Random Forest 把 55 個 normal 中的 50 個判成 Economizer
   （秋季正常日看起來像 train 裡秋季的故障日）。校準後 normal recall 變成 0.98，**但這是校準器直接在同一份 validation 上學到的**，換到 test 很可能不成立。
   例：`ERTU_Fall_2020_20200912T1600`，主要依據是「送風與混合空氣溫差 −8.1°C」（冷氣運轉中），模型傾向 Economizer，最後因信心 51% 拒答。

3. **風門卡在 10% 與正常最小開度無法區分**
   例：`OA_damper_stuck_010_Summer_2021_20210606T0800` 真實為風門卡住，模型傾向 normal（信心 58%，拒答）。
   正常運轉在外氣偏熱時風門本來就停在最小開度 10%，卡在 10% 只有在「該開卻沒開」的冷天才看得出來。風門卡住的 7 個漏判都來自這個檔。

4. **送風溫度偏移 −2°F（約 −1.1°C）太小**
   例：`SA_temp_bias_-2_Fall_2020_20201001T0800` 真實為感測偏移，模型傾向 normal（信心 53%，拒答）。
   偏移量小於冷氣循環造成的送風／混合空氣溫差變化，在 2 小時時窗內不明顯。

5. **品質檢查漏掉「只有外氣用華氏」**（14 個品質案例之一）
   風門關著時混合空氣溫度只跟回風有關，外氣單位錯誤在物理上看不出來。這個案例最後是靠模型低信心拒答擋下，不是品質檢查。
   另外誠實揭露：「混合空氣溫度須介於外氣與回風之間」這條品質規則，是看到這個案例通過品質檢查後才加入的；
   其容許值（3°C）只用 train＋validation 的真實時窗決定（0 個誤擋）。

   **加規則前後的阻擋率**（這 14 個案例 9/28 產生後就固定，之後不再修改，也不再依它們調整品質規則）：

   | | 整套系統擋下（含模型低信心拒答） | 其中由品質檢查直接擋下 |
   |---|---|---|
   | 加這條規則前（quality-v1） | 14/14 | 13/14（「只有外氣用華氏」通過品質檢查） |
   | 加這條規則後（quality-v3） | 14/14 | 13/14（這條規則對它只發出警告，仍靠低信心拒答擋下） |
   | 現在的 quality-v4（對齊訓練時窗） | 14/14 | 13/14（不變） |

   也就是說，這條規則沒有改變這 14 個案例的阻擋結果；它的作用是讓「混合空氣溫度不合理」的資料至少被標出警告。

## 5. 限制與建議

- **資料量是主要瓶頸**：全部只有 52 天（52 個 case file），normal 只有 4 天；每個故障類別在 validation 只有 3 個 case file，normal 只有 1 個；指標的變動很大。
- **Economizer 故障大多數時段看不出來**：84 個 Economizer 時窗只有 2 個落在看得出來的外氣溫度範圍（判斷方法見第 2 節），這是 Economizer recall 沒達門檻的主要原因。
- **AI 系統輸出沒有明顯贏過規則版，而且都沒到門檻**：同一套交叉驗證中規則版 0.516、AI 系統實際輸出 0.398（只看 validation 時 AI 0.567、規則版 0.405，但 0.567 偏樂觀）；契約門檻 0.70 未達，照實報告，門檻與切分都不改，也沒有看 test 調整。
- **季節混淆**：train 的 normal 都是冷天，故障多是暖天；已刻意不用絕對溫度當特徵，但冷氣運轉程度等仍與季節相關。
- 標籤是「整天」的實驗條件，但故障不一定在每個 2 小時時窗都表現出來；不可觀測的時窗應拒答。
- 若 test 結果也未達門檻，依契約第 8 節：核心工作不刪減，展示時以 test 驗證較穩定的方法為正式判斷，並如實呈現比較與失敗分析。

## 6. 正式分數（locked test，組長執行後填寫）

### 6.1 跑 test 之前就寫好的規則（2026-10-01 寫好，2026-10-02 跟著第 4 步的 PR 放上 GitHub）

**凍結的內容**（跑 test 之後都不能再改）：
- AI：Random Forest，模型檔 `artifacts/rf_model.pkl`，SHA-256 `11f251b7c1a42c04c2fdcf53a61c6f059bbeb88d8701b432dec72a6a04e07943`（凍結的檔案直接放在 repo 裡）；
  特徵 `features-v2`、品質規則 `quality-v4`、validation 校準（照 train.py 的規則挑，目前是 isotonic）、
  拒答門檻信心 0.60／margin 0、「看不出來就不判斷」規則。
- 規則版：`rule-baseline-v1`，`artifacts/baseline_rules.json`，SHA-256 `489e3b72a1363228aea7fdafaa5085df628bec2a7721480376be850aa937c2b4`。

**test 只跑一次**，由組長在 Mac 上執行（不要先跑訓練，訓練會覆蓋凍結的模型檔）：
`python -m app.modules.fault_analysis.pipeline.evaluate --split test --confirm-locked-test`。
它同時輸出 AI（系統實際輸出：校準後機率最高的類別）與規則版的全部指標；結果原樣填進下表。

**正式判斷用哪個方法**（契約第 8 節「經 test 驗證較穩定的方法」）：
1. 比較指標：test 上的四類 macro-F1（系統輸出的類別，不含拒答）。
2. macro-F1 比較高的當正式判斷，另一個當對照，兩者的全部指標都照實寫。
3. 兩者到小數點第 3 位都相同時，選規則版（不依賴校準、比較容易解釋）。
4. 跑完之後不改模型、特徵、品質規則、校準、拒答門檻、規則門檻；只設定「正式判斷用哪個方法」並更新文件。
5. 正式判斷若是規則版：系統以規則版的結果為正式標籤（信心為 null），AI 的判斷與機率保留在回應裡當對照；只切換既有的兩個方法，不重新訓練，程式改動另開 PR。

**凍結前試過、都沒有換的改進**（判斷標準都在試之前寫好，詳見第 3 節）：三種模型比較（高 0.03 以上才換）、
第一輪額外實驗、第二輪 39 檔交叉驗證（高 0.03 以上、超過標準差一半、recall 不降、ECE ≤ 0.20 才換）、
sigmoid 校準（ECE < 0.20、macro-F1 不變差、recall 不降才換）、不改變類別的校準
（ECE < 0.20、macro-F1 ≥ 0.524 且高於規則版 0.516、Golden 兩段正確才換）。

### 6.2 test 結果（組長執行後填寫）

| 指標 | 門檻 | AI | 規則版 |
|---|---:|---:|---:|
| 四類 macro-F1 | ≥ 0.70 | 待填 | 待填 |
| macro PR-AUC | ≥ 0.75 | 待填 | － |
| 三類故障 recall | 各 ≥ 0.60 | 待填 | 待填 |
| ECE | ≤ 0.20 | 待填 | － |
| 拒答案例阻擋率 | ≥ 80% | 待填 | － |
| 誤報（正常→故障） | － | 待填 | 待填 |
| 漏報（故障→正常） | － | 待填 | 待填 |
| coverage／selective accuracy | － | 待填 | － |
| Mac Golden Case p95 | ≤ 5 秒 | 待填 | － |

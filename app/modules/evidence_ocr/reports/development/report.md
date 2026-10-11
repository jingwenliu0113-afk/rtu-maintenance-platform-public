# M2 評估報告｜development

> **衝突修正前的結果；修正後尚未重新評估。** 這份是 2026-10-10 用 `…+regex-v2+thr-v3`（沒有 gate-v2）跑的。2026-10-11 回補警報衝突處理（gate-v2）後，組長指示這次不重跑，不能當成新版的成績。

- 時間：2026-10-10T11:57:54+00:00　平台：win32　Tesseract：tesseract-5.5.3.20260724
- 照片：70 張（每個方法跑同一批照片）
- 信心門檻：警報碼 0.0、讀值 0.85（thr-v3，由驗證組選出）
- 這是「本 PoC 測試結果」，不代表真實工廠的準確率（docs/02 第 9 節）。
- 契約門檻只看 holdout 的正式結果；development、validation 的數字只供開發參考。

## 契約第 9 節指標

| 指標 | 契約門檻 | baseline | 改良版 | 改良版（未套門檻） | 改良版達標 |
|---|---|---|---|---|---|
| 警報碼正確率 | ≥ 90% | 4.9%（2/41） | 36.6%（15/41） | 36.6%（15/41） | ❌ |
| CER（完整文字，主要） | ≤ 12% | 35.3%（1501/4249 字） | 13.1%（556/4249 字） | 13.1%（556/4249 字） | ❌ |
| 數值＋單位正確率 | ≥ 85% | 25.4%（42/165） | 6.1%（10/165） | 34.5%（57/165） | ❌ |
| 不可讀照片召回率 | ≥ 90% | 0.0%（0/15） | 100.0%（15/15） | 100.0%（15/15） | ✅ |
| 不可讀照片精確率 | ≥ 80% | — | 100.0%（15/15） | 100.0%（15/15） | ✅ |
| 高信心錯誤率 | ≤ 5% | 0.0%（0/70） | 0.0%（0/70） | 0.0%（0/70） | ✅ |
| CER（逐行，對照） | — | 22.9%（898/3919 字） | 12.0%（471/3919 字） | 12.0%（471/3919 字） | — |
| 有輸出的比例（警報碼） | — | 4.9%（2/41） | 36.6%（15/41） | 36.6%（15/41） | — |
| 有輸出的比例（讀值） | — | 52.1%（86/165） | 6.7%（11/165） | 64.2%（106/165） | — |
| 可讀照片被誤拒的比例 | — | 0.0%（0/55） | 0.0%（0/55） | 0.0%（0/55） | — |
| 單張處理時間 p95（毫秒） | ≤ 5000（Mac） | 2833 | 710 | 772 | ✅（非 Mac 僅供參考） |

- 正確率的分母是「應該有的值」全部，沒輸出也算沒答對；「有輸出的比例」看拒答了多少。
- 這份只有**模型原始結果**。人工覆核後的資料品質要從覆核紀錄另外算（docs/02 第 9 節），目前資料集沒有覆核紀錄。

## 改良版相對 baseline 的改善

- 警報碼正確率：相對 6.498、絕對 0.3171
- CER（完整文字）：相對 0.6295
- 規則（任一項相對改善 ≥ 10%，另一項不變差超過 2 個百分點）：✅ 通過

## 輸出了但錯的數量（安靜讀錯，最危險）

| | baseline | 改良版 | 改良版（未套門檻） |
|---|---|---|---|
| 警報碼輸出但錯 | 0 | 0 | 0 |
| 讀值輸出但錯 | 44 | 1 | 49 |
| 讀值沒輸出 | 79 | 154 | 59 |

## 品質判斷（答案 → 輸出）

| 組合 | baseline | 改良版 | 改良版（未套門檻） |
|---|---|---|---|
| needs_recapture → needs_recapture | 0 | 11 | 11 |
| needs_recapture → readable | 12 | 0 | 0 |
| needs_recapture → unrelated | 0 | 1 | 1 |
| readable → readable | 55 | 55 | 55 |
| unrelated → needs_recapture | 0 | 1 | 1 |
| unrelated → readable | 3 | 0 | 0 |
| unrelated → unrelated | 0 | 2 | 2 |

## 暖機（第一張，不算進 p95）

- baseline：{'image_id': 'M2-CLEAN-001', 'processing_ms': 214, 'wall_ms': 216}
- 改良版：{'image_id': 'M2-CLEAN-001', 'processing_ms': 389, 'wall_ms': 392}
- 改良版（未套門檻）：{'image_id': 'M2-CLEAN-001', 'processing_ms': 390, 'wall_ms': 392}

## 版本

- baseline：`baseline-raw+tesseract-5.5.3.20260724+regex-v2`
- 改良版：`improved+screen-v1+quality-v4+pre-v3+tesseract-5.5.3.20260724+psm6+regex-v2+thr-v3`
- 改良版（未套門檻）：`improved+screen-v1+quality-v4+pre-v3+tesseract-5.5.3.20260724+psm6+regex-v2+thr-none`

## 改良版的失敗案例

- **M2-CLEAN-002**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-004**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-006**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-008**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-010**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-012**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-014**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-016**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-018**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-020**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-022**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-024**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-026**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-028**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-030**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-032**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-034**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-036**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-038**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-040**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-PHONE-002**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-PHONE-006**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：讀值讀錯：RAT 22.0C
- **M2-PHONE-007**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E12）
- **M2-PHONE-008**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-PHONE-010**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-PHONE-014**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-PHONE-015**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E12）

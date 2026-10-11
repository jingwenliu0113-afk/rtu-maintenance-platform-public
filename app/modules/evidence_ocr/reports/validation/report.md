# M2 評估報告｜validation

> **衝突修正前的結果；修正後尚未重新評估。** 這份是 2026-10-10 用 `…+regex-v2+thr-v3`（沒有 gate-v2）跑的。2026-10-11 回補警報衝突處理（gate-v2）後，組長指示這次不重跑，不能當成新版的成績。

- 時間：2026-10-10T11:58:50+00:00　平台：win32　Tesseract：tesseract-5.5.3.20260724
- 照片：20 張（每個方法跑同一批照片）
- 信心門檻：警報碼 0.0、讀值 0.85（thr-v3，由驗證組選出）
- 這是「本 PoC 測試結果」，不代表真實工廠的準確率（docs/02 第 9 節）。
- 契約門檻只看 holdout 的正式結果；development、validation 的數字只供開發參考。

## 契約第 9 節指標

| 指標 | 契約門檻 | baseline | 改良版 | 改良版（未套門檻） | 改良版達標 |
|---|---|---|---|---|---|
| 警報碼正確率 | ≥ 90% | 0.0%（0/11） | 45.5%（5/11） | 45.5%（5/11） | ❌ |
| CER（完整文字，主要） | ≤ 12% | 41.3%（479/1159 字） | 16.9%（196/1159 字） | 16.9%（196/1159 字） | ❌ |
| 數值＋單位正確率 | ≥ 85% | 24.4%（11/45） | 4.4%（2/45） | 33.3%（15/45） | ❌ |
| 不可讀照片召回率 | ≥ 90% | 0.0%（0/5） | 100.0%（5/5） | 100.0%（5/5） | ✅ |
| 不可讀照片精確率 | ≥ 80% | — | 83.3%（5/6） | 83.3%（5/6） | ✅ |
| 高信心錯誤率 | ≤ 5% | 0.0%（0/20） | 0.0%（0/20） | 0.0%（0/20） | ✅ |
| CER（逐行，對照） | — | 24.8%（265/1069 字） | 16.0%（171/1069 字） | 16.0%（171/1069 字） | — |
| 有輸出的比例（警報碼） | — | 0.0%（0/11） | 45.5%（5/11） | 45.5%（5/11） | — |
| 有輸出的比例（讀值） | — | 46.7%（21/45） | 4.4%（2/45） | 64.4%（29/45） | — |
| 可讀照片被誤拒的比例 | — | 0.0%（0/15） | 6.7%（1/15） | 6.7%（1/15） | — |
| 單張處理時間 p95（毫秒） | ≤ 5000（Mac） | 2923 | 825 | 824 | ✅（非 Mac 僅供參考） |

- 正確率的分母是「應該有的值」全部，沒輸出也算沒答對；「有輸出的比例」看拒答了多少。
- 這份只有**模型原始結果**。人工覆核後的資料品質要從覆核紀錄另外算（docs/02 第 9 節），目前資料集沒有覆核紀錄。

## 改良版相對 baseline 的改善

- 警報碼正確率：相對 None、絕對 0.4545
- CER（完整文字）：相對 0.5909
- 規則（任一項相對改善 ≥ 10%，另一項不變差超過 2 個百分點）：✅ 通過

## 輸出了但錯的數量（安靜讀錯，最危險）

| | baseline | 改良版 | 改良版（未套門檻） |
|---|---|---|---|
| 警報碼輸出但錯 | 0 | 0 | 0 |
| 讀值輸出但錯 | 10 | 0 | 14 |
| 讀值沒輸出 | 24 | 43 | 16 |

## 品質判斷（答案 → 輸出）

| 組合 | baseline | 改良版 | 改良版（未套門檻） |
|---|---|---|---|
| needs_recapture → needs_recapture | 0 | 4 | 4 |
| needs_recapture → readable | 4 | 0 | 0 |
| readable → needs_recapture | 0 | 1 | 1 |
| readable → readable | 15 | 14 | 14 |
| unrelated → needs_recapture | 0 | 1 | 1 |
| unrelated → readable | 1 | 0 | 0 |

## 暖機（第一張，不算進 p95）

- baseline：{'image_id': 'M2-CLEAN-041', 'processing_ms': 220, 'wall_ms': 221}
- 改良版：{'image_id': 'M2-CLEAN-041', 'processing_ms': 396, 'wall_ms': 397}
- 改良版（未套門檻）：{'image_id': 'M2-CLEAN-041', 'processing_ms': 392, 'wall_ms': 393}

## 版本

- baseline：`baseline-raw+tesseract-5.5.3.20260724+regex-v2`
- 改良版：`improved+screen-v1+quality-v4+pre-v3+tesseract-5.5.3.20260724+psm6+regex-v2+thr-v3`
- 改良版（未套門檻）：`improved+screen-v1+quality-v4+pre-v3+tesseract-5.5.3.20260724+psm6+regex-v2+thr-none`

## 改良版的失敗案例

- **M2-CLEAN-042**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-044**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-046**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-CLEAN-048**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）
- **M2-CLEAN-050**（clean_generated，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E07）
- **M2-PHONE-017**（phone_recapture，答案 readable → 輸出 needs_recapture，信封 needs_review）：可讀照片被判成 needs_recapture（blur）
- **M2-PHONE-020**（phone_recapture，答案 readable → 輸出 readable，信封 needs_review）：警報碼沒輸出（答案 E23）

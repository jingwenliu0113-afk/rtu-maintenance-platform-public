# M2 評估報告｜holdout

- 時間：2026-10-13T03:17:54+00:00　平台：darwin　Tesseract：tesseract-5.5.3
- 照片：30 張（每個方法跑同一批照片）
- 信心門檻：警報碼 0.0、讀值 0.0（thr-v4，由驗證組選出）
- 這是「本 PoC 測試結果」，不代表真實工廠的準確率（docs/02 第 9 節）。
- 契約門檻只看 holdout 的正式結果；development、validation 的數字只供開發參考。
- 人工框選螢幕的成績另外列：「改良版（人工框選螢幕）」用標註的螢幕四個角代替自動找螢幕，模擬使用者手動框選（第 6 步）；用到了答案當輸入，不是模型原始成績，「改良版達標」只看自動找螢幕的改良版。
- 人工框選那一欄裡，標註的框被座標檢查擋下、改用自動找螢幕的照片：（沒有）。這些照片的結果是自動找螢幕的，不算人工框選成功。

## 契約第 9 節指標

| 指標 | 契約門檻 | baseline | 改良版 | 改良版（未套門檻） | 改良版（人工框選螢幕） | 改良版達標 |
|---|---|---|---|---|---|---|
| 警報碼正確率 | ≥ 90% | 0.0%（0/15） | 66.7%（10/15） | 66.7%（10/15） | 66.7%（10/15） | ❌ |
| CER（完整文字，主要） | ≤ 12% | 40.3%（630/1565 字） | 36.1%（565/1565 字） | 36.1%（565/1565 字） | 18.3%（286/1565 字） | ❌ |
| 數值＋單位正確率 | ≥ 85% | 18.3%（11/60） | 75.0%（45/60） | 75.0%（45/60） | 68.3%（41/60） | ❌ |
| 不可讀照片召回率 | ≥ 90% | 0.0%（0/10） | 100.0%（10/10） | 100.0%（10/10） | 100.0%（10/10） | ✅ |
| 不可讀照片精確率 | ≥ 80% | — | 66.7%（10/15） | 66.7%（10/15） | 76.9%（10/13） | ❌ |
| 高信心錯誤率 | ≤ 5% | 0.0%（0/30） | 0.0%（0/30） | 0.0%（0/30） | 3.3%（1/30） | ✅ |
| CER（Tesseract 原文，對照） | — | 40.3%（630/1565 字） | 40.6%（635/1565 字） | 40.6%（635/1565 字） | 21.1%（331/1565 字） | — |
| CER（逐行，對照） | — | 37.2%（537/1445 字） | 23.9%（345/1445 字） | 23.9%（345/1445 字） | 16.5%（238/1445 字） | — |
| 有輸出的比例（警報碼） | — | 0.0%（0/15） | 66.7%（10/15） | 66.7%（10/15） | 73.3%（11/15） | — |
| 有輸出的比例（讀值） | — | 40.0%（24/60） | 75.0%（45/60） | 75.0%（45/60） | 71.7%（43/60） | — |
| 可讀照片被誤拒的比例 | — | 0.0%（0/20） | 25.0%（5/20） | 25.0%（5/20） | 15.0%（3/20） | — |
| 單張處理時間 p95（毫秒） | ≤ 5000（Mac） | 708 | 775 | 787 | 401 | ✅（非 Mac 僅供參考） |

- 正確率的分母是「應該有的值」全部，沒輸出也算沒答對；「有輸出的比例」看拒答了多少。
- 這份只有**模型原始結果**。人工覆核後的資料品質要從覆核紀錄另外算（docs/02 第 9 節），目前資料集沒有覆核紀錄。

## 改良版相對 baseline 的改善

- 警報碼正確率：相對 None、絕對 0.6667
- CER（完整文字）：相對 0.1033
- 規則（任一項相對改善 ≥ 10%，另一項不變差超過 2 個百分點）：✅ 通過

## 輸出了但錯的數量（安靜讀錯，最危險）

| | baseline | 改良版 | 改良版（未套門檻） | 改良版（人工框選螢幕） |
|---|---|---|---|---|
| 警報碼輸出但錯 | 0 | 0 | 0 | 1 |
| 讀值輸出但錯 | 13 | 0 | 0 | 2 |
| 讀值沒輸出 | 36 | 15 | 15 | 17 |

## 品質判斷（答案 → 輸出）

| 組合 | baseline | 改良版 | 改良版（未套門檻） | 改良版（人工框選螢幕） |
|---|---|---|---|---|
| needs_recapture → needs_recapture | 0 | 7 | 7 | 8 |
| needs_recapture → readable | 8 | 0 | 0 | 0 |
| needs_recapture → unrelated | 0 | 1 | 1 | 0 |
| readable → needs_recapture | 0 | 4 | 4 | 3 |
| readable → readable | 20 | 15 | 15 | 17 |
| readable → unrelated | 0 | 1 | 1 | 0 |
| unrelated → needs_recapture | 0 | 2 | 2 | 2 |
| unrelated → readable | 2 | 0 | 0 | 0 |

## 暖機（第一張，不算進 p95）

- baseline：{'image_id': 'M2-CLEAN-051', 'processing_ms': 132, 'wall_ms': 137}
- 改良版：{'image_id': 'M2-CLEAN-051', 'processing_ms': 358, 'wall_ms': 359}
- 改良版（未套門檻）：{'image_id': 'M2-CLEAN-051', 'processing_ms': 363, 'wall_ms': 364}
- 改良版（人工框選螢幕）：{'image_id': 'M2-CLEAN-051', 'processing_ms': 242, 'wall_ms': 244}

## 版本

- baseline：`baseline-raw+tesseract-5.5.3+text-v1+regex-v2`
- 改良版：`improved+screen-v2+quality-v4+pre-v4+tesseract-5.5.3+psm6+dotmatrix-v4+text-v1+regex-v2+gate-v2+thr-v4`
- 改良版（未套門檻）：`improved+screen-v2+quality-v4+pre-v4+tesseract-5.5.3+psm6+dotmatrix-v4+text-v1+regex-v2+gate-v2+thr-none`
- 改良版（人工框選螢幕）：`improved+screen-manual+quality-v4+pre-v4+tesseract-5.5.3+psm6+dotmatrix-v4+text-v1+regex-v2+gate-v2+thr-v4`

## 改良版的失敗案例

- **M2-PHONE-023**（phone_recapture，答案 readable → 輸出 needs_recapture，信封 needs_review）：可讀照片被判成 needs_recapture（cropped）
- **M2-PHONE-024**（phone_recapture，答案 readable → 輸出 needs_recapture，信封 needs_review）：可讀照片被判成 needs_recapture（cropped,too_small）
- **M2-PHONE-027**（phone_recapture，答案 readable → 輸出 needs_recapture，信封 needs_review）：可讀照片被判成 needs_recapture（blur）
- **M2-PHONE-028**（phone_recapture，答案 readable → 輸出 needs_recapture，信封 needs_review）：可讀照片被判成 needs_recapture（blur）
- **M2-PHONE-030**（phone_recapture，答案 readable → 輸出 unrelated，信封 needs_review）：可讀照片被判成 unrelated（無細項）

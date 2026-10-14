# 誤擋修正：修前、修後逐張比較（只用 development）

- 日期：2026-10-13；組長 10/13 指示（正常手機照片被誤判要重拍或無關）。
- 修前：main `9a1be1b`（`quality-v4`、`pre-v4`、`gate-v2`）；修後：分支 `m2-false-reject-fix`（`quality-v5`、`pre-v5`、`gate-v3`）。
  兩邊信心門檻都是 `thr-v4`（舊管線選的，待用 validation 重新校準）。Windows、Tesseract 5.5.3。
- 照片：
  - development 正式資料集的手機照 15 張、負例 15 張（原圖）；
  - 補拍 11 張（`data_factory/regression/m2_false_reject/`，development 拍攝目標，不是正式考題）；
  - development 15 張可讀手機照的程式變化圖：貼邊裁切（螢幕外留 5%／2%／0%）、縮小（0.6／0.45／0.35 倍）、
    高斯模糊（σ 1／1.7 像素）、變暗（亮度 ×0.55）、縮到 0.6 倍放在雜訊背景上。變化圖只用來找問題，沒有加進資料集。
- **沒有讀 validation、holdout。** 讀對／讀錯只算有輸出的警報碼和讀值（沒輸出不算錯）。

## 彙總

| 照片組 | 正常照片判可讀（修前→修後） | 該擋的仍擋下 | 讀對的欄位 | 讀錯的欄位 |
|---|---|---|---|---|
| development | 15 → 15 / 15 | 15 → 15 / 15 | 51 → 51 | 2 → 2 |
| variant:edge0.05 | 14 → 14 / 15 | — | 45 → 44 | 3 → 1 |
| variant:edge0.02 | 13 → 14 / 15 | — | 40 → 42 | 2 → 2 |
| variant:edge0.0 | 13 → 13 / 15 | — | 45 → 45 | 1 → 1 |
| variant:far0.6 | 13 → 13 / 15 | — | 44 → 44 | 0 → 0 |
| variant:far0.45 | 10 → 10 / 15 | — | 28 → 28 | 0 → 0 |
| variant:far0.35 | 10 → 10 / 15 | — | 32 → 32 | 0 → 0 |
| variant:blur3 | 9 → 14 / 15 | — | 29 → 43 | 0 → 0 |
| variant:blur5 | 3 → 9 / 15 | — | 10 → 28 | 0 → 0 |
| variant:dark | 12 → 13 / 15 | — | 41 → 45 | 0 → 0 |
| variant:clutter0.6 | 13 → 13 / 15 | — | 44 → 44 | 0 → 0 |
| regression | 4 → 8 / 8 | 3 → 3 / 3 | 9 → 17 | 0 → 0 |

## 逐張（只列有變化的）

| 照片 | 變化 | 答案 | 修前 | 修後 | 讀對 | 讀錯 |
|---|---|---|---|---|---|---|
| M2-PHONE-002 | blur5 | readable | needs_recapture blur | readable blur | 0 → 4 | 0 → 0 |
| M2-PHONE-004 | blur5 | readable | needs_recapture blur | readable blur,skew | 0 → 4 | 0 → 0 |
| M2-PHONE-006 | blur3 | readable | needs_recapture blur | readable blur | 0 → 4 | 0 → 0 |
| M2-PHONE-007 | edge0.05 | readable | readable skew | readable skew | 1 → 0 | RAT,alarm_code → 0 |
| M2-PHONE-007 | edge0.02 | readable | readable skew | readable skew | 2 → 0 | 0 → 0 |
| M2-PHONE-007 | blur5 | readable | needs_recapture blur | readable blur,skew | 0 → 1 | 0 → 0 |
| M2-PHONE-008 | blur3 | readable | needs_recapture blur | readable blur,skew | 0 → 4 | 0 → 0 |
| M2-PHONE-009 | blur3 | readable | needs_recapture blur | readable blur,glare,skew | 0 → 1 | 0 → 0 |
| M2-PHONE-010 | dark | readable | needs_recapture  | readable skew | 0 → 4 | 0 → 0 |
| M2-PHONE-011 | blur5 | readable | needs_recapture blur | readable blur | 0 → 4 | 0 → 0 |
| M2-PHONE-012 | blur3 | readable | needs_recapture blur | readable blur,glare,skew | 0 → 3 | 0 → 0 |
| M2-PHONE-013 | blur5 | readable | needs_recapture blur | readable blur,skew | 0 → 1 | 0 → 0 |
| M2-PHONE-014 | edge0.02 | readable | needs_recapture blur | readable blur,skew | 0 → 4 | 0 → 0 |
| M2-PHONE-014 | blur5 | readable | needs_recapture blur | readable blur,skew | 0 → 4 | 0 → 0 |
| M2-PHONE-015 | blur3 | readable | needs_recapture blur | readable blur,skew | 0 → 2 | 0 → 0 |
| M2-REG-001 | orig | readable | needs_recapture blur | readable blur | 0 → 1 | 0 → 0 |
| M2-REG-002 | orig | readable | needs_recapture blur | readable blur | 0 → 0 | 0 → 0 |
| M2-REG-003 | orig | readable | needs_recapture blur | readable blur,glare | 0 → 1 | 0 → 0 |
| M2-REG-005 | orig | readable | readable skew | readable skew | 2 → 4 | 0 → 0 |
| M2-REG-008 | orig | readable | needs_recapture  | readable  | 0 → 4 | 0 → 0 |

## 補拍 11 張（全部）

| 照片 | 情況 | 修前 | 修後 | 讀對（修前→修後） | 讀錯 |
|---|---|---|---|---|---|
| M2-REG-001 | mild_shake | needs_recapture blur | readable blur | — → alarm_code | 0 |
| M2-REG-002 | mild_shake | needs_recapture blur | readable blur | — → — | 0 |
| M2-REG-003 | mild_shake | needs_recapture blur | readable blur,glare | — → RAT | 0 |
| M2-REG-004 | cluttered | readable skew | readable skew | OAD, RAT → OAD, RAT | 0 |
| M2-REG-005 | cluttered | readable skew | readable skew | SAT, RAT → SAT, OAD, RAT, alarm_code | 0 |
| M2-REG-006 | cluttered | readable skew | readable skew | SAT, OAD → SAT, OAD | 0 |
| M2-REG-007 | dim | readable  | readable  | SAT, OAD, RAT → SAT, OAD, RAT | 0 |
| M2-REG-008 | dim | needs_recapture  | readable  | — → SAT, OAD, RAT, alarm_code | 0 |
| M2-REG-009 | occluded_blur | needs_recapture screen_not_found | needs_recapture screen_not_found | — → — | 0 |
| M2-REG-010 | occluded_blur | needs_recapture blur | needs_recapture blur | — → — | 0 |
| M2-REG-011 | occluded_blur | needs_recapture blur | needs_recapture blur | — → — | 0 |

## 還沒解決的（照實記錄）

- **拍遠（字太小）沒有改善**：縮到 0.45／0.35 倍時字高不到 10 像素，照舊判 `too_small`。這個門檻沒有改：
  這兩組 15 張變化圖讀對的欄位只有 28、32 個（原圖 51 個），字小時本來就讀得少，要放寬得先有真的拍遠又讀得出來的照片。
- **雜訊背景、完全貼邊（0%）各有 2 張仍被擋**：找螢幕找錯或找不到（`screen_not_found`／`unrelated`）。
  這輪只修了「找到的框包到外框邊線就判裁切」；找螢幕本身的改善（例如用模型找螢幕四個角）要另外做。
- **輕微晃動的補拍照片不再要求重拍，但讀出的值很少**（3 張裡只有 IMG_7052 輸出了一個警報碼）：
  Tesseract 讀輕微晃動的點陣字常常讀錯，信心低的值被 `gate-v3` 攔下交給人工。要讀得更多是讀字引擎的問題。

# M2 預設改 PaddleOCR 後的正式 Mac 流程驗證（2026-10-17）

> 組長 2026-10-17 定案：M2 預設讀字引擎改 PaddleOCR，Tesseract 保留作故障備援（依據：第二次獨立驗收 `acceptance-v002-run1`，
> 見 `reports/acceptance_v002_run1/README.md`）。這份是**改預設之後「流程走不走得通」的實測**，不是準確率評分；
> 沒有重跑新批次驗收、沒有重新校準，原本的固定、封存與正式結果都保留。

## 環境

- 正式 Mac（Mac16,8）、Paddle 伺服器環境：Python 3.13.9、paddlepaddle 3.3.1、paddleocr 3.7.0、cv2 5.0.0、numpy 2.3.5、Tesseract 5.5.3；`pip check` 無衝突
- 程式：commit `01c9566`（本 PR 的預設改動）；**沒有設 `RTU_OCR_ENGINE`**（走預設）
- 資料庫：專用的新資料庫 `rtu_m2_paddle_default_20261017`，測試在它的 `_test` 裡跑（`REQUIRE_DATABASE=1`，連不上就算失敗、不會跳過）；沒有碰展示、審核、LINE 的資料庫
- 素材：Golden Case 面板圖（固定素材）、development 手機照與模糊負例、補拍照片（`data_factory/regression/m2_false_reject`）；沒有碰 validation、holdout、acceptance-v002
- 指令：`RTU_PADDLE_LIVE_TEST=1 REQUIRE_DATABASE=1 RTU_PADDLE_FLOW_EVIDENCE=… ../paddle-server-env/bin/python -m pytest tests/e2e/test_paddle_product_flow.py -v`
- 時間：2026-10-17 17:44:34～17:44:54，**10 passed**

## 結果（逐筆見 `product_flow.json`）

| 情境 | 照片 | 引擎 | 秒數 | 結果 |
|---|---|---|---:|---|
| 伺服器啟動（預設） | 暖機圖 | Paddle | 5.44（含載入兩個讀字器） | 健康檢查 `engine=paddle`、暖機 `ok`，引擎版本 `paddleocr-3.7.0+PP-OCRv6_small_det+PP-OCRv6_small_rec+scale0.45+wordbox+fieldfix-v1` |
| 上傳 → 辨識 → 覆核 → M5 | Golden 面板圖 `m2_panel_alarm_E23.png` | Paddle | 0.548 | 讀到 E23、SAT 13.9 C、OAD 100 %、RAT 20.2 C，跟 Golden 預期（連單位）一樣 → 確認 → M5 草稿 → `APPROVED` |
| 上傳 → 辨識 → 覆核 → M5 | M2-PHONE-006 | Paddle | 0.850 | 可讀、E07 → 確認 → `APPROVED` |
| 上傳 → 辨識 → 覆核 → M5 | M2-PHONE-002 | Paddle | 0.941 | 可讀、E07 → 確認 → `APPROVED` |
| 輕微晃動（補拍） | M2-REG-001 | Paddle | 0.923 | 可讀 |
| 模糊 → 要求重拍 | M2-NEG-001、M2-NEG-006、M2-REG-009 | Paddle | 0.530、0.155、1.639 | `needs_recapture`，不輸出警報碼和讀值 |
| 人工框選 → 重新辨識 → 覆核 → M5 | M2-PHONE-004 | Paddle（`screen-manual`） | 自動 0.920、框選 0.573 | 兩次辨識都留紀錄；框選後可讀、E23 → 確認 → `APPROVED` |
| Paddle 故障 → 降級 → 覆核 → M5 | M2-PHONE-006 | Tesseract `+fallback` | 1.465 | 辨識模型資料夾不存在（真的 Paddle 錯誤）→ 整張改走 Tesseract；辨識紀錄的 `engine_fallback` 記原本的 Paddle 版本和 `FileNotFoundError`；對照原圖修正 → `APPROVED` |

- 預設自動辨識的 `model_version` 跟 acceptance-v002 `METHOD_LOCK.json` 的 `improved_paddle` 完全一樣；人工框選的跟 `improved_paddle_manual` 一樣（沿用驗收過的模型、方法、門檻）。
- M5 用覆核後的照片值（`value_source=human_review`）產生建議（規則版）→ 草稿 → 主管核准，稽核鏈驗證通過。
- 降級原因只存在辨識紀錄（`ocr_results.data.run.details.engine_fallback`），API 回應不放；證據檔的 `engine_fallback_saved` 是從資料庫讀出來的。

## 限制

- 流程實測，不是準確率；照片是開發時看過的素材。正式成績看 `reports/acceptance_v002_run1/`（新的獨立照片）和 REPORT（閔暄整理）。
- 秒數只代表這台 Mac、這次執行；M5 用規則版建議（沒有開 Ollama），只驗證照片結果有正確接到 M5。

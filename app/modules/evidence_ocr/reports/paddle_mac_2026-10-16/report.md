# M2 PaddleOCR 在正式 Mac 的整合驗證（開發實測，2026-10-15～16）

> **這不是正式成績。** 照片全部是 development、程式變化圖和補拍照片（開發時看過、用來定設定的），
> 數字只說明「Mac 上裝得起來、跑得動、跟 Windows 結果一樣、產品流程走得通」。
> M2 的正式成績仍是 2026-10-13 holdout 的 Tesseract 版（`reports/holdout/`，四項未達標照實保留）；
> Paddle 要不要改成預設，等新的獨立照片驗收（組長確認方案後才拍、才跑）。validation、holdout 這次都沒有碰。

- 組長 10/15 選 Mac 用 paddlepaddle 3.3.1（3.4.0 只有 Linux／Windows 版）；10/16 決定以 Paddle 為目標，先處理安裝與暖機，驗證後再定案。
- 環境：Mac（Apple 晶片）、Python 3.13.9、`requirements-paddle-server.txt`（paddlepaddle 3.3.1、paddleocr 3.7.0、paddlex 3.7.2、numpy 2.3.5、PyYAML 6.0.2、cv2 5.0.0）、Tesseract 5.5.3。
- 程式：main `c919867` 加上本 PR 的啟動暖機（`paddle_engine.warm_up()`）。

## 一、安裝：一次裝好、可重現

| 檢查 | 結果 |
|---|---|
| 照 `requirements-paddle-server.txt` 開頭的指令從零建環境 | `pip check`：No broken requirements found（舊做法 paddlex 要 numpy<2.4、PyYAML 6.0.2，會失敗） |
| 再從零建一次 | `pip freeze` 逐行一樣 |
| cv2 | 5.0.0，二進位檔跟主程式 `.venv` 同一份（paddlex 要看到 opencv-contrib-python 4.10 才肯建立讀字器，所以兩個都裝、最後強制重裝 headless） |
| 只裝 opencv-contrib 4.10（cv2 變 4.10）的對照 | 86 組裡 3 組結果跟 Windows 不同（M2-PHONE-004 模糊 σ1、變暗，M2-PHONE-005 模糊 σ1.7）→ 不採用 |
| M3（numpy 2.4.4 → 2.3.5） | 同一個 `rf_model.pkl` 算 validation 118 筆：校準機率、森林機率、貢獻、預測類別逐位元一樣 |
| M4 | bge-m3 算 200 段手冊段落、bge-reranker-v2-m3 算 5 題 rerank：最大差 0.0、排序一樣 |
| 整套自動測試（Paddle 環境） | 2320 passed、17 skipped；唯一失敗的「版本要跟 constraints.txt 一樣」已改成 Paddle 環境對照本清單 |

## 二、兩個讀字器的暖機（冷啟動、暖機後分開記）

辨識用（`default_reader`，0.45 倍）和找不到螢幕時讀整張照片用（`whole_photo_reader`，0.5 倍）是兩份 PaddleOCR，
第一次讀字才載入模型。伺服器啟動時 `warm_up()` 用白底黑字三行的圖直接各讀兩次（不經過品質檢查：10/15 用空白圖被品質檢查擋下、沒跑到 Paddle），
兩個都要讀到字才算成功，結果印在終端機、`/api/v1/health` 的 `data.ocr` 也看得到。

| 情況 | 辨識用：冷啟動 → 暖機後 | 整張照片：冷啟動 → 暖機後 | 暖機後第一張真照片 |
|---|---|---|---|
| 10/15 第一版（空白圖，等於沒暖機） | — | — | **37.6 秒**（含載入模型）；第一次用字推螢幕框 4.5 秒 |
| 10/16 對照程式（`compare_mac.py`） | 1.37 → 0.13 秒 | 0.41 → 0.13 秒 | **0.85 秒** |
| 10/16 伺服器實際啟動（uvicorn） | 0.96 → 0.13 秒 | 0.39 → 0.12 秒 | 啟動到可以用共 7.4 秒 |
| 剛裝好的全新環境第一次載入（另一個試驗環境量的） | 程式載入約 20 秒＋讀字器 5.7 秒 → 0.12 秒 | 0.39 → 0.12 秒 | — |

- 兩個讀字器暖機時都讀到 7 個字（`UNIT RTU-02`／`SAT 12.4 C`／`ALARM E07`），找字、認字兩個模型都真的跑過。
- 「冷啟動」除了最後一列，都是同一台電腦不是第一次開程式（作業系統已快取模型檔）；電腦剛開機時會比較久，沒有權限清快取另外量。

## 三、86 組開發照片：Mac 跟閔暄 Windows 逐張比較

同 10/15 第一版：development 手機照＋負例 30、可讀 15 張的模糊 σ1／σ1.7／變暗 45、補拍 11，計分照閔暄實驗 E9b。

| | 閔暄 Windows（3.4.0） | 10/15 Mac 第一版（舊 paddle-env） | 10/16 Mac（Paddle 伺服器環境） |
|---|---|---|---|
| 讀對／讀錯 | 233／0 | 233／0 | 233／0 |
| 完整文字 CER | 3.5% | 3.5% | 3.5% |
| 逐張跟 Windows 一樣 | — | 86／86 | **86／86** |
| 可讀判可讀／負例擋下 | — | 65／68、18／18 | 65／68、18／18 |
| 暖機後 p50／p95／最慢 | p95 5.2 秒（validation 20 張） | 0.85／2.05／— 秒 | **0.89／1.86／4.37 秒**（契約門檻 p95 5 秒） |

逐張結果：`development_86_mac.json`（Windows：`development_86_windows.json`；程式：`compare_mac.py`）。

## 四、產品流程（真 Paddle、真 API、測試資料庫）

`tests/e2e/test_paddle_product_flow.py`（設 `RTU_PADDLE_LIVE_TEST=1` 才跑）8 項全過；原本 Golden 整條流程 6 項在 Paddle 模式也全過。逐張結果：`product_flow.json`。

| 情境 | 照片 | 結果 |
|---|---|---|
| 正常手機照 → 主管覆核 → M5 → 核准 | M2-PHONE-006、M2-PHONE-002 | 警報碼和三個讀值都跟標註一樣 → 主管「確認」→ M5 建議引用覆核後版本 → 草稿 → APPROVED |
| 輕微晃動（補拍） | M2-REG-001 | 判可讀、標 `blur`；OAD 沒輸出（拒答，不是讀錯），交覆核 |
| 模糊 | M2-NEG-001、M2-NEG-006、M2-REG-009 | 都要求重拍，不輸出警報碼和讀值 |
| 人工框選 → 覆核 → M5 | M2-PHONE-004 | 自動辨識漏 OAD；用標註的螢幕四角框選後三個讀值都對（兩次辨識都留紀錄）→ 確認 → APPROVED |
| Paddle 故障 → 退回 Tesseract | M2-PHONE-006 | 辨識模型資料夾不存在（真的 Paddle 錯誤）→ 整張改走 Tesseract（`+fallback`，紀錄存錯誤原因）；Tesseract 把 OAD 5 讀成 0 → 主管修正 → APPROVED |

## 五、限制（照實寫）

- 全部是開發照片，**不能當正式成績**，也不能拿已用過的 validation（用過 4 次）、holdout（10/13 正式跑過）重跑換分數。
- Windows 用 paddlepaddle 3.4.0、Mac 用 3.3.1；這 86 組結果一樣，其他照片沒有比較過。
- 兩個 OpenCV 套件並存是為了通過 paddlex 的安裝檢查；有人單獨重裝 opencv-contrib 會讓 cv2 變 4.10（`tests/common/test_dependencies.py` 會擋）。
- 故障退回後是 Tesseract 的準確率（正式 holdout 讀值正確率 75%），所以照片一定要經主管覆核才進 M5（現有規則就是這樣）。

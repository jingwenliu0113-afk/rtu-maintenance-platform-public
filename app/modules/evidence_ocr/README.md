# M2 設備畫面與警報碼 OCR

契約：`docs/02_設備畫面與警報碼OCR.md`

技師或報修者拍下 RTU 面板螢幕，系統檢查照片能不能用、找出螢幕、讀出警報碼和讀值（SAT、RAT、OAD），
再由人確認或修正。照片和結果存進共用資料庫，M3～M5 用 `evidence_id` 引用。

## 文件

| 文件 | 內容 |
|---|---|
| [REPORT.md](REPORT.md) | 評估報告：資料、指標、baseline 比較、信心門檻、失敗案例、限制 |
| [IMAGE_RULES.md](IMAGE_RULES.md) | 圖片安全與授權規則：收什麼圖、誰能看、怎麼存、EXIF、資料集來源與授權 |
| [CAPTURE.md](CAPTURE.md) | 資料集的拍攝說明：手機實拍、負例替換、iPad 核對流程 |

## 1. 安裝

照專案根目錄 `README.md` 做完這三段（指令都在那裡）：

1. 「第一次使用」：建立 `.venv`、`pip install -r requirements.txt`。
2. 「M2 本機 OCR」：另外安裝 **Tesseract 5.x**（含英文 `eng` 語言檔），pip 不會幫你裝。
   - Windows：照 Tesseract 官方安裝說明裝好，把安裝資料夾加進 `Path`，重開命令提示字元。
   - Mac：`brew install tesseract`（正式展示機是 5.5.3）。
   - 確認：`tesseract --version` 是 5.x，`tesseract --list-langs` 有 `eng`。
3. 「共用資料庫」：裝 Docker Desktop，複製 `.env.example` 成 `.env` 並改密碼。

**M2 一定要開資料庫**（第 8 步起照片資料只存在共用資料庫）。每次使用前：

```
docker compose up -d --wait
python -m app.common.db migrate
python -m app.common.db seed
```

`migrate` 會補上還沒做的資料表（M2 用的是 `001` 的 evidence、ocr_results，和 `008` 的 metadata、修訂版號、ocr_reviews）；
`seed` 放入展示用的案件，上傳頁才有案件可以選。

Windows 如果 `docker compose` 說 5432 被占用（`ports are not available`），通常是以前裝過 Windows 版 PostgreSQL。
用系統管理員身分執行 `net stop postgresql-x64-18`（版本號照你裝的），不用時改成手動啟動。

## 2. 啟動

```
fastapi dev app/main.py
```

先到上方的 Demo 帳號切換選一個帳號（報修者 `reporter_a`、主管 `supervisor_a`、技師 `technician_a`），再打開：

| 網址 | 誰用 | 做什麼 |
|---|---|---|
| http://127.0.0.1:8000/demo/evidence/guide | 所有人 | 拍照說明：怎麼拍才讀得出來 |
| http://127.0.0.1:8000/demo/evidence/upload | 報修者、主管、技師 | 選案件 → 上傳照片 → 辨識（技師上傳的是完工照片，只存不辨識） |
| http://127.0.0.1:8000/demo/evidence/review | 主管 | 覆核收件匣：待覆核的照片，逐格對照原圖確認、修正、駁回或要求重拍 |
| http://127.0.0.1:8000/demo/evidence | 能看照片的角色 | 照片列表、明細、原圖 |
| http://127.0.0.1:8000/docs | 開發 | API 文件（M2 的 5 個端點在「M2 設備畫面與警報碼 OCR」） |

API（docs/02 第 5.1 節）：

| 端點 | 做什麼 |
|---|---|
| `POST /api/v1/cases/{case_id}/evidence/images` | 上傳（JPEG／PNG／WebP、≤ 10 MB、短邊 ≥ 200 px），建立 `evidence_id`；可帶 `Idempotency-Key` 防重送 |
| `POST /api/v1/evidence/{evidence_id}/ocr` | 品質檢查、找螢幕、轉正、OCR、套信心門檻 |
| `GET /api/v1/evidence/{evidence_id}` | 原圖資訊、最新辨識結果、覆核狀態、`version` |
| `PATCH /api/v1/evidence/{evidence_id}/review` | 確認、修正、駁回、要求重拍（理由必填；可帶 `expected_version`、`Idempotency-Key`） |
| `GET /api/v1/cases/{case_id}/evidence` | 列出案件的照片，給 M3～M5 引用 |

## 3. 資料存在哪裡

| 東西 | 位置 |
|---|---|
| 原圖 | `runtime/evidence/<evidence_id>/original.*`（一個位元組都不改；`.gitignore` 排除，不上傳） |
| 照片資訊 | 共用資料庫 `evidence`：位置、SHA-256、上傳者；`metadata` 放檔名、大小、寬高、`asset_id`、`photo_kind`；`revision` 是修訂版號 |
| 辨識結果 | `ocr_results`：一次辨識一列，`data` 是模型原始結果，寫進去之後不改 |
| 人工覆核 | `ocr_reviews`：一次覆核一列，連到被覆核的那次辨識；只能新增，不能修改或刪除 |
| 給其他模組讀的有效值 | view `evidence_current`：只有確認或修正過的才有 `effective_result`；未覆核、駁回、要求重拍時是 null，`needs_human_review` 是 true |
| 稽核紀錄 | `audit_logs`（module `evidence_ocr`）：`evidence_upload`、`evidence_ocr`、`evidence_review_<決定>` |

程式：`evidence_store.py`（存原圖、讀資料、鎖住一張照片）、`evidence_db.py`（寫資料表和稽核紀錄）。
上傳先存原圖再寫資料庫，資料庫寫失敗就刪掉原圖、回 503（可以重試），拿到 `evidence_id` 時兩邊一定都在。

## 4. 辨識怎麼做（docs/02 第 7 節）

OCR 端點用改良版；baseline 保留給評估比較（`router.py` 的 `OCR_METHOD`）。

| 檔案 | 做什麼 |
|---|---|
| `baseline.py` | 第 3 步對照組：整張原圖直接 OCR，再用正規表示式抽警報碼和讀值 |
| `quality.py` | 品質檢查：空白、模糊、過曝、反光、傾斜、裁切、字太小、非設備畫面；不合格給重拍建議 |
| `screen.py` | 找螢幕：多層門檻＋Canny 邊緣找四邊形，挑「裡面最像一排排字」的；透視轉換、框映回原圖 |
| `preprocess.py` | 轉正、字高統一 40 像素、選灰階通道、必要時去雜訊、拉開對比 |
| `dot_matrix.py` | 讀值、單位、警報碼的字改用 5×7 點陣模板比對重新認（Tesseract 不認得這種字型） |
| `improved.py` | 串起整個流程，套信心門檻；讀不懂的代碼不猜，`alarm_code` 給 null 並標 needs_review |
| `improved_thresholds.json` | 信心門檻（`calibrate.py` 只用驗證組選出來的，要一起提交） |
| `calibrate.py` | 用驗證組選信心門檻 |
| `evaluation.py` | baseline、改良版、改良版（未套門檻）跑同一批照片，算契約第 9 節的指標 |
| `ocr_engine.py`、`parsing.py` | 呼叫 Tesseract；從文字抽出警報碼和讀值 |
| `review.py`、`access.py` | 覆核規則；誰能上傳、辨識、覆核、查看 |

評估（Windows 命令提示字元，專案根目錄、已啟用 `.venv`）：

```
python -m app.modules.evidence_ocr.improved data_factory\releases\draft-v001\m2\images\clean\m2_clean_001.png
python -m app.modules.evidence_ocr.calibrate
python -m app.modules.evidence_ocr.evaluation --split development
python -m app.modules.evidence_ocr.evaluation --split validation
```

- holdout 只在最後由組長正式評分時跑（`--split holdout --final-holdout`），跑過就不能再調任何規則或門檻。
- 逐張輸出存在 `runtime\m2_evaluation\`（只留自己電腦）；加 `--publish` 另存要提交的版本到 `reports\<split>\`。
- 文字欄位（docs/02 第 4.2 節）：`raw_text`／`tesseract_text` 是 Tesseract 原文；`recognized_text` 是點陣模板在同一個位置換字後的完整全文；
  每個重辨識的字記在 `text_rereads`。評估報兩種 CER：完整文字（`recognized_text`，主要）和 Tesseract 原文（對照），
  同一個正規化、同一份答案、同一組照片分母。

## 5. 測試

```
python -m pytest app/modules/evidence_ocr -q
```

- 會上傳、辨識、覆核、讀照片的測試要用資料庫（自動用名稱加 `_test` 的測試資料庫，不會動到展示資料）。
  **沒開資料庫時這些測試會跳過**；GitHub 自動檢查一定會跑，連不上就算失敗。
- 大部分測試把 Tesseract 換成假的，結果固定；真的 Tesseract 在 `test_ocr_engine.py` 另外測。
- 改了 API 的網址或格式，要執行 `python -m app.common.openapi` 更新 `docs/openapi.json` 一起提交（要組長核准）。

## 6. 限制

- 面板是點陣字型（0 寫成 Ø），Tesseract 單獨讀常把 Ø 讀成 8、% 讀成 x；讀值、單位、警報碼改用點陣模板重新認。
  點陣模板抄自資料產生器的字型定義，換廠牌、換字型要換 `dot_matrix.py` 的字型表。
- 照片太糊、反光、過曝、裁切、找不到螢幕時不輸出警報碼和讀值，只給重拍建議；系統不會用規則猜一個代碼。
- 辨識結果一律要人工確認或修正後，其他模組才會當成確定的值（`evidence_current.effective_result`）。
- 技師上傳的完工照片只存檔，不辨識、不進覆核收件匣。
- 第 8 步以前只存在 `record.json` 的舊照片不搬進資料庫，列表和頁面看不到（原圖還在 `runtime/evidence/`）。
- Golden Case 用的固定假照片（`evidence_id` `22222222-…`）還在，不在資料庫裡；等端到端測試改用真的上傳後再拿掉。
- 已結案、已拒絕的案件不能再上傳、辨識或覆核，舊紀錄照樣看得到。

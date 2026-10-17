# M2 設備畫面與警報碼 OCR

契約：`docs/02_設備畫面與警報碼OCR.md`

技師或報修者拍下 RTU 面板螢幕，系統檢查照片能不能用、找出螢幕、讀出警報碼和讀值（SAT、RAT、OAD），
再由人確認或修正。照片和結果存進共用資料庫，M3～M5 用 `evidence_id` 引用。

**使用者不用安裝任何東西**：OCR 是伺服器上的 API，Tesseract、PaddleOCR 和模型都只裝在伺服器。
技師、報修者、主管只要用手機或電腦的瀏覽器開網頁，拍照或選照片上傳即可。

```
手機／電腦瀏覽器 ──上傳照片──▶ 伺服器 API ──▶ OCR（Tesseract 或 PaddleOCR）──▶ 資料庫
                ◀──辨識結果──   POST /cases/{case_id}/evidence/images
                                POST /evidence/{evidence_id}/ocr
```

下面第 1 節和「讀字引擎」的安裝指令，都是**架伺服器的人**（開發者、部署者）在伺服器上做的，使用者不用做。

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
| `improved_thresholds.json` | Tesseract 的信心門檻（`calibrate.py` 只用驗證組選出來的，要一起提交） |
| `calibrate.py` | 用驗證組選信心門檻；`--engine` 選引擎（不帶＝Tesseract），各寫各的門檻檔 |
| `evaluation.py` | baseline、改良版、改良版（未套門檻）跑同一批照片，算契約第 9 節的指標；`--engine` 選改良版的引擎（不帶＝Tesseract） |
| `ocr_engine.py`、`parsing.py` | 呼叫 Tesseract；從文字抽出警報碼和讀值 |
| `paddle_engine.py`、`improved_thresholds_paddle.json` | 預設的讀字引擎 PaddleOCR（組長 2026-10-17 定案，見下方「讀字引擎」）和它的信心門檻 |
| `review.py`、`access.py` | 覆核規則；誰能上傳、辨識、覆核、查看 |

**模型和規則版本**（每次辨識都寫進回應和資料庫的 `model_version`，評估報告第一段有同一份）：

| 項目 | 版本 |
|---|---|
| 改良版（預設，PaddleOCR） | `improved+screen-v2+quality-v5p+pre-v5+paddleocr-3.7.0+PP-OCRv6_small_det+PP-OCRv6_small_rec+scale0.45+wordbox+fieldfix-v1+reread-none+text-v1+regex-v2+gate-v3+thr-e9b-1`；找不到螢幕、改用字推螢幕框時，找螢幕那一段是 `screen-text-v1`（REPORT 第 11 節）；跟 acceptance-v002 固定、驗收的版本一樣 |
| 改良版（Tesseract：`RTU_OCR_ENGINE=tesseract`，或 Paddle 出錯的備援） | `improved+screen-v2+quality-v5+pre-v5+tesseract-<版本>+psm6+dotmatrix-v4+text-v1+regex-v2+gate-v3+thr-v5`（quality-v5、pre-v5、gate-v3 是 10/13 誤擋修正，見 REPORT 第 10 節）；備援時引擎那一段多 `+fallback` |
| 改良版（人工框選螢幕） | 同上兩種，找螢幕那一段是 `screen-manual` |
| baseline | `baseline-raw+tesseract-<版本>+text-v1+regex-v2` |
| 信心門檻 | thr-v5：警報碼 0.00、讀值 0.00（`improved_thresholds.json`，只用 validation 選；10/14 誤擋修正後重選，數值跟 thr-v4 相同） |
| OCR 引擎 | Tesseract 5.x、英文 `eng`（開發機 Windows 5.5.3；正式 Mac 5.5.3，`brew pin`） |
| 資料表 | `db/migrations/001`（evidence、ocr_results）、`008`（metadata、revision、ocr_reviews、evidence_current） |

版本字串裡任何一段改了（換引擎版本、改規則、重選門檻），就代表結果可能不同，要重跑評估。

**讀字引擎（預設：PaddleOCR；組長 2026-10-17 定案，Tesseract 保留作故障備援）**：環境變數 `RTU_OCR_ENGINE`。
沒設（或設 `paddle`、其他值）就用 PaddleOCR；明確設 `tesseract` 才用 Tesseract（沒裝 Paddle 的電腦，跟以前完全一樣）。
定案依據：第二次獨立驗收 `acceptance-v002-run1` 五條切換條件全部成立、Paddle 改良版契約七項全達標（`reports/acceptance_v002_run1/README.md`）。
PaddleOCR 會一起換成為它定的設定：PP-OCRv6_small 找字＋認字、讀字前縮 0.45 倍、不做點陣模板重認、讀值名稱與單位的形近字修正、
讀字前直接擋的模糊門檻 0.40 → 0.30、門檻檔 `improved_thresholds_paddle.json`（thr-e9b-1）、自動找不到螢幕時用整張照片讀到的字推螢幕框。
Paddle **不在** `requirements.txt` 裡，要在**伺服器上**另外裝在獨立虛擬環境（使用者端不用裝；主程式的 `.venv` 不動）。
paddlex 3.7.2 要求 numpy<2.4、PyYAML 6.0.2，跟主程式的版本衝突，所以 Paddle 伺服器環境用另一份完整版本清單 `requirements-paddle-server.txt`
（只有 numpy 2.3.5、PyYAML 6.0.2 跟主程式不同；M3、M4 換版後結果逐位元一樣，見 `reports/paddle_mac_2026-10-16/report.md`）。

**Mac（正式展示機，2026-10-16 驗證）**，在專案根目錄：

```
/opt/homebrew/anaconda3/bin/python3.13 -m venv ../paddle-server-env
../paddle-server-env/bin/python -m pip install --no-deps -r requirements-paddle-server.txt
../paddle-server-env/bin/python -m pip install --no-deps --force-reinstall opencv-python-headless==5.0.0.93
../paddle-server-env/bin/python -m pip check
../paddle-server-env/bin/python -c "import cv2; print(cv2.__version__)"
../paddle-server-env/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- `pip check` 要顯示 `No broken requirements found.`，cv2 要是 `5.0.0`（第 3 行一定要做：paddlex 要看到 opencv-contrib-python 才肯建立讀字器，
  但實際要用主程式那一版 cv2；只用 contrib 的 4.10，86 組開發照片有 3 組結果會跟 Windows 不同）。
- Mac 用 paddlepaddle 3.3.1（3.4.0 沒有 Mac 版）；86 組開發照片結果跟閔暄 Windows（3.4.0）逐張一樣。
- **啟動暖機**：預設（沒設 `RTU_OCR_ENGINE`）就會在伺服器啟動時先把兩個讀字器（辨識用、找不到螢幕時讀整張照片用）各讀兩次，
  終端機印出「M2 Paddle 暖機結果」（冷啟動、暖機後秒數分開記），`/api/v1/health` 的 `data.ocr.warmup` 也看得到；
  `status` 不是 `ok` 時照片照樣能辨識（Paddle 出錯就退回 Tesseract），但要先查原因。

**Windows**（閔暄開發機）：

```
python -m venv paddle-env
paddle-env\Scripts\python.exe -m pip install paddlepaddle==3.4.0 paddleocr==3.7.0
paddle-env\Scripts\python.exe -m pip install -r requirements.txt
```

（預設就是 Paddle，不用設環境變數；只用 `.venv`、沒裝 Paddle 時在 `.env` 加 `RTU_OCR_ENGINE=tesseract`。）

（這個順序裝完 `pip check` 會報 numpy、PyYAML 不符；結果跟 Mac 一樣，但要乾淨環境請比照 Mac 用 `requirements-paddle-server.txt`，Windows 上還沒驗證過。）

第一次讀字會自動下載模型（PP-OCRv6_small_det、PP-OCRv6_small_rec）；要放在指定資料夾就設 `RTU_PADDLE_MODEL_DIR`。
Paddle 出任何錯，整張照片會從頭改走 Tesseract 的完整管線（點陣重辨識、Tesseract 的模糊門檻和信心門檻，版本字串跟 Tesseract 模式一樣、引擎那一段多 `+fallback`；錯誤記在紀錄的 `details.engine_fallback`）。`raw_text` 是 Paddle 原文，形近字修正只放進 `recognized_text`，改過的字記在 `text_rereads`（`method` 是 `fieldfix-v1`）。validation 比較見 REPORT 第 11 節。**Mac 開發實測**（2026-10-15～16，不是正式成績）：86 組開發照片讀對 233、讀錯 0、CER 3.5%，暖機後 p95 1.86 秒、第一張 0.85 秒；正常、模糊、人工框選、覆核到 M5、故障退回 Tesseract 的流程都走通（`reports/paddle_mac_2026-10-16/report.md`）。新的獨立照片驗收（acceptance-v002-run1）後，組長 2026-10-17 定案預設改 Paddle。改預設後在正式 Mac 走預設實測：上傳→辨識→覆核→M5、人工框選→重新辨識→覆核→M5、Paddle 故障降級都走通（`reports/paddle_default_mac_2026-10-17/report.md`）。

**第二次獨立驗收（acceptance-v002，組長 2026-10-16 定案；10/17 封存、正式批次 acceptance-v002-run1 跑完）**：新的 30 張照片（10 乾淨＋10 可讀手機照＋10 不可讀／無關），
Tesseract 改良版和 Paddle 改良版各跑一次，照事先寫好的五條規則決定要不要把 Paddle 改成預設：五條全部成立，組長 10/17 定案預設改 Paddle（結果見 `reports/acceptance_v002_run1/`；照片早於方法固定的偏差照實揭露）。方案與執行方式見 `ACCEPTANCE_V002.md`，
工具是 `acceptance.py`（固定方法 → 封存 → 只跑一次 → 報告），拍攝清單在 `data_factory/releases/acceptance-v002/m2/README.md`。

評估（Windows 命令提示字元，專案根目錄、已啟用 `.venv`）：

```
python -m app.modules.evidence_ocr.improved data_factory\releases\draft-v001\m2\images\clean\m2_clean_001.png
python -m app.modules.evidence_ocr.calibrate
python -m app.modules.evidence_ocr.evaluation --split development
python -m app.modules.evidence_ocr.evaluation --split validation
```

- **這兩支舊工具的讀字引擎只看 `--engine`，不看 `RTU_OCR_ENGINE`**：不帶就是 Tesseract（跟以前一樣，重現已提交的 Tesseract 報告和 `thr-v5`），
  產品預設改 Paddle 不會改變它們。要用 Paddle 加 `--engine paddle`（在 Paddle 伺服器環境跑）：`calibrate` 改寫 `improved_thresholds_paddle.json`、
  記 Paddle 模式的管線；`evaluation` 的改良版用 Paddle 和它的門檻，「Tesseract 原文 CER」寫「不適用」（Paddle 沒有 Tesseract 原文），
  結果只留本機、不能 `--publish`（已提交的 `reports\<split>\` 是 Tesseract 的報告）。
  選了 Paddle 卻有照片因 Paddle 出錯改走 Tesseract，兩支都會直接停下，不把 Tesseract 的結果當成 Paddle 的。
  第二次獨立驗收（`acceptance.py`）不受影響：每個方法自己切引擎。
- holdout 只在最後由組長正式評分時跑（`--split holdout --final-holdout`），跑過就不能再調任何規則或門檻。
  2026-10-13 組長已在正式 Mac 跑過首次正式評分，結果在 `REPORT.md` 第 9 節（彙總在 `reports/holdout/`）。
- 逐張輸出存在 `runtime\m2_evaluation\`（只留自己電腦）；加 `--publish` 另存要提交的版本到 `reports\<split>\`。
- 文字欄位（docs/02 第 4.2 節）：`raw_text`／`tesseract_text` 是 Tesseract 原文；`recognized_text` 是點陣模板在同一個位置換字後的完整全文；
  每個重辨識的字記在 `text_rereads`。評估報兩種 CER：完整文字（`recognized_text`，主要）和 Tesseract 原文（對照），
  同一個正規化、同一份答案、同一組照片分母（`--engine paddle` 時 Tesseract 原文那一項不適用）。

## 5. 測試

```
python -m pytest app/modules/evidence_ocr -q
```

- 會上傳、辨識、覆核、讀照片的測試要用資料庫（自動用名稱加 `_test` 的測試資料庫，不會動到展示資料）。
  **沒開資料庫時這些測試會跳過**；GitHub 自動檢查一定會跑，連不上就算失敗。
- 大部分測試把 Tesseract 換成假的，結果固定；真的 Tesseract 在 `test_ocr_engine.py` 另外測。
- 改了 API 的網址或格式，要執行 `python -m app.common.openapi` 更新 `docs/openapi.json` 一起提交（要組長核准）。

## 6. 常見錯誤

**環境**

| 看到什麼 | 原因 | 怎麼辦 |
|---|---|---|
| `failed to connect to the docker API … dockerDesktopLinuxEngine` | Docker Desktop 沒開 | 打開 Docker Desktop，等顯示 Engine running 再執行 |
| `ports are not available … 5432` | 5432 被其他程式占用（常見是 Windows 版 PostgreSQL） | 系統管理員執行 `net stop postgresql-x64-18`（版本號照你裝的） |
| `relation "cases" does not exist`、頁面 `INTERNAL_ERROR` | 在別的資料夾跑了 `docker compose up`，Docker 另開了一組**空的**資料庫（用資料夾名稱分組） | 在那個資料夾 `docker compose down`，回專案主資料夾 `docker compose up -d --wait` |
| 頁面或 API 回 `EVIDENCE_STORE_UNAVAILABLE`、`CASE_LOOKUP_UNAVAILABLE`（503） | 資料庫沒開或連不上 | 開資料庫，再重新整理 |
| `OCR_ENGINE_UNAVAILABLE`（503） | 找不到 Tesseract | 照「安裝」裝好並加進 PATH，`tesseract --version` 確認 |
| 上傳頁說「目前沒有可以選的案件」 | 報修者只看得到自己已經有照片的案件；正式流程是從 M1 報修頁的連結進來 | 從 M1 連結進來，或網址加 `?case_id=<案件編號>`；主管會看到最近的案件 |
| 改完程式畫面沒變 | 網站是從另一個資料夾（另一個分支）啟動的 | 關掉，在你正在改的那個資料夾重新 `fastapi dev app/main.py` |

**API 回的錯誤**（都是 docs/06 第 5.2 節的錯誤格式；`retryable` 是 true 的可以直接重試）

| 代碼 | 意思 |
|---|---|
| `UNSUPPORTED_IMAGE_TYPE`、`IMAGE_TOO_LARGE`、`IMAGE_TOO_SMALL`、`IMAGE_DECODE_FAILED`（400） | 不是 JPEG／PNG／WebP、超過 10 MB、短邊不到 200 px、圖壞掉 |
| `CASE_NOT_FOUND`、`EVIDENCE_NOT_FOUND`（404） | 不存在，或你沒有權限看（兩種故意回一樣，不透露存不存在） |
| `FORBIDDEN`、`NOT_UPLOADER`、`ACTOR_MISMATCH`（403） | 這個角色不能做；報修者只能辨識、覆核自己上傳的；`reviewer_id` 跟登入的人不同 |
| `CASE_CLOSED`（409） | 案件已結案或已拒絕，不能再上傳、辨識、覆核 |
| `OCR_NOT_RUN`（409） | 還沒辨識，沒有結果可以覆核 |
| `VERSION_CONFLICT`（409） | 有人剛重新辨識或覆核過，重新整理看過最新的再送 |
| `IDEMPOTENCY_KEY_REUSED`（409） | 同一個 `Idempotency-Key` 用在不同的內容 |
| `EVIDENCE_NOT_IN_DATABASE`（409） | 第 8 步以前存的舊照片，請重新上傳 |
| `REASON_REQUIRED`、`CORRECTIONS_REQUIRED`、`CORRECTIONS_UNCHANGED`、`INVALID_CORRECTIONS`（400） | 覆核沒寫理由、選了修正卻沒填值或值沒變、修正值格式不對 |
| `INVALID_SCREEN_REGION`（400） | 人工框選的四個角座標不合理（超出圖、太小、不是四邊形） |
| `OCR_TIMEOUT`、`EVIDENCE_BUSY`、`EVIDENCE_SAVE_FAILED`（503） | OCR 太久、別人正在改同一張、資料庫寫失敗；什麼都沒存，可以重試 |

## 7. 備援操作（展示或現場出問題時）

| 狀況 | 怎麼處理 |
|---|---|
| 照片太糊、反光、裁切 | 照頁面標出的重拍動作（靠近、對焦、避開反光、完整框入）重拍再上傳 |
| 系統找不到螢幕或找錯 | 明細頁點出螢幕四個角，重新辨識；框了還是糊就重拍 |
| 某一格沒輸出（信心低、讀不懂） | 主管在覆核頁對照原圖輸入，寫理由；模型的值和人工的值都會留下 |
| OCR 引擎壞掉或逾時 | 照片和 `evidence_id` 都已經存好。已經有辨識結果的照片，可以在覆核頁人工修正；第一次辨識就失敗、還沒有結果時，覆核頁不能人工輸入（回 409 `OCR_NOT_RUN`），要先恢復 OCR 引擎或排除逾時問題，再按重新辨識 |
| 資料庫掛掉 | 照片相關頁面會顯示暫時連不上；重開 Docker 和資料庫後重新整理，已存的資料不會掉 |
| 上傳到錯的案件、或重複上傳 | 同一個案件重複的照片會提醒，可以沿用原本那一筆；傳錯案件請重新上傳到正確案件 |
| 展示當天網路或 OCR 都不行 | Golden Case 有固定的示範照片（`evidence_id` `22222222-…`），API 和頁面都看得到，可以照它講流程 |

## 8. 限制

- 面板是點陣字型（0 寫成 Ø），Tesseract 單獨讀常把 Ø 讀成 8、% 讀成 x；讀值、單位、警報碼改用點陣模板重新認。
  點陣模板抄自資料產生器的字型定義，換廠牌、換字型要換 `dot_matrix.py` 的字型表。
- 照片太糊、反光、過曝、裁切時不輸出警報碼和讀值，只給重拍建議；找不到螢幕時可以人工框選再辨識；系統不會用規則猜一個代碼。
- 辨識結果一律要人工確認或修正後，其他模組才會當成確定的值（`evidence_current.effective_result`）。
- 技師上傳的完工照片只存檔，不辨識、不進覆核收件匣。
- 尚未有辨識結果的照片，目前不能直接人工輸入。
- 第 8 步以前只存在 `record.json` 的舊照片不搬進資料庫，列表和頁面看不到（原圖還在 `runtime/evidence/`）。
- Golden Case 用的固定假照片（`evidence_id` `22222222-…`）還在，不在資料庫裡；等端到端測試改用真的上傳後再拿掉。
- 已結案、已拒絕的案件不能再上傳、辨識或覆核，舊紀錄照樣看得到。

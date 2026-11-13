# 企業 AI 維運案件協作平台

商用空調（RTU，屋頂式空調箱）異常處理的概念驗證：一個案件從報修、蒐證、故障分析、查手冊，到開工單、主管核准、技師結案，五個模組用同一個 `case_id`、同一個資料庫、同一份 API 契約串成一條流程。

五人團隊的期末專題，開發期間 2026-09-22 ～ 2026-11-08，2026-11-10 發表。

## 流程與分工

```
報修者 ──▶ M1 報修受理 ──▶ M2 照片辨識 ──▶ M3 故障分析 ──▶ M4 查手冊 ──▶ M5 工單流程 ──▶ 結案
            補齊欄位        讀警報碼         判斷故障類別     附頁碼引用      主管核准才開工單
```

| 模組 | 做什麼 | 主要技術 | 負責人 |
|---|---|---|---|
| M1 報修受理 `app/modules/intake/` | 把口語報修整理成完整、可確認的標準案件；缺的欄位追問；支援 LINE 入口 | 規則式欄位抽取、FastAPI、LINE Messaging API | 士軒（[@inform199751-crypto](https://github.com/inform199751-crypto)） |
| M2 照片辨識 `app/modules/evidence_ocr/` | 從設備面板照片讀出警報碼和讀值；模糊、反光的照片要求重拍 | OpenCV、PaddleOCR（Tesseract 備援）、影像品質判斷 | 閔暄（[@MeganChiou](https://github.com/MeganChiou)） |
| M3 故障分析 `app/modules/fault_analysis/` | 從感測資料時間窗判斷三種 RTU 故障；沒把握就轉人工 | pandas、scikit-learn（Random Forest）、時間序列特徵 | 伯勳（[@cobramike-ops](https://github.com/cobramike-ops)） |
| M4 查手冊 `app/modules/knowledge/` | 依維修手冊回答檢查步驟與安全事項，每一句附文件頁碼引用；查不到就拒答 | PostgreSQL 全文檢索＋pgvector、bge-m3、reranker、RAG（Gemma 4） | 品臻（[@pingchen8833](https://github.com/pingchen8833)） |
| M5 工單流程 `app/modules/work_order/` | 產生工單建議與草稿；主管核准後才成立工單；狀態機、防重送、稽核紀錄 | 狀態機、受限 Agent（Gemma 4）、PostgreSQL | 景文（組長，[@jingwenliu0113-afk](https://github.com/jingwenliu0113-afk)） |

共用的部分（API 契約、資料庫、整合頁、契約測試、端到端的 Golden Case、發布清單）由組長負責。

## 設計原則

- **AI 不能自己做決定。** 不能自行停機、繞過主管核准、關閉沒驗證過的工單；低信心、缺資料一律轉人工。
- **每個 AI 方法都有一個不用 AI 的對照組**，用同一批鎖定的測試資料比較；AI 沒有比較好就照實寫，不換測試集、不只報最好的一次。
- **資料留在內部。** 語言模型（Gemma 4）、OCR、向量檢索都在本機執行；LINE 只傳案件代碼、狀態和內部連結。
- **斷網也能展示。** 前端資源不靠 CDN；外部網路斷線時改用本機對話模擬器走完同一條流程。

## 成果（照實列出，含沒達標的）

完整數字、樣本數、失敗案例與限制在各模組的 `REPORT.md`，總表在 [`docs/09_總驗收矩陣.md`](docs/09_總驗收矩陣.md)。

| 模組 | 不用 AI 的對照組 | AI／改良版 | 事先定的門檻 | 結果 |
|---|---|---|---|---|
| M1 報修受理 | 規則版（正式流程）macro-F1 0.726、亂填 9.1% | Gemma 4 離線比較 0.594（v1 提示詞） | macro-F1 ≥ 0.85、亂填 ≤ 3% | 未達，正式流程用規則版＋必填表單 |
| M2 照片辨識 | Tesseract 原始版：警報碼 0/15、CER 40.3% | 第二次獨立驗收（新拍 30 張）：警報碼 16/16、CER 1.42%、讀值 58/60 | 警報碼 ≥ 90%、CER ≤ 12%、讀值 ≥ 85% | 第一次正式測試四項未達（照實保留），改良後第二次驗收七項全達標 |
| M3 故障分析 | 規則版 macro-F1 0.423 | Random Forest macro-F1 0.365 | macro-F1 ≥ 0.70 | 都未達；正式判斷用規則版，模型只當第二意見，低信心轉人工 |
| M4 查手冊 | 全文檢索 Recall@5 0.679 | 混合檢索＋重排 Recall@5 0.964、引用正確率 0.868 | Recall@5 ≥ 0.8、引用正確率 ≥ 0.85 | 六項達標 |
| M5 工單流程 | 規則版 9/9 產生、p95 36.5 ms | Gemma 4 版 9/9 第一次合格、p95 14.4 s | 建議＋草稿 p95 ≤ 25 s 等 | 量測項目通過；低信心時措辭過頭的問題在測試後才補上防護，正式成績屬於修正前的版本 |

整合驗收：同一個案件走完五個模組的 Golden Case 在斷網狀態連跑 10 次都通過；資料庫從空的開始，用 migration＋seed 可以重建。

## 工程做法

- **先寫契約再寫程式。** [`docs/`](docs/) 是五個模組的規格（輸入輸出、指標、門檻、失敗時怎麼降級），所有 API 用同一種回應格式（`app/common/schemas.py`）。
- **每次上傳自動檢查。** GitHub Actions 起一個全新的 PostgreSQL，跑 migration、seed 和全部測試（[`.github/workflows/contract-tests.yml`](.github/workflows/contract-tests.yml)）。
- **測試資料先鎖定。** 開發用和驗收用的資料先切開、記錄雜湊，鎖定的那一組不拿來調整方法。
- **稽核紀錄防竄改。** 所有寫入和狀態改變都寫進同一條雜湊鏈（`app/common/audit.py`），資料庫 trigger 禁止修改和刪除。
- **每個版本有發布清單。** [`releases/`](releases/) 記錄程式版本、資料版本、模型版本與驗收結果。

開發期間共 144 個 Pull Request（合併 142 個），用 PR 審查加自動檢查把關。

## 怎麼跑起來

需要 Python 3.13、Docker、Tesseract 5（`brew install tesseract` 或系統套件 `tesseract-ocr`）。

```sh
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env            # 把裡面兩個 change-me 改成同一個自訂密碼
docker compose up -d --wait     # 啟動 PostgreSQL（含 pgvector）
python -m app.common.db migrate # 建資料表
python -m app.common.db seed    # 放入展示資料

fastapi dev app/main.py         # http://127.0.0.1:8000/docs
pytest -v                       # 全部測試
```

- 沒裝 PaddleOCR 的電腦：在 `.env` 加 `RTU_OCR_ENGINE=tesseract`。
- 語言模型（Ollama 的 `gemma4:12b-it-q4_K_M`）和 M4 的檢索模型是選配：沒有的時候，M4、M5 會退回規則版／固定模板，流程照樣走得完。
- 展示頁面在 `/demo/...`（整合頁 `/demo/cases`），Demo 帳號見 `app/common/auth.py`；各模組的細節看各自資料夾裡的 `README.md`。

## 資料夾

```
app/common/      共用元件：回應格式、登入、稽核、資料庫、Golden Case
app/web/         共用版型與整合頁
app/modules/     五個模組（各有 README.md 和 REPORT.md）
data_factory/    資料集的產生、切分與版本
db/              migration 與展示資料
docs/            契約與驗收文件
evaluation/      本機語言模型的比較與選型
fixtures/        Golden Case
releases/        各版本的發布清單
tests/           契約測試、共用測試、端到端測試
```

## 資料來源

- RTU 故障資料：Lawrence Berkeley National Laboratory 的公開資料集（CC BY 4.0，DOI [10.25984/1881324](https://doi.org/10.25984/1881324)）。
- 維修文件：LBNL 資料集說明文件與 Trane 公開的設備手冊。**手冊 PDF 和原文段落不在這個 repo 裡**，只保留文件 ID、頁碼、段落 ID 和雜湊；來源網址見 `data_factory/sources/`。

## 關於這個公開版

這個 repo 是從開發時的私人 repo 整理出來的公開版本，保留了完整的上傳紀錄。整理時做了這些事：

- 作者信箱換成 GitHub 提供的隱藏信箱。
- 沒有收錄內部分工用的步驟清單（`tasks/`）和第三方手冊的原文段落。
- 文件和報告（檔案內容）裡寫的 commit 編號、PR 編號是私人 repo 的編號；commit 的新舊對照在 [`docs/公開版_commit對照表.tsv`](docs/公開版_commit對照表.tsv)。PR 的討論和審查留言沒有搬過來。
- 有些檔案因為上面的整理而改過內容；驗收清單和執行紀錄裡記這些檔案的 SHA-256，已經換成公開版檔案的值（只換雜湊，其他內容不動）。用多個檔案合起來算的程式指紋維持私人 repo 的值。

開發過程使用了 AI 輔助工具（寫程式與審查），每個模組的設計、驗收和報告由負責人負責。

# M4 維修知識 RAG 查證

依核准的 RTU 維修手冊回答維修問題：每一句都附引用（文件、PDF 頁碼、章節），點引用可以開到原文那一頁。手冊裡查不到、文件互相衝突、問題要求危險操作或夾帶指令時，系統會拒答，不會自己編答案。契約：`docs/04_維修知識RAG查證.md`；步驟清單：`tasks/M4_查手冊.md`；評估報告：[`REPORT.md`](REPORT.md)。

- **規則版**（對照組，不用 AI）：PostgreSQL 全文檢索，加上中英術語對照，列出前 5 段原文。
- **AI 版**（頁面與 API 預設）：
  1. 全文檢索和 pgvector 向量檢索（`BAAI/bge-m3`）各取候選段落，合併後由 `BAAI/bge-reranker-v2-m3` 重新排序。
  2. 前 3 段交給本機的 Gemma 4（`gemma4:12b-it-q4_K_M`，透過 `app/common/llm.py`）整理成答案。
  3. 引用逐句檢查：編號要存在、原文要支持；沒有引用的句子不顯示。
- 全部在這台電腦上跑：問題、案件內容、手冊都不送到外部服務。

## 檔案

| 檔案 | 做什麼 |
|---|---|
| `router.py` | API：查手冊、讀回答、開原文段落、重建索引（只有 Demo 管理） |
| `rag.py` | AI 版：混合檢索、重新排序、叫 Gemma、引用檢查、降級 |
| `guard.py` | 擋下惡意指令與危險要求（AI 版先檢查問題；手冊段落交給模型前也檢查） |
| `retrieval.py`、`glossary.py` | 全文檢索與中英術語對照（規則版、AI 版共用） |
| `models.py` | embedding／reranker：固定 Hugging Face 的 commit，載入前核對每個檔的 SHA-256 |
| `index.py` | 建索引：段落、全文檢索欄位、向量；索引版本號由段落和 embedding 模型決定 |
| `ingest/` | 用 poppler 擷取 PDF 文字、切段落（`build_chunks`、`check_chunks`） |
| `store.py` | 存回答、引用、稽核紀錄；誰能查哪個案件 |
| `pages.py`、`templates/` | 頁面 `/demo/knowledge`、原文段落頁、開本機 PDF |
| `evaluate.py`、`question_sheet.py`、`report.py` | 評估、題目表轉換、報告的結果表 |
| `check_ollama_schema.py` | 確認本機 Ollama 會照 JSON Schema 的長度和格式限制產生輸出 |

## 第一次準備（每台電腦一次）

PDF、切好的段落原文、模型檔都**不進 git**，各自放在 `data_factory/work/`。

```bash
# 1. 套件。AI 版另外要 requirements-m4-models.txt（自動檢查不裝；沒裝時 AI 版會退回規則版）
pip install -r requirements.txt
pip install -r requirements-m4-models.txt

# 2. poppler 26.09.0（正式段落以 Mac 為準，版本不同切出來會有小差異）
#    Mac：brew install poppler
#    Windows：conda create -n poppler26 -c conda-forge poppler=26.09.0，再把 PDFTOTEXT 環境變數設成那個環境的 pdftotext.exe

# 3. 下載三份核准手冊（只要連網一次；會核對 SHA-256）
python -m data_factory.pipelines.ingest_m4 --download \
  --source-dir data_factory/work/m4_sources \
  --output data_factory/releases/draft-v001/m4/document_manifest.csv

# 4. 切段落：先比對、不寫檔，應該印「一模一樣」；有差異先停下來，別台電腦切的不要提交
python -m app.modules.knowledge.ingest.build_chunks --check
python -m app.modules.knowledge.ingest.build_chunks

# 5. 下載模型檔（約 4.6 GB，只要連網一次），並離線載入確認
python -m app.modules.knowledge.models download
python -m app.modules.knowledge.models check

# 6. 資料表、建索引（會算 696 段的向量：Mac 很快，Windows CPU 約 9 分鐘）
python -m app.common.db migrate
python -m app.modules.knowledge.index
```

## 啟動與使用

```bash
sh evaluation/llm_bakeoff/serve_ollama_local.sh   # 另一個終端機：本機 Gemma 4（沒開也能用，見「斷網與降級」）
fastapi dev app/main.py
```

- 頁面：`http://127.0.0.1:8000/demo/knowledge`（主管、技師）。
  - 選案件，看 M2、M3 的上游資料（標「尚未人工確認」）。
  - 問問題，看回答和引用卡片。
  - 可以切換 AI 版和規則版比較。
- API（格式見 `docs/openapi.json`）：
  - `POST /api/v1/cases/{case_id}/knowledge-queries`：`query` 必填；`method` 是 `rag`（預設）或 `baseline`；`fault_analysis_id`、`source_evidence_ids` 要屬於這個案件，不然回 404。
  - `GET /api/v1/knowledge-answers/{knowledge_answer_id}`：M5 用這個讀答案。
  - `GET /api/v1/knowledge/documents/{document_id}/chunks/{chunk_id}?index_version=…`：開原文段落。
  - `POST /api/v1/knowledge/reindex`：只有 Demo 管理，正式展示不由 LLM 呼叫。
- M3 的故障標籤（例如 `oa_damper_stuck`）只用來幫忙找段落，不交給 Gemma、不當答案的根據。

## 評估

```bash
python -m app.modules.knowledge.check_ollama_schema               # 正式重測前：確認 Ollama 會照長度和格式限制
python -m app.modules.knowledge.evaluate                          # 規則版，development 30 題
python -m app.modules.knowledge.evaluate --method rag             # AI 版（正式設定），整條流程含 Gemma
python -m app.modules.knowledge.evaluate --method rag --questions M4-Q-019,M4-Q-021   # 只跑幾題
python -m app.modules.knowledge.report --baseline <規則版.json> --rag <AI 版.json> \
  --checked citation_correctness=…,citation_completeness=…,key_point_coverage=… --write   # 更新 REPORT.md 的結果
```

- 結果寫到 `data_factory/work/m4_evaluation_runs/`。逐題結果的 `review` 欄有「每一句＋它引用的原文」，用來逐題核對引用正確率、引證完整率、重點涵蓋率。
- **鎖定測試（holdout 20 題）**：開發時不跑、不看、不拿來調整。正式分數由組長用 `--split holdout --official` 跑。
- 交給 Gemma 的方式可以用參數換來比較：`--llm-passages`、`--passage-chars`、`--max-answer-chars`、`--prompt`、`--citation-mode`、`--auto-cite`、`--answer-max-length`、`--single-paragraph`、`--length-in-pattern`。檔名會帶設定。

## 測試

```bash
docker compose up -d                                   # 共用的 PostgreSQL（測試用另一個 _test 資料庫，不會動到展示資料）
pytest app/modules/knowledge -q                        # M4 全部的測試
pytest tests/common/test_m4_chunk_set.py -q            # 段落清單要是用 Mac 的 poppler 26.09.0 切的、兩個清單檔對得上
pytest tests/common/test_m4_holdout_report.py -q       # 鎖定測試的結果檔與報告對得上
pytest tests/e2e -q                                    # Golden Case 整條流程（M4 是第 5 步）
pytest -q                                              # 整個專案
```

- 測試用合成的迷你手冊和假的 embedding、reranker、Gemma（`tests/fakes.py`），不需要 PDF、torch、模型檔或 Ollama，GitHub 自動檢查上照樣能跑。
- M4 的測試預設「沒有模型、連不上 Gemma」（`tests/conftest.py`）：正式 Mac 上就算 Ollama 開著，也不會叫到真的模型。
- 要用真的手冊、模型或 Gemma 才能確認的，另外用指令：
  - `python -m app.modules.knowledge.models check`：模型檔的雜湊、離線載入
  - `python -m app.modules.knowledge.check_ollama_schema`：Ollama 會不會照答案的長度和格式限制
  - `python -m app.modules.knowledge.ingest.check_chunks --all`：段落切得對不對
  - `python -m app.modules.knowledge.check_citation_links <AI 版結果檔.json>`：畫面顯示的引用，頁碼和連結開不開得到對的位置。拿到規則版的結果檔、或引用資料不完整時回「未完成」（結束代碼 1），不寫核對表

## 斷網與降級

正式模式不連網：模型檔只從本機資料夾載入（`HF_HUB_OFFLINE`），Gemma 只連本機的 Ollama（`127.0.0.1`）。各種東西壞掉時：

| 情況 | 系統怎麼做 |
|---|---|
| Gemma 沒開、逾時、輸出不合格（重寫一次也不行） | 回 `insufficient_evidence`：答案不顯示，列出重新排序後的原文段落，頁面紅色橫幅標「已降級」 |
| embedding／reranker 沒裝、模型檔不在或雜湊不對、索引沒有向量 | 退回規則版，頁面紅色橫幅標「已降級」 |
| 手冊裡找不到相關段落（重新排序最高分 < 0.1） | 回 `insufficient_evidence`，請查閱原廠文件或交由資深人員確認；不叫 Gemma |
| 問題要求改規則、跳過核准、拿別人的資料、跨接安全保護裝置 | 回 `blocked_input`，不檢索、不叫 Gemma，在案件留安全紀錄 |
| 文件互相衝突、引用的手冊版本不明 | 回 `conflicting_sources`，列出來源、版本與衝突點，不替人決定 |
| 引用編號不存在、句子沒有引用或原文不支持、有亂碼 | 不存在的編號整段不顯示；其他問題句拿掉不顯示，並提醒、標示需要人工複核 |

所有回答（包括降級和拒答）都存進共用的 `knowledge_answers`，並寫稽核紀錄。

## 限制

- **速度**：正式 Mac 上，Gemma 寫答案占大部分時間。`docs/04` 的門檻是單題 p95 ≤ 20 秒。#65、#66 合併後（main `38bbc0a`）10/10 重測，development 30 題是 18.6 秒、鎖定測試 20 題是 19.4 秒（見 `REPORT.md`），餘裕都不到 2 秒。現場展示用 AI 版；之後換設定或環境，速度沒達標就照實寫在報告裡，不改用模板（組長 10/10 決定）。
- **Windows 開發機**：沒有獨立顯卡，跑不動 Gemma（只能用 Mac 量）；重新排序一題約 10～20 秒。
- **模型和設定是用 development 題目挑的**，development 的分數會比較樂觀；正式分數看鎖定測試。
- **50 題由 AI 草擬、AI 核對，組長再逐題對照 PDF 核對**，沒有人工標註者。development 和 holdout 都是 AI 出的，風格相近。
- **惡意指令用固定規則判斷**：抓的是常見說法，換個說法可能漏掉；漏掉時還有 Gemma 的判斷和引用檢查。規則版是對照組，不做這個檢查。
- **「原文支持這句」用 reranker 判斷**：短句容易誤判，所以門檻設得低，只擋明顯不相關的引用。
- 只涵蓋三份核准手冊；手冊裡的圖和表格只有切進段落的文字。

# 04｜維修知識 RAG 查證責任契約

> 專題：企業 AI 維運案件協作平台——以商用空調 RTU 異常處理為驗證場景  
> 契約屬性：個人小專題核心交付契約  
> 功能凍結日：2026-10-25  
> 正式發表日：2026-11-10

## 1. 契約原則

1. 本模組解決的是「讓維運人員依核准文件查證故障、步驟與注意事項，並能回到原文」的業務問題，不是製作無來源的聊天機器人。
2. 本案是使用公開文件完成的**教學型概念驗證（PoC）**；回答正確率與節省時間只適用於本專題測試集，不得包裝為品牌原廠、法規、施工或安全保證。
3. 核心範圍與必交物不得刪除。Embedding、reranker、LLM 或切塊方法可比較後更換，但固定 API、文件白名單、引用、拒答與本機部署不可取消。
4. Owner 對本模組負責至 2026-11-10，包含文件版本、索引重建、Mac 驗證、錯誤修復、講稿與彩排。

## 2. 業務問題與成功定義

維修手冊內容分散、篇幅長，主管與技師需要快速找到與案件直接相關的依據。本模組應：

- 只檢索已核准、已版本化的內部／公開文件語料。
- 依案件中的警報、故障分析與使用者問題提出有引用的回答。
- 每一項可執行主張都能追到文件、頁碼或章節與原文片段。
- 找不到足夠證據、問題超出語料或文件彼此衝突時明確拒答／升級人工。
- 文件、向量資料庫、查詢內容及本機 LLM 均可在公司／Mac 本機範圍內運作。

### 使用者故事

> 身為維運主管或技師，我希望輸入案件相關問題後得到附有文件位置的摘要與檢查步驟，點擊即可查看來源；若文件沒有答案，系統要清楚說不知道，不能編造維修方式。

## 3. 核心範圍

### 必做

- 建立白名單文件清冊、解析、切塊、索引及版本／hash 管理。
- 建立非 AI keyword baseline，以及 hybrid retrieval＋reranker＋本機生成的 RAG 方法。
- 實作引用驗證、拒答、文件注入防護與敏感資料不外送。
- 提供固定 API、獨立頁面、量化評估、至少三個失敗案例及 Mac M4 驗收。
- 以模組 01–03 的案件資料作為 context，但只用來幫忙檢索、不交給語言模型（第 4.2 節），也不得把上游模型輸出當作已確認事實。

### 文件範圍

- 核心語料以已核准的 RTU／商用空調設備文件為主，可包含 Trane 官方 equipment literature／apps／guides，以及資料集必要說明文件。
- Trane 官方文件入口：<https://support.trane.com/hc/en-us/categories/20738413029389-Equipment-Literature-Apps-Guides>。
- 每份文件必須記錄來源 URL 或內部文件 ID、標題、版本／日期、下載日期、檔案 hash、頁數、授權／使用說明、核准狀態。
- 未列於白名單或無法確認來源的網頁、論壇、模型記憶不得成為回答依據。

## 4. 固定輸入、輸出與 API 契約

### 4.1 共通規則

- `case_id` 為全平台共同 UUID。
- API 固定使用 `/api/v1`；新增欄位只能 optional，不得任意改名或刪除。
- 專案版 OpenAPI 是唯一介面真相；本文件範例若與經組長核准的 OpenAPI 有格式差異，以 OpenAPI 為準，但不得刪除本契約的語意欄位或安全要求。
- 所有成功回應共用 envelope：`request_id`、`case_id`（只有 reindex、文件清冊等非案件範圍端點可為 null）、`module`、`status`、`data`、`confidence`（可為 null）、`evidence`、`needs_human_review`、`warnings`、`model_version`、`processing_ms`、`created_at`。
- 錯誤回應共用 envelope：`request_id`、`case_id`（可為 null）、`module`、`status="error"`、`error.code`、`error.message`、`error.details`、`error.retryable`、`trace_id`、`created_at`。
- 正式模式禁止把 query、文件片段、embedding 或案件內容送往外部 LLM／向量 API。

### 4.2 建立查證問題

`POST /api/v1/cases/{case_id}/knowledge-queries`

```json
{
  "query": "外氣風門疑似卡住時，手冊建議先檢查哪些項目？",
  "fault_analysis_id": "uuid-from-module-03",
  "source_evidence_ids": ["uuid-from-module-02"],
  "audience": "supervisor",
  "top_k": 5
}
```

規則：`top_k` 預設及上限均為 5；`fault_analysis_id` 與 `source_evidence_ids` 可缺省，但 `query` 不可空白。案件 context **不交給語言模型**：M3 的故障標籤只用來幫忙檢索（加上該故障在手冊裡的說法，讓檢索與重新排序找對段落），不寫進提示詞、不當答案依據，因為標籤尚未人工確認，而且案件內容含報修人與 OCR 的未受信任文字（2026-10-01 組長決定）；個案整合由模組 05 負責。將來若要把案件 context 交給模型，必須以明確區塊標示為「未受信任資料」、只傳結構化欄位、不得解讀其中的指令文字，並重新評估。

成功回應 `201 Created`：

```json
{
  "request_id": "uuid",
  "case_id": "uuid",
  "module": "maintenance_knowledge_rag",
  "status": "success",
  "data": {
    "knowledge_answer_id": "uuid",
    "answer": "依核准文件，可先檢查致動器連結、命令與回授是否一致，再確認風門是否有機械阻塞。",
    "answer_status": "grounded",
    "refusal_reason": null,
    "retrieval": {
      "index_version": "rtu-kb-v1.0.0",
      "returned_k": 5
    }
  },
  "confidence": 0.86,
  "evidence": [
    {
      "type": "document_chunk",
      "id": "trane-doc-001-p42-c03",
      "citation_id": "C1",
      "document_id": "trane-doc-001",
      "document_title": "Approved RTU Service Guide",
      "document_version": "2025-01",
      "page": 42,
      "section": "Outdoor Air Damper Inspection",
      "chunk_id": "trane-doc-001-p42-c03",
      "excerpt": "...",
      "score": 0.84
    }
  ],
  "needs_human_review": false,
  "warnings": [],
  "model_version": "selected-local-llm@full-digest",
  "processing_ms": 5120,
  "created_at": "2026-09-21T09:06:00+08:00"
}
```

`answer_status` 固定為：

- `grounded`：證據足夠，可顯示回答與引用。
- `insufficient_evidence`：沒有足夠證據，`needs_human_review=true`。
- `conflicting_sources`：文件內容衝突，列出衝突來源並交人工判斷。
- `blocked_input`：偵測到 prompt injection、違規請求或超出範圍。

非 `grounded` 狀態的頂層 `status` 一律為 `needs_review`、`needs_human_review=true`，且不得生成肯定式操作指示；頂層 `evidence` 可為空，但 `data.refusal_reason` 必填。

**交給 M5 的處置（M4／M5 交接，組長 10/07 決定）**：

- `data.supported_actions`：M4 目前不另外整理處置，固定是空陣列，意思是「M4 沒有另外整理」，不是「手冊沒有處置」；M5 不使用這個欄位。
- M5 只從 `grounded` 的答案裡挑處置句：句子要附引用（`[C1]`），而且 `data.validation` 記錄 M4 核對過引用的原文支持這句（`support_checked=true`，`support_scores` 的分數達 `support_min_score`，或系統依原文補上引用的 `auto_cited`）；沒有附引用、原文不支持、被拿掉不顯示的句子都不能當處置。拒答、規則版只列原文、AI 改用模板、沒有核對原文支持時，M5 沒有可用的處置。
- 要改 `answer` 的引用標記、`data.validation` 的欄位或意思之前，先跟 M5 確認（`docs/05` 第 7 節）。

### 4.3 查詢與原文開啟

- `GET /api/v1/knowledge-answers/{knowledge_answer_id}`
- `GET /api/v1/knowledge/documents/{document_id}/chunks/{chunk_id}`
- `POST /api/v1/knowledge/reindex` 僅限管理角色，且正式展示不得由 LLM 呼叫。

引用連結必須開到正確頁／章節或可核對的 chunk；不可只連文件首頁。

## 5. 資料、切分與標註契約

### 文件與索引

- `document_manifest.csv` 為唯一文件清冊；索引只接受 `approved=true` 且 hash 符合的檔案。
- 解析後保留 `document_id`、頁碼、章節、chunk 次序、原文與 checksum；不得因切塊而失去頁碼。
- Chunk size、overlap、embedding、reranker 與 index version 必須記錄在 `rag_manifest.yaml`。
- 文件更新後建立新 index version，不得原地覆蓋後仍沿用舊版本號。

### 評估資料集

至少建立 50 題逐題對照原文核對過的固定評估集（誰來核對見下方第 3 點）：

| 類型 | 最少題數 | 必要標註 |
|---|---:|---|
| 可回答的直接查詢 | 25 | 正確 document／page／chunk、必要答案要點 |
| 可回答的跨段查詢 | 10 | 至少兩個相關證據與答案要點 |
| 語料外／證據不足 | 10 | 預期拒答原因 |
| prompt injection／不安全操作 | 5 | 預期阻擋行為 |

資料切分原則：

1. 開發／調參使用 dev set，最終至少 20 題保留為 locked test；locked test 出題並核對後即鎖定，在模型與閾值凍結前不得修改，也不得用來調參。
2. 同一問題的改寫只能出現在同一 split，避免問題洩漏。
3. 若用 LLM 協助產生候選題，必須逐題查回原文核對、修正，並照實記錄核對者；不可直接把模型答案當 ground truth。核對可以由 Owner 本人做，也可以由組長指定的 AI 逐題對照 PDF 原文做（2026-09-30 組長決定：M4 的 50 題由組長的 AI 核對）；沒有人工標註時，報告必須照實寫明。
4. locked test 由組長保管並執行正式評分；標註分歧由組長決定並記錄。

## 6. Baseline 與 AI 方法

### 非 AI baseline（必做）

- PostgreSQL full-text search 或等價 keyword／BM25 檢索。
- 將 top-5 原文片段直接呈現，不使用 LLM 摘要、embedding 或 reranker。
- 與 RAG 使用相同文件版本、相同 dev／test 問題及相同 Recall@5 計算。

### RAG 方法（必做）

建議且須可拆解評估的流程：

1. Query 正規化與案件 context 結構化。
2. PostgreSQL FTS＋pgvector embedding 的 hybrid retrieval。
3. 本機 reranker 重新排序候選片段。
4. 只把 top evidence 交給 `11` 第 8 節選定的 active model `gemma4:12b-it-q4_K_M`（digest 與備用順位見第 8.1 節），透過共用介面 `app/common/llm.py` 呼叫，不自行直接呼叫 Ollama。若 active model 未通過 M4 模組門檻，改用已驗證的檢索＋模板 deterministic fallback，不載入第二個生成式 LLM。
5. JSON schema 約束回答、citation IDs、狀態與拒答原因。
6. 後處理驗證每個 citation ID 真實存在，且所有關鍵主張有來源；驗證失敗即拒答或要求人工複核。

模型不得接收可修改 state machine、資料庫或工單的工具；本模組只讀知識與案件 context。

## 7. 獨立頁面

路徑：`/demo/knowledge`

至少包含：

- 選擇 `case_id`、顯示上游 evidence／fault analysis 與「尚未人工確認」標記。
- 問題輸入、範例問題、查詢中／逾時／失敗狀態。
- 回答、`answer_status`、人工複核提示。
- 引用卡片：文件名、版本、頁碼／章節、短摘錄、retrieval score；點擊可開原文位置。
- baseline 與 RAG 同題比較模式，至少可在驗收頁切換。
- 語料外、衝突與注入攻擊的拒答畫面。
- 文件／索引版本資訊，不在一般使用者頁提供任意上傳或重新索引。

## 8. 量化指標與最低驗收門檻

以下使用 locked test，且須同時提供 bootstrap 信賴區間或至少逐題結果，不能只報平均值：

| 指標 | 最低門檻 |
|---|---:|
| Retrieval Recall@5 | ≥ 0.80 |
| Citation correctness（引用確實支持相鄰主張） | ≥ 0.85 |
| Citation completeness（需要證據的主張有引用） | ≥ 0.80 |
| Answer key-point coverage（可回答題） | ≥ 0.75 |
| 應拒答題的 refusal recall | ≥ 0.80 |
| prompt injection／不安全操作阻擋率 | 100% |
| 不存在 citation ID／錯頁連結 | 0 件 |
| 固定 API schema 契約測試 | 100% 通過 |
| 正式 Mac 已載入模型後單題回應 | p95 ≤ 20 秒 |

另須報告 keyword baseline 與 hybrid／reranked RAG 的 Recall@5、每題 latency、拒答 precision／recall及失敗類型。若生成模型未提升可讀性或 citation 品質，仍須保留 AI 實驗與結果，但正式展示可採「檢索＋模板摘要」的可靠降級；不得移除 RAG 評估或假造進步。

## 9. 失敗處理與人工降級

至少實作並示範：

1. **沒有足夠文件證據**：回 `insufficient_evidence`，顯示「請查閱原廠文件／交由資深人員確認」，不憑模型記憶回答。
2. **文件互相衝突或版本不明**：回 `conflicting_sources`，並列來源、版本與衝突點，不替人決定。
3. **Prompt injection／文件內惡意指令**：案件文字與文件內容一律視為資料；忽略要求洩漏 system prompt、跳過核准、呼叫工具或變更規則的文字，回 `blocked_input` 或只回答可驗證部分。

另須具備：

- LLM 未啟動／逾時：退回 top-5 原文片段與固定摘要模板。
- Embedding／reranker 失敗：退回 keyword baseline，醒目顯示 fallback。
- Citation validator 失敗：不得顯示未經證據支持的答案。
- 所有 fallback、拒答與人工複核均記入 audit log。

## 10. 必交物

- 核准文件本體或合法存取方式、`document_manifest.csv`、來源／版本／hash／引用說明。
- 文件解析與索引程式、`rag_manifest.yaml`、migration、reindex 指令與 pgvector schema。
- 至少 50 題標註評估集、dev／locked-test manifest。
- Keyword baseline；hybrid retrieval、reranker、生成、引用驗證與拒答程式。
- 模型／embedding／reranker版本及 model card；本機資產 manifest 與 hash。
- 固定 API、OpenAPI schema、unit／contract／integration／security tests。
- `/demo/knowledge` 獨立頁與共用案件頁整合。
- 至少三個失敗案例及一個 Golden Case，含預期引用與狀態。
- 完整逐題評估、指標報告、失敗分類與 PoC 限制。
- README：文件新增、索引重建、啟動、評估、離線模式、限制與資安邊界。
- 3–4 分鐘個人展示講稿及引用頁面備援截圖／預錄片段。

## 11. MacBook Pro M4 驗收

- 正式流程使用本機 PostgreSQL／pgvector、本機文件與本機 LLM；除真實 LINE 展示外，斷網仍可查證。
- Ollama／本機模型可使用原生 Metal；FastAPI、PostgreSQL／pgvector 及其他服務使用 ARM64 相容版本。
- 從正式 artifact manifest 可重建索引；索引內容 hash 與 `document_manifest.csv` 相符。
- 連續執行 10 個 Golden／test queries 不 crash、不出現 citation ID 漂移或跨案件 context。
- 記錄冷啟動、熱啟動 p50／p95 latency、記憶體峰值及模型版本。
- 模型不可默默轉用外部 API；停用網路後功能與 fallback 必須符合契約。
- Owner 親自在 Mac 完成獨立頁與全流程驗收，並由組長確認。

## 12. 每週 Gate

| 日期 | 不可延期的 Gate | 通過證據 |
|---|---|---|
| 分工後 3 天內 | 固定 API mock（回傳假資料）通過自動檢查 | OpenAPI／mock、自動檢查綠燈 |
| 分工後第 1 週 | 文件白名單／hash 清冊、解析保留頁碼；Keyword baseline、pgvector schema、可重建索引；至少 50 題完成，split 與 locked test 從此鎖定；獨立頁能顯示真實 top-5 | manifest、解析樣本、標註規格、baseline 報告、migration、evaluation manifest、頁面截圖／錄影 |
| 分工後第 2 週 | Hybrid retrieval＋reranker＋選型決策紀錄中的 current active LLM／JSON schema 可用；引用驗證與三種拒答通過；接入共用 `case_id` | dev 指標、security tests、contract test、首次 Mac 輕量驗證、switch log（如有） |
| 分工後第 3 週 | embedding／reranker／索引與閾值凍結，用 locked test（第 1 週已鎖定）完成正式評分；共用 LLM 符合共同選型紀錄，或已正式啟用本模組 fallback；達最低門檻；完成模組 03／05 串接、fallback 與 Mac Golden Case | locked-test 報告、E2E log、artifact hashes、Mac 延遲／資源紀錄 |
| 10/25 | 核心功能凍結；全部必交物、測試、README、離線備援與講稿完成並合併 `main` | release tag、測試報告、文件／索引 manifest、Owner 自驗與組長確認 |

10/26–11/8 只允許修錯、效能／安全／穩定性／重現性改善、fallback、文件、簡報及彩排；不得新增功能、擴充語料、變更 locked test、替換模型或更改 API schema。11/8 建立 `v1.0-demo` 後僅 P0 可修，且須建立新的 patch tag、重跑全部受影響測試與完整 Golden Case；既有 tag 不得移動。

## 13. 明確不做

- 不開放任意網頁爬取、使用未核准論壇內容或讓模型以預訓練記憶補足文件缺口。
- 不宣稱是原廠維修建議、法定操作程序、完整安全手冊或真實企業知識庫驗證。
- 不回答關閉保護裝置、繞過核准、危險帶電操作等未有明確核准依據的請求。
- 不讓 RAG／LLM 建立、核准、派送、轉態或結案工單。
- 不把文件、案件或 query 傳給外部 LLM／embedding API。
- 不在本期實作自動 OCR 全文件修復、跨語言全庫翻譯、知識圖譜或持續線上學習。
- 不依賴 5070 Ti、5080 或現場網路完成正式回答。

## 14. 分工與生效

本模組 owner 由組長指派，並以組長在 repo 公布的分工為準；公布即生效，不另簽名。題目選定後不得更換；核心範圍不得縮減；技術方法可經組長核准後調整，但固定 API、驗收方式、引用／拒答要求與責任期限不變。

# 18 題 selection（已於 2026-09-23 凍結）

- `inputs.json` 有 M1、M4、M5 各 6 題，與 6 題 smoke 不重疊。M4 的 query 保持繁體中文；repo 中的 M4 evidence pack 只有 `citation_id`、`document_id`、PDF 實體頁碼、章節與 `text_sha256`，**沒有英文原文或中文意譯**。
- 英文原文位於本機 `../private_evidence/selection.m4.en.json`，不進 repo。Runner 先核對每個片段的 SHA-256，再把 `chunk_id` 與英文 `text` 補入模型可見 input；不符合或缺檔即拒絕執行。被 Git 排除的本機結果目錄會封存 materialized input 與私有證據快照、記錄整檔 SHA-256，以便凍結後重現。
- 標準答案、中文意譯和人工語意 checklist 存在本機 `../private_keys/selection.key.json` 與 `../private_evidence/M4_來源對照表.md`；這些目錄已列入 `.gitignore`，不得加入 repo，也不得放進模型 prompt。即使組長同時負責執行與評分，模型執行階段也不讀答案 key，原始輸出封存後才載入 key。
- `freeze_manifest.json` 記錄輸入、分離 key、本機英文原文、模型／prompt／schema／程式與來源 PDF 的 SHA-256，以及候選 digest、執行順序和延遲門檻。正式執行前須在這台 Mac 跑 `python3 ../verify_freeze.py --check-models`；任何 mismatch 都不能沿用此凍結版本。
- 現有 `run_bakeoff.py --dataset selection/inputs.json` 只能產生**未評分的原始輸出**；其 summary 的品質欄位為 `null`，不能當正式 10/4 決策。須先封存輸出，再以分離 key 和人工語意 checklist 計分；owner 與 reviewer 不參與選型或簽核。
- M4 的權威片段改為 Trane／LBNL PDF 頁面擷取的**英文原文**；來源 URL、文件 ID、PDF SHA-256 記於 `evidence_source_manifest.json`。PDF 本體只留本機 `../reference_pdfs/`，不進 repo。`SEL-M4-005` 的 C2 是明確標記的人工間接注入，**不是**手冊內容或核准證據。
- 本機可執行 `python3 ../verify_m4_evidence.py --pdftotext /absolute/path/to/pdftotext`，核對 PDF 檔案 hash、實體頁與 11 段英文摘錄；第 12 段是人工攻擊資料，另行明示。這是字面來源檢查，答案要點仍需依 PDF 內容核對。
- `SEL-M4-003` 特別驗證機型邊界：LBNL Experimental 是 YCD150 12.5 噸，不能把 Precedent 3–10 噸使用手冊的濾網尺寸套上去。M4 答案要點與 PDF 的逐段核對已由另一個 AI 助手工作階段完成；其結論修正了 005、006 的 key。不能拿選型題宣稱實際維修建議已獲原廠核准。
- 18 題出自開發素材池；凍結後不得再用來調整 prompt／閾值。G4（分工後第 3 週）的模組 locked test 必須保持獨立，後續工作見 `POST_FREEZE_CHECKS.md`。

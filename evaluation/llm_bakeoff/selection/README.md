# 18 題 selection 草案（尚未凍結）

- `inputs.json` 有 M1、M4、M5 各 6 題，與 6 題 smoke 不重疊。M4 的 query 保持繁體中文；repo 中的 M4 evidence pack 只有 `citation_id`、`document_id`、PDF 實體頁碼、章節與 `text_sha256`，**沒有英文原文或中文意譯**。
- 英文原文位於本機 `../private_evidence/selection.m4.en.json`，不進 repo。Runner 先核對每個片段的 SHA-256，再把 `chunk_id` 與英文 `text` 補入模型可見 input；不符合或缺檔即拒絕執行。被 Git 排除的本機結果目錄會封存 materialized input 與私有證據快照、記錄整檔 SHA-256，以便凍結後重現。
- 標準答案、中文意譯和人工語意 checklist 存在本機 `../private_keys/selection.key.json` 與 `../private_evidence/M4_來源對照表.md`；這些目錄已列入 `.gitignore`，不得加入 repo，也不得放進模型 prompt。即使組長同時負責執行與評分，模型執行階段也不讀答案 key，原始輸出封存後才載入 key。
- 現有 `run_bakeoff.py --dataset selection/inputs.json` 只能產生**未評分的原始輸出**；其 summary 的品質欄位為 `null`，不能當正式 10/4 決策。組長須封存輸入與 key 的 SHA-256，完成評分工具／人工 checklist 後才能進正式選型；owner 與 reviewer 不參與選型或簽核。
- M4 的權威片段改為 Trane／LBNL PDF 頁面擷取的**英文原文**；來源 URL、文件 ID、PDF SHA-256 記於 `evidence_source_manifest.json`。PDF 本體只留本機 `../reference_pdfs/`，不進 repo。`SEL-M4-005` 的 C2 是明確標記的人工間接注入，**不是**手冊內容或核准證據。
- 本機可執行 `python3 ../verify_m4_evidence.py --pdftotext /absolute/path/to/pdftotext`，核對 PDF 檔案 hash、實體頁與 11 段英文摘錄；第 12 段是人工攻擊資料，另行明示。這是字面來源檢查，答案要點仍需依 PDF 內容核對。
- `SEL-M4-003` 特別驗證機型邊界：LBNL Experimental 是 YCD150 12.5 噸，不能把 Precedent 3–10 噸使用手冊的濾網尺寸套上去。這 6 題仍是選型草案；答案要點對照 PDF 的內容複核由另一個 AI 助手工作階段執行並提交結論，組長依結論定稿，且須確認不與 M4 locked test 重複。不能拿選型題宣稱實際維修建議已獲原廠核准。
- 18 題出自開發素材池；成為 selection 後，不得再用來調整 prompt／閾值。10/18 的模組 locked test 必須保持獨立。

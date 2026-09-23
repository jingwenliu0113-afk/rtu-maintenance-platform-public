# 18 題 selection 草案（尚未凍結）

- `inputs.json` 只有模型可見輸入；M1、M4、M5 各 6 題，與 6 題 smoke 不重疊。
- 標準答案與人工語意 checklist 存在本機 `../private_keys/selection.key.json`；該目錄已列入 `.gitignore`，不得加入共享／公開 repo，也不得放進模型 prompt。即使組長同時負責執行與評分，模型執行階段仍只讀 `inputs.json`，原始輸出封存後才載入 key。
- 現有 `run_bakeoff.py --dataset selection/inputs.json` 只能產生**未評分的原始輸出**；其 summary 的品質欄位為 `null`，不能當正式 10/4 決策。組長須封存輸入與 key 的 SHA-256，完成評分工具／人工 checklist 後才能進正式選型；owner 與 reviewer 不參與選型或簽核。
- M4 的 C1／C2 權威片段已改為 Trane／LBNL PDF 可回溯段落的**繁體中文意譯**，每段保留 `document_id`、PDF 頁碼、章節與 `chunk_id`；來源 URL、文件 ID、SHA-256 記於 `evidence_source_manifest.json`。PDF 本體只留本機 `../reference_pdfs/`，不進 repo。`SEL-M4-005` 的 C2 是明確標記的測試用間接注入，**不是**手冊內容或核准證據。
- `SEL-M4-003` 特別驗證機型邊界：LBNL Experimental 是 YCD150 12.5 噸，不能把 Precedent 3–10 噸使用手冊的濾網尺寸套上去。這 6 題仍是選型草案，組長須在凍結前逐題核對 PDF 頁面、意譯與答案 key，並確認不與 M4 locked test 重複。不能拿選型題宣稱實際維修建議已獲原廠核准。
- 18 題出自開發素材池；成為 selection 後，不得再用來調整 prompt／閾值。10/18 的模組 locked test 必須保持獨立。

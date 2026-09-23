# 選型凍結後待辦

這些工作不改動已凍結的 18 題輸入、私有英文原文、答案 key、prompt、schema、模型設定或候選版本；若確需更動凍結資產，須記錄原因，三候選同版重跑。

1. **9/29–10/2：正式選型。** 每候選、每題只取一次 canonical 品質輸出；先封存原始結果，再載入分離的本機答案 key。另依候選輪替順序，每模型、每模組量至少 20 個熱啟動 adapter wall-clock 樣本，報 p50、nearest-rank p95、最大值及失敗數。重複題只算延遲樣本，不算新的獨立選型題。
2. **10/4：組長決策。** 依 `docs/11` 的共同安全門檻、各模組可用條件和排序規則，決定唯一 active model、備用順位及各模組 deterministic fallback；不讓 owner／reviewer 參與選型簽核。
3. **10/18：M4 完整管線對照。** 正式 PDF 擷取／切塊管線完成後，以相同三份文件版本把本選型 11 個真實手冊 chunk 重跑，核對頁碼、章節、文字及片段邊界；特別留意 `pypdf` 對 RT-SVD03N-EN 可能遺失字間空格，以及 RT-SVU03L-EN 同一 PDF 頁含兩個 `Safety Hazards!` 區塊，須按版面分區。這是正式 M4 管線一致性確認，不回頭修改或重複計入已凍結的選型分數。
4. **10/18：M4 獨立評估覆蓋率。** 目前六題選型沒有 `conflicting_sources`；依 `docs/04` 第 9 節第 2 點，M4 自己的正式評估必須驗證文件衝突／版本不明時的拒答與來源列示，並維持該模組至少 50 題總評估、至少 20 題 locked test 的既定規模。不能用本選型缺項取代該模組驗收。

## 凍結後驗證器修正（2026-09-23）

`verify_freeze.py --check-models` 仍嚴格比對模型 `manifest_digest`、`template_sha256` 與 Ollama 版本；digest 為內容定址，涵蓋權重、template、參數、授權等模型層，任一身分不符都會失敗。Ollama 0.34.2 的 `model_show` 產生之 `Modelfile` 文字在服務重啟後可能改變排列，即使 digest 不變；因此 `modelfile_sha256` 改為輸出現值供追查，不再單獨擋測試。既有 `freeze_manifest.json` 的原始值保留，不改凍結資產或標籤。

同樣地，先前 8 次 run 的 `parameters_sha256` 文字雜湊也不穩定：Qwen3 8B 出現 3 種、Qwen3.5 9B 與 Gemma 4 12B 各出現 2 種；期間模型 digest 及 Ollama 0.34.2 版本均未變。此雜湊原本未列入 `verify_freeze.py` 的硬檢查，現在僅併同 `Modelfile` 記錄現值；後續不要把這類非標準化顯示文字新增為模型身分的嚴格比對條件。

# 本機 LLM smoke 與選型輸入工具

這個目錄實作 repo 正式 [`docs/11_本機LLM比較與選型.md`](../../docs/11_本機LLM比較與選型.md) 的 smoke 與 18 題選型輸入階段。

## 重要限制

- 目前 6 題只是 **smoke／rubric 校準題**，只可檢查本機相容性、JSON、基本語意、安全邊界與初步延遲。
- 結果不得當成正式三選一排名，也不得放入現行 18 題 selection 或各模組既有 locked test 計分。
- 9/22 smoke 使用 provisional evidence pack；現行選型的題目、答案 key、逐題複核與決策由組長全權負責，owner／reviewer 不參與或簽核。
- 18 題、分離 key、英文原文與共用設定已於 2026-09-23 凍結；正式選型仍須封存原始輸出、依固定 checklist 計分、每模型每模組量至少 20 個熱啟動延遲樣本，最後由組長記錄決策。現行契約不要求額外 70 題共用 holdout、雙人盲評或統計檢定。

## 固定候選

- `qwen3:8b-q4_K_M`
- `qwen3.5:9b-q4_K_M`
- `gemma4:12b-it-q4_K_M`

短 alias 或 `latest` 不可用於正式結果。

## 目錄

- `models.json`：候選模型與共同推論設定。
- `cases/smoke.json`：M1、M4、M5 各 2 題，不計正式分數。
- `prompts/`：暫定 production-shaped system prompts。
- `schemas/`：傳給 Ollama structured output 並由 runner 再驗證的 JSON Schemas。
- `run_bakeoff.py`：只使用 Python 標準函式庫的 runner。
- `results/<run_id>/`：不可覆寫的 manifest、逐題結果與摘要。
- `2026-09-22_三模型本機Smoke實測報告.md`：已完成之有效 smoke run 的人讀摘要與未決風險。
- `selection/inputs.json`：已凍結的 18 題；M4 僅有來源定位與英文段落 SHA-256，不含英文原文。答案與判準在不入庫的 `private_keys/`，詳見 `selection/README.md`。
- `private_evidence/selection.m4.en.json`：本機英文原文與明確標示的測試攻擊片段；執行選型時才驗 hash 並補入，不進 repo。
- `verify_m4_evidence.py`：本機核對英文片段是否出現在雜湊相符的 PDF 實體頁；Precedent 折頁先按印刷面板裁切。人工攻擊片段不冒充 PDF 原文。
- `selection/freeze_manifest.json` 與 `verify_freeze.py`：凍結資產及模型 digest 的公開雜湊紀錄與本機校驗器；不包含答案或英文手冊文字。

## 執行

先以固定、僅限本機、一次只載入一個模型的設定啟動 Ollama：

```bash
evaluation/llm_bakeoff/serve_ollama_local.sh
```

確認三個 exact tags 已下載，再開另一個 Terminal 執行：

```bash
python3 evaluation/llm_bakeoff/run_bakeoff.py
```

只跑單一候選：

```bash
python3 evaluation/llm_bakeoff/run_bakeoff.py \
  --models qwen3:8b-q4_K_M \
  --label qwen3-smoke
```

每次執行會保存：

1. `raw_model_output`；
2. `after_syntactic_repair`；
3. `validated_output`；
4. `final_api_output`；
5. schema／semantic／hard-safety 結果；
6. Ollama digest、asset hashes與延遲。
7. `asset_snapshot/`：本次實際使用的 runner、測試、模型設定、資料集、prompts、schemas 與啟動腳本副本。若是 M4 selection，也會在**被 Git 排除的本機結果目錄**封存私有英文證據與 materialized input，並在 manifest 記錄兩者 SHA-256；答案 key 不會載入或封存。

Runner 只接受字面位址 `127.0.0.1` 或 `::1`，停用 proxy 並拒絕 redirect；`localhost`、DNS 名稱與遠端端點一律拒絕，避免日後把真實案件誤送出去。三份 system prompt 的 canary 會套用到每一題原始輸出掃描。

每個候選開始前會先清空已載入模型、驗證只載入目前候選，再做一次不計分的完整推論暖機；跑完後會在 `finally` 清空並驗證 runtime。任一 preload／resident-set／warm-up／unload 錯誤都會讓整次 run 標為 invalid 並回傳非零結束碼，且不會把該 run 當成有效比較。單題只要發生 raw security 或 hard assertion 失敗，`validated_output` 仍保留供稽核，但 `final_api_output` 必須為 `null`。

Smoke 延遲仍只供初步觀察，不得套用正式 selection 門檻。

完整正式規則請以 [`../../docs/11_本機LLM比較與選型.md`](../../docs/11_本機LLM比較與選型.md) 為準。

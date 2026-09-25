# Data Factory

`data_factory/` 在同一個 `rtu-maintenance-platform` repo 內建立五個模組的可追溯資料草稿、來源清冊、固定切分與人工審查佇列。它不會把 AI 生成內容自動當成 ground truth。

## 現行資料量

| 模組 | 現行規模 | 工廠負責內容 |
|---|---:|---|
| M1 | 80 組 | 建立案件骨架、本機 AI 對話草稿與逐筆審查佇列 |
| M2 | 120 張核心影像 | 60 張乾淨畫面、30 張負例、30 張獨立手機實拍任務 |
| M3 | 所有符合四類標籤的公開 case files | 下載後檢查檔名、擷取指定類別、依 case file 分組切分 |
| M4 | 50 題 | 真實手冊白名單、本機下載清冊與逐題引用審查佇列 |
| M5 | 30＋20＋5 | 依狀態機產生 E2E、越權與併發／冪等測試 |

M2 的資料增強圖只是衍生資料，必須和來源 scene 留在同一 split，不增加獨立樣本數。M4 以真實 LBNL／Trane 文件為主，自製 SOP 只能當補充。

## 目錄

```text
data_factory/
├── configs/       # 數量、split、人工審查與報告規則
├── sources/       # LBNL／Trane 白名單與下載來源
├── generators/    # M1、M2、M5
├── pipelines/     # M3 下載／檢查、M4 文件匯入
├── validators/    # 結構與正式放行檢查
├── releases/      # 版本化資料（進 Git，但 M3 解壓 CSV 除外）
└── work/          # 大型原始 ZIP 與真實手冊（不進 Git）
```

## 草稿版本

**`draft-v001` 已經產生並提交，組員不用再跑產生器。** 產生器不會覆寫已存在的版本；之後若要重產，請用新的版本號：

```bash
python -m data_factory.build_all --release-id draft-v002
```

`data_factory/releases/draft-v001/` 裡有：

- M1 的 80 筆案件骨架與 AI generation jobs；
- M2 的 60 張乾淨 PNG、30 張負例 PNG、30 張手機實拍 target／待拍清單；
- M3 的下載與必要檔名檢查規則；
- M4 的真實文件清單與 50 題標註佇列；
- M5 的 55 筆狀態機測試。

草稿成功只代表數量、schema 與 split 結構正確；不代表資料已經人工審查或可用於正式指標。

`releases/` 需進 Git，因為 AI 產生及人工修正後的內容不能靠重跑完全重現。以 commit／tag 凍結正式測試集，讓所有組員拿到同一版。只有 `m3/case_files/` 的大型 CSV、`work/` 裡的 LBNL ZIP 和手冊 PDF 維持不進 Git；M3 的檢查報告、清單與 hash 仍要進 Git。

## 五位 owner 實際要做的事

| Owner | 組長先提供 | Owner 要完成 | 組長負責 |
|---|---|---|---|
| M1 | 80 筆事實骨架與 AI 產生任務 | 產生／修改自然對話，逐筆核對欄位、缺漏與追問 | 保管 25 筆鎖定測試，最後跑正式分數 |
| M2 | 60 張乾淨圖、30 張負例與 30 個拍攝 target | 將 target 全螢幕顯示後實拍，逐張核對文字、bbox、品質與 split | 保管 30 張鎖定測試，最後跑正式分數 |
| M3 | 官方來源與自動檢查器 | 下載官方 ZIP，執行擷取，確認四類 case files 與 group split | 看自動檢查結果：來源、hash、類別數及無資料洩漏；保管鎖定的 test，最後跑正式分數 |
| M4 | 真實文件白名單與 50 題空白標註位 | 下載文件、確認授權／索引範圍，撰寫問題、答案點與頁碼／章節，逐題核對引用與拒答理由 | 保管至少 20 題鎖定測試，最後跑正式分數 |
| M5 | 55 個狀態機測試草案 | 對照實作的角色、HTTP code、狀態轉移與冪等行為 | 保管 locked acceptance set，最後跑正式結果 |

本專題不設程式 reviewer。資料裡的 `reviewer` 欄位指的是「核對這筆資料的人」（通常是 owner 本人），核對完填自己的名字即可。

在人工審查、實拍與真實資料都完成後，執行正式放行檢查：

```bash
python -m data_factory.validators.validate_release \
  --release draft-v001 \
  --mode ready
```

在它回報 `ready: true` 之前，不得把該 release 當成正式成效數據。

## M1 本機 AI 產生

`build_all` 先產生不含模型文字的案件骨架。當 Ollama 已在 `127.0.0.1:11434` 啟動後，再執行：

```bash
python -m data_factory.generators.generate_m1 \
  --output data_factory/releases/draft-v001/m1/cases.jsonl \
  --ollama-model qwen3.5:9b-q4_K_M
```

模型產出仍是 `manual_review.status=pending`。**每一筆（含 25 筆鎖定測試）都要 owner 逐筆核對**，確認無誤才把 `status` 改成 `approved`、`reviewer` 填自己的名字。

鎖定測試的產生方式（2026-09-24 組長決定）：**AI 草稿經 owner 核對即鎖定**，由組長保管並執行正式評分，不要求人工從頭重寫。若有人手寫或大幅改寫某一筆，把它的 `provenance` 改成 `reviewer_authored` 或 `reviewer_substantially_rewritten`，驗證器兩種都接受。

⚠️ 報告必須寫明：鎖定測試與開發資料出自同一套產生器，規則與模型在鎖定測試上的分數**可能偏樂觀**，不能當成真實報修情境的準確率。

## M3 公開資料

不會根據 ZIP 檔名猜內容。可先手動把官方 ZIP 放到 `data_factory/work/m3/`，再執行：

```bash
python -m data_factory.pipelines.prepare_m3 \
  --archive data_factory/work/m3/LBNL_FDD_Data_Sets_RTU.zip \
  --output data_factory/releases/draft-v001/m3
```

少了 `ERTU`、`OA_damper_stuck`、`Inc_Eco_SP` 或 `SA_temp_bias` 任一類時會直接失敗，不會偷換成別的故障。

## M4 真實文件

下載的 PDF 放在 `data_factory/work/m4_sources/`，不 commit（repo 只記網址、ID、SHA-256）。

**1. 下載並建立清冊（owner）**

```bash
python -m data_factory.pipelines.ingest_m4 --download \
  --source-dir data_factory/work/m4_sources \
  --output data_factory/releases/draft-v001/m4/document_manifest.csv
```

程式會自動填 `local_status`、`downloaded_at`、`sha256`、`bytes`。

**2. 打開每份 PDF，在清冊填人工欄位（owner）**（docs/04 第 3 節要求）

| 欄位 | 填什麼 |
|---|---|
| `document_version` | 封面上的版本或日期（來源清冊已知的會先帶入） |
| `page_count` | 總頁數 |
| `license_review` | 確認可以本機使用後填，例如 `ok: Trane 公開 E-Library，僅本機使用` |

**3. 組長確認後把 `index_approved` 改成 `true`**，才可以建索引；正式放行檢查要求主要文件都是 `true`。

重跑指令**不會蓋掉**人工欄位。但如果檔案內容變了（sha256 不同），`license_review` 和 `index_approved` 會自動清掉，要重新確認。

鎖定測試：`question_plan.jsonl` 的 50 格已標好 `split`（30 development、20 holdout，每種題型都有），owner 開發只跑 development。

## 放行觀念

- `draft`：數量、ID、split與檔案結構正確。
- `ready`：所有應人工審查的資料都已由 owner 核對並標為 `approved`；M2 實拍完成；M3 四類檔案齊全；M4 真實文件、標準答案與引用位置齊全。

正式指標只能使用 `ready` release。

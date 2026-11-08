# 08｜排程與驗收 Gate

> 執行期間：2026-09-22（二）至 2026-11-10（二）  
> 核心功能完成／凍結：2026-10-25（日）  
> 發表：2026-11-10（二）

本排程維持五個業務模組、共同整合與核心交付物；資料規模依 2026-09-23 凍結決策執行。它把「完成」拆成有證據的 Gate，讓問題在 10/25 前暴露；10/26 起只允許修錯、穩定、備援、簡報與演練，不新增核心功能。

## 1. Gate 判定方式

每一 Gate 必須同時符合：

1. owner 提供表列 artifact；
2. 契約測試通過，且結果可由 commit／release manifest 追溯；
3. 組長確認不破壞其他模組與 `main`；
4. 口頭報告、截圖或「我的電腦可以」不能單獨算通過。

Gate 結果只有：`PASS`、`PASS_WITH_P2`、`FAIL`。有 P0 或 P1 一律不得標示 `PASS`。

## 2. 日期總表

| Gate | 期間／截止 | 目標 | 放行結果 |
|---|---|---|---|
| G0 分工鎖定 | **組長公布分工時** | 組長私下詢問志願後指派五位 owner，公布在 repo；不填志願單、不簽名 | 五題均有唯一 owner，且不得換題 |
| G1 契約與骨架 | **分工後 3 天內**（共用資料庫等基礎建設：組長最晚分工後第 4 天） | 各模組 mock API 通過自動檢查；共用骨架與自動檢查已建立；LLM 選型已於 2026-09-23 完成 | 五個模組都有可呼叫的 mock；共用資料庫與 Demo 帳號可用 |
| G2 Baseline／測試集鎖定 | **分工後第 1 週** | 每題最簡可用非 AI baseline、API、獨立頁面與初始指標；各模組測試集鎖定（模型順位已於 2026-09-23 鎖定，見 `11` 第 8 節） | Golden Case 可用 baseline 穿過五個模組；各模組測試集之後不得更動 |
| G3 AI v1 | **分工後第 2 週** | 使用鎖定模型完成 AI 方法、量化比較、失敗分析與第一輪真實串接 | 五題皆有可測 AI v1，不只 notebook |
| G4 全流程／Mac | **分工後第 3 週** | 真實實作 E2E、第一次完整 Mac Golden Case、LINE 雙路徑與安全反例 | Mac 無 GPU 節點依賴可完整結案 |
| G5 功能凍結 | **G4 之後至 10/25** | 完成全部核心 DoD、最終指標、文件、manifest、備援與正式 tag | 10/25 P0＝0、P1＝0；功能正式凍結 |
| G6 穩定與講稿 | **10/26–11/1**（功能凍結後第 1 週） | 只修錯與穩定；個人講稿、整合旁白、第一次全長彩排 | Release Candidate 1 可重現 |
| G7 最終放行 | **11/2–11/8**（發表前 1 週） | 正式 Mac 壓力重跑、兩次全長彩排、離線包與預錄備援 | Final release 鎖定，P0＝0、P1＝0 |
| 展前封存 | **11/9**（發表前一天） | 最後 smoke、充電、複製只讀備份、凍結環境 | 除 P0 外不再改碼 |
| 正式發表 | **11/10** | 36 分鐘正式內容＋4 分鐘緩衝 | 主流程 live local demo 完成 |

10/25 功能凍結與 11/10 發表是固定日期；G1～G4 以組長公布分工那天起算。若分工延後，G2～G4 仍須在 10/25 前完成，由組長壓縮各週期限。

## 3. 各 Gate 驗收清單

### G0｜分工公布：選題與責任鎖定

- [x] 組長私下口頭詢問志願（只當參考），直接指派五題 owner，組長自己也負責一題。
- [x] 分配結果公布在 repo（README 或 GitHub issue）；公布後 owner 不得更換。
- [x] 建立私有 repo 與 issue／board。

證據連結／備註：9/29 在 `tasks/README.md` 公布分工（`df8e74e`）；GitHub 看板「RTU 維運平台進度」https://github.com/users/jingwenliu0113-afk/projects/1（組長每天檢查 PR 後更新）。

### G1｜分工後 3 天內：契約、mock 與共同骨架

共同部分（組長；共用資料庫、Docker 與 Demo 帳號最晚在分工後第 4 天完成，因為 M4、M5 在分工後第 1 週結束前就要用到）：

- [x] FastAPI＋Jinja2＋Bootstrap 骨架在 Mac 啟動。
- [x] Docker Compose 可啟動 PostgreSQL／pgvector（網站與 Ollama 直接在電腦上執行，見 `06` 第 2 節）。
- [x] OpenAPI 固定 `/api/v1`、共同 envelope、錯誤格式與五模組 endpoint。
- [x] 第一版 migration 建立 `case_id` 及共同核心表；seed 可重建。
- [x] 本機 Demo 帳號／角色與 state machine 測試骨架完成。
- [x] LLM 選型的準備與凍結已於 2026-09-23 完成（見 `11` 第 8 節）：三個 exact Q4_K_M 資產的 digest、授權備註與離線載入檢查，以及 6 題 smoke set、18 題 selection set、分離 answer key、逐題 rubric、共同 prompt policy、JSON schemas、執行順序與評測 harness；不另建 70 題共用 holdout。
- [x] `.env.example`、secret 排除、branch／merge 規則與 GitHub Actions 自動契約測試完成。

每位 owner（對應步驟清單第 1 步）：

- [x] 契約列出的端點都有 API mock（回傳假資料），並通過自動檢查。

證據連結／備註：正式 Mac 啟動、Mac 檢查全部通過（`python -m app.common.smoke`，`3fdad54`）；API 規格檔 `docs/openapi.json`（`1267d51`）；migration 001～004 與 seed（`0ac0f3e`、`c93284e`）；Demo 帳號（`102474c`）、狀態機測試（PR #2）；GitHub Actions 每次都跑契約測試。免費的私人 repo 不能設 branch protection，改在 `tasks/README.md` 寫明一律開 PR、不直接推 main。Docker Compose 只啟動資料庫（`docker-compose.yml`），網站和模型在 Mac 上直接跑（組長 9/29 決定）。各模組第 1 步的 mock：M1 PR #23、M2 PR #19、M3 PR #12、M4 PR #10、M5 PR #1，都已合併、自動檢查通過（10/6 核對後打勾）。

### G2｜分工後第 1 週：可執行 baseline 與測試集鎖定

- [x] 各模組測試集（holdout／locked test／test manifest）已鎖定，之後不得更動，也不得用來調整。（10/10 核對：M1 holdout 25、M2 holdout 30（#32 已合併）、M3 test 13 檔、M4 holdout 20 題、M5 holdout 20 情境，都在 `data_factory/releases/draft-v001`）
- [x] 每位 owner 固定 request／response schema、欄位型別、錯誤、timeout 與 fallback。（`docs/openapi.json`＋`tests/contract` 自動檢查；M2 的逾時／失敗處理是第 6 步，還沒做，見 G4）
- [x] 每位 owner 建立至少一個成功、一個失敗、一個邊界 test fixture，並寫明資料來源、baseline、AI 方法、指標、三種預期失敗案例與風險。（10/10：測試都有（M1 15、M2 17、M3 12、M4 7、M5 10 個測試檔）；失敗案例與風險 M1、M3、M5 的 REPORT 有。10/11：M2 REPORT（#63：資料、方法、指標、4 類失敗案例、限制）、M4 REPORT（#66、#76：12 個失敗案例、限制）都合併了 → 打勾）
- [x] 五個 mock module 可共享同一 `case_id` 走到 `CLOSED`。（`tests/e2e/test_golden_case_flow.py`：M1 真 API（#68）、M3／M4／M5 真 API，同一 case_id 走到 CLOSED；M2 仍略過）（→ 10/11：M2 也改真 API——上傳 Golden 照片、辨識、人工確認，五個模組同一個 case_id 走到 CLOSED）
- [x] 五個非 AI baseline 均能從 API 執行，不只存在 notebook。（M1 規則版＝正式 API；M2 Tesseract baseline `POST /evidence/{id}/ocr`（#32、#34）；M3 規則版 `POST /fault-analyses`；M4 規則版 `POST /knowledge-queries`；M5 規則版草稿）
- [x] 五個獨立頁面可輸入 fixture、顯示輸出、信心／證據及錯誤。（`/demo/intake`、`/demo/evidence`（#34、#61）、`/demo/fault-analysis`、`/demo/knowledge`、`/demo/supervisor/work-orders`；`tests/common/test_web.py` 檢查導覽與版型）
- [x] baseline 測試集、評估腳本與第一版量化結果可重跑。（M1 `evaluate.py`、M3 `pipeline/evaluate.py`、M4 `evaluate.py`、M5 `compare.py` 可重跑；M2 `evaluation.py`（#63）10/11 已合併 → 打勾）
- [x] 成功與錯誤 envelope 全數通過契約測試。
- [x] 使用 baseline 的 Golden Case（可先用草稿版 fixture）可從建立案件走到主管結案。（`tests/e2e`，10/10 Mac 整套 1666 passed；M2 步驟略過）（→ 10/11：M2 不再略過）
- [x] Mac 進行輕量啟動、API、DB、資產路徑檢查。
- [x] 三模型 bake-off 已於 2026-09-23 在同一正式 Mac、同一凍結測試集完成並記錄於 `11` 第 8 節：active `gemma4:12b-it-q4_K_M`（M4、M5）、備用 `qwen3.5:9b-q4_K_M`、`qwen3:8b` 淘汰、M1 走 deterministic fallback；exact tag 與 digest 已鎖定，不使用 `latest`。同一時間只能有一個 current active model。
- [x] 組長（可用 AI）完成共用 LLM 介面 `app/common/llm.py`（timeout、schema 驗證、fallback 切換），供 M4、M5 在 G3 使用。

證據連結／備註：Mac 檢查全部通過（9/29，`3fdad54`）；`app/common/llm.py`（`a296fa3`）；Golden Case 流程測試骨架 `tests/e2e/test_golden_case_flow.py`（`26254fd`，M1 先用替身、M2 先略過，等各模組的 baseline 接上）。

10/6 核對：成功／錯誤 envelope 由 `tests/contract` 自動檢查所有掛上主程式的 API，main `2dd134c` 自動檢查 1203 passed → 打勾。其餘沒勾的原因：
- 測試集鎖定：M1、M3、M4、M5 已鎖定；M2 的照片在 PR #32（10/9 已合併，兩張負例重拍完成）→ 10/10 打勾。
- schema／timeout／fallback 固定：M2 的失敗處理（第 6 步）還沒做。
- 三種 fixture 與資料來源、預期失敗案例、風險的說明：M2、M4 的 README 還沒寫失敗案例。
- 同一個 `case_id` 走到 `CLOSED`、Golden Case 走到主管結案：`tests/e2e` 已能走到結案；M1 在 10/10 改成呼叫真的 API（建立案件 → 照追問回答 → 送出分析），只剩 M2 略過（等 M2 把照片寫進共用 evidence 表）。
- 五個 baseline 從 API 執行、五個獨立頁面、baseline 評估可重跑：M2 的 baseline 和頁面在 PR #32、#34（10/9 已合併，頁面 #61 接進主程式）→ 前兩項 10/10 打勾；評估腳本在 #63 還沒合併。

### G3｜分工後第 2 週：AI v1 與真實串接

- [x] M4、M5 透過同一 internal adapter 使用 `11` 第 8 節選定的 active model（`gemma4:12b-it-q4_K_M`），共用 timeout、schema 驗證與 deterministic fallback；M1 依 `11` 第 8 節走 deterministic fallback，不載入 LLM（`app/common/llm.py` 只准 m4、m5、web；10/10 核對）。同一時間最多載入一個生成式 LLM。
- [x] 組長將 `golden_case_001` 的文字、圖片、LBNL 片段、RAG 文件及預期結果定稿並記錄雜湊；之後不得為配合新模型臨時替換。（→ 10/17：M2 負責人 10/16 在 #105 確認步驟 3 後定稿 `final-1`，`golden_case.json` SHA-256 `bd2aaf457fc34e7e3dfb8b72ef9302794938a0f16715e766b6676c5a4f6fb954`；素材雜湊在它的 `assets`）
- [x] M1 完成欄位抽取、完整性判斷與追問，和 baseline 比較。（#57、#62 已合併；REPORT 表 1、表 2；鎖定測試 10/10 跑過：三項未達門檻、照實報告，見 M1 REPORT 最後一節）
- [x] M2 完成影像前處理、OCR、品質拒辨與人工確認，和 baseline 比較。（#63 10/11 已合併：品質檢查 quality-v4、找螢幕與轉正增強、信心門檻 thr-v3、警報衝突 gate-v2，沒把握回 needs_review、照片不好回 needs_recapture；人工覆核頁 #34、#61；REPORT §2 跟 baseline 用同一批 development／validation 比較。警報碼、CER、讀值三項未達門檻，holdout 還沒跑）
- [x] M3 完成三類故障＋正常／無法判定、資料分組切分、信心與解釋，和 baseline 比較。（#53 已合併；正式 test 10/7：規則版 0.423／AI 0.365 都未達 0.70，組長核定照實報告、規則版正式、AI 第二意見）
- [x] M4 完成 embedding、檢索／重排、引用與拒答，和 baseline 比較。（#52 已合併；10/10 Mac 正式設定四項達標：引用正確率 0.953、引證完整率 1.0、重點涵蓋率 0.808、p95 18.3 秒；holdout 20 題還沒跑）（→ 10/10 #65、#66 合併後重測 0.965／1.0／0.808、p95 18.6 秒；holdout 20 題只跑一次、六項達標，#76）
- [x] M5 完成受限 Agent／規則 baseline 比較、工具白名單、schema 驗證與 state machine。（#7、#56 已合併；REPORT §5 的比較是 9/26 舊上游，M2 接上後要重跑）
- [x] 每題至少記錄三個失敗案例；不能只挑成功案例。（10/11：M1 `FAILURE_CASES.md`、M2 REPORT §4（4 類）、M3 REPORT §4、M4 REPORT §7（12 個）、M5 REPORT §6）
- [x] 每題輸出版本、處理時間、證據與 `needs_human_review`。（共同 envelope，`tests/contract/test_envelope.py`）
- [ ] 真實 LINE webhook 能建立非敏感案件；本機模擬器走相同 normalization layer。
- [x] 第一輪五個真實模組串接完成，禁止再用 mock 假裝 AI v1。（10/11：`tests/e2e/test_golden_case_flow.py` 五個模組都呼叫真的 API，同一個 case_id：M1 報修 → M2 上傳照片、辨識、人工確認（#85 寫進共用資料庫）→ M3 分析 → M4 查手冊 → M5 用這四筆產生建議、照建議建立草稿（草稿引用四筆紀錄）→ 結案。M4 在自動檢查上用合成迷你手冊（手冊 PDF 不放 repo）；用真手冊的完整一次在正式 Mac 跑，見 G4）

證據連結／備註（10/10 核對）：沒勾的原因——Golden Case 仍是草稿（等 M2 #63 確認 E23、M4 用 Golden 流程確認 Q-001）；M2 改良版在 #63 待修；失敗案例 M2（#63）、M4（REPORT 還沒有）未齊；真實 LINE 官方帳號還沒實測（模擬器與同一 normalization 有，`app/modules/intake/line.py`）；M2 照片還存檔案、沒寫共用 evidence 表，所以「五個真實模組串接」還差 M2。

10/11 更新：M2 改良版（#63）、M4 失敗案例（#66、#76）合併 → 「M2 完成…和 baseline 比較」「每題三個失敗案例」打勾。Golden Case 的 pending 只剩 M2（M4 10/11 在正式 Mac 用 Golden 流程確認：Q-001 引用第 64、144 頁、Q-041 拒答）；10/11 用 M2 改良版讀 Golden 照片，沒把握的都不輸出、交人工，但預期值一個都沒讀到。「五個真實模組串接」仍差 M2 寫進共用 evidence 表。

### G4｜分工後第 3 週：第一次完整 E2E 與 Mac 驗證

- [x] 正式 Mac 不連 5070 Ti／5080，獨立跑完 Golden Case。（10/11 `python -m app.common.golden_run`：真手冊索引、本機 Gemma、本機 Tesseract，五個模組同一個 case_id 走到 CLOSED，22 項全部通過、53 秒，結果 `reports/golden_case/liujingwendeMacBook-Pro.local-20261011T230030.json`；Golden 還是草稿，M2 第 3 步預期等閔暄確認）（→ 10/12：組長發現草稿漏傳說明和安全提醒、原本的檢查沒抓到；工具修正、新增兩項檢查後再跑一次 24 項全過 `reports/golden_case/liujingwendeMacBook-Pro.local-20261012T002119.json`）
- [x] 真實 LINE 入口跑通一次並交棒內部 Web；斷網後由本機 LINE 模擬器完成相同入口交棒，再由內部 Web 跑完整案件。（10/17 真 LINE 手機開始報修→內部 Web 接續；10/18 同一案件結案通知送到手機、手機查詢回已結案；10/18 13:35 斷網後模擬器→內部 Web→結案 19／19。證據見 docs/09「LINE 備援」）
- [x] `reporter`、`supervisor`、`technician` 的權限與畫面正確。（各模組 tests 的角色測試、`tests/e2e` 的 403／401 檢查、整合頁只給主管與稽核；10/10 Mac 瀏覽器走 Golden 第 2 步）
- [x] 低品質圖片、缺欄位、低信心／未知故障、RAG 無證據皆安全 fallback。（10/11：M1 缺欄位 NEEDS_INFORMATION、M3 低信心 needs_human_review、M4 無證據拒答（10/11 Golden Q-041）、M2 低品質 needs_recapture（#63；10/11 Mac 讀 Golden 模糊照片要求重拍）；M2 寫進 evidence 表後，e2e 的反例要再跑一次）
- [x] 未授權核准、非法狀態轉移、重複 request 被拒絕並留下 audit log。（M5 `tests/test_state_machine.py`、`test_router.py`；`app/common/audit.py`＋資料庫 trigger 禁改刪）
- [x] 模型、索引、文件、seed 與 migration 可由 release manifest 定位。（10/18 `releases/v1.0-rc1/manifest.yaml`：commit、migration 001～010 與 seed 雜湊、資料集、M1～M5 模型與版本、M4 索引 rtu-kb-v2-8b27bab2、OpenAPI、環境與工具版本；待補 0、待填 0）
- [x] 整合頁顯示單一 `case_id`、時間線、各模組證據、人工核准與結案結果。（`/demo/cases/{case_id}`，`tests/common/test_integration_page.py`；10/10 加案件 AI 摘要 #67、#70）
- [x] 第一次完整 E2E 測試報告列出耗時、失敗點、trace ID 與 owner。（10/18 `reports/e2e/E2E測試報告_20261018.md`：golden_run 每一步補記 request_id／trace_id，`python -m app.common.e2e_report` 整理成報告；21 步各列負責人（tasks/README.md 分工）、耗時、HTTP 狀態、trace ID，加上各模組耗時與失敗點（這次 0 個，25／25）；來源結果檔 `reports/golden_case/liujingwendeMacBook-Pro.local-20261018T225605.json`。之前的 Golden 結果檔有耗時、沒有 trace ID，正式整理成報告是 10/18 第一次）
- [x] 依 `11` 第 7 節，用 M4、M5 各自不重疊的 locked test 與完整 endpoint 完成模型確認（M1 不使用 LLM），且正式 Mac 連跑 10 次 Golden Case；模型切換只可依預先排名與 switch log 執行。（10/11：M4 locked test 10/10 跑完、六項達標（#76）；M5 locked test、正式 Mac 連跑 10 次 Golden 還沒做）（10/11 23:18：正式 Mac 斷網連跑 Golden 10 次，10／10 通過，M4、M5 每次都用 Gemma；剩 M5 的 locked test）（→ 10/17：M5 鎖定組 9 案比較、完整 20 案鎖定驗收各只跑一次，Gemma 第一次合格 9／9、改用模板 0、量測項目通過，沒有換模（`app/modules/work_order/REPORT.md` 4.1、5.3，#118）。正式成績的版本沒做到 docs/05 第 10.2 節低信心措辭，10/18 #122 已合併防護 `m5-wording-guard-v2`，只用 development／合成資料驗證，沒有新的鎖定組成績。M1 正式流程仍不用 LLM；#121 的 AI 對照頁是獨立展示頁）

證據連結／備註（10/10 核對）：沒勾的原因——正式 Mac 完整 Golden Case 只差 M2（10/10 整套測試在 Mac 1666 passed，但 M2 略過）；真實 LINE 與斷網備援沒實測；安全 fallback 四項裡 M1 缺欄位、M3 低信心、M4 無證據都有，M2 低品質圖片在 #63；release manifest 草稿 `releases/draft-20261007` 把 M2 記成 mock-v0（產生器讀舊常數），要等 M2 真版本；完整 E2E 測試報告還沒寫；M4、M5 的 locked test 與正式 Mac 連跑 10 次 Golden 還沒做（M3 的 mac_smoke 10/8 連跑 10 次通過）。

10/11 更新：安全 fallback 四項都有了（M2 #63）→ 打勾。其餘照舊：完整 Golden 等 M2 寫進 evidence 表；manifest 的 M2：產生器 10/11 改成寫真正的辨識版本（組長選方案 A），下次產生 release 草稿才會寫入；完整 E2E 報告、M5 locked test、Mac 連跑 10 次 Golden 還沒做。

### G5｜10/25：核心全部完成與功能凍結

- [ ] 五個模組各自滿足個人契約及共同 DoD，無缺項。（10/18：五個模組都已交付、REPORT 齊；但 M1 三項、M3 指標未達，M2 首次正式四項未達，M5 正式成績的版本沒做到 docs/05 第 10.2 節——組長決定照實報告，見 docs/09 第 2、6 節；照實不勾）
- [x] 最終資料集／測試集、baseline、AI 方法、量化結果與誤差分析齊全。（10/18：五個模組 REPORT；資料集與版本見 `releases/v1.0-rc1/manifest.yaml` 的 datasets、models）
- [x] 每題至少三個真實失敗案例及可展示 fallback。（G3 已核對：M1 `FAILURE_CASES.md`、M2 REPORT §4、M3 REPORT §4、M4 REPORT §7、M5 REPORT §6；fallback 見 docs/09「低信心／缺資料時會轉人工」）
- [x] unit、contract、integration、E2E、Mac smoke 全數通過。（v1.0-rc1：GitHub Actions `ad4c3a4` 2586 passed／0 failed；Golden 25／25（#127）；斷網完整流程 19／19（#125）；10/18 Mac smoke 全過）
- [ ] OpenAPI、migration、seed、README、角色權限、audit log 均與 release 一致。（10/18：契約測試核對 OpenAPI、清單記 migration／seed／OpenAPI 雜湊、角色權限有測試；但 M1 的安全事件沒進 audit_logs，是已知限制，照實不勾）
- [x] release manifest 的 Git、資料、模型、文件、索引、容器與環境版本完整。（10/18 `releases/v1.0-rc2/manifest.yaml`：產生器補 LLM 欄位（#129）後在 main `db842c2` 產生，待補 0、待填 0；M4 提示詞版本／雜湊、M4 與 M5 的 schema 雜湊、量化、換模紀錄都有，用真模組重算、跟 Ollama 實際 digest／量化、10/17 M5 鎖定驗收封存的方法設定比對全部一致；32 個檔案雜湊重算一致。`v1.0-rc1` 清單缺這些欄位，照留不改）
- [x] M4、M5 的 active model full digest 已鎖定且兩模組一致（G4 確認時若改用備用模型或 fallback，以最終結果為準）；M1 的 deterministic fallback 版本已寫入 manifest；10/25 後禁止換模。（v1.0-rc1、v1.0-rc2 清單 `models.llm.digest` 完整 64 碼、M4／M5 同一個；M1 rule／baseline／LINE 規則版本已寫入）
- [x] 真實 LINE 與本機備援均驗收；LINE 中沒有公司機密。（10/18：真 LINE 與斷網備援都實測過、LINE 只送案件代碼／狀態／內部連結，見 G4 與 docs/09「LINE 備援」「LINE 隱私」）
- [ ] Mac 有完整離線資產、可回復 tag 與第二份受控備份。（10/18：離線資產齊、tag `v1.0-rc1`、`v1.0-rc2` 已建；第二份備份在本機做好並核對（逐檔雜湊、三個資料庫試還原；含兩個 tag 的 git bundle），**Google Drive 待上傳／待核對**，核對完才勾）
- [x] P0＝0、P1＝0；所有已知 P2 有 owner 與是否修復的決定。（v1.0-rc1 清單 `p1_p2`：P0 0、P1 0、P2 0；共用 llm.py 網址錯誤 #124 已修）
- [ ] 建立 `feature-freeze-2026-10-25` tag。

10/25 之後不得新增核心功能、替換整套架構或擴充第二產業 demo。工作不因此減少；未完成核心項目代表 Gate 失敗，owner 仍須完成並接受恢復管理。

證據連結／備註：10/18 以 `v1.0-rc1` 核對，manifest 那格改以 `v1.0-rc2` 清單核對——已勾 7 項；未勾 4 項：五個模組的指標未達（照實報告）、audit log 已知限制、第二份備份 Google Drive 待上傳／待核對、`feature-freeze-2026-10-25` tag（10/25 建）。總表與最終驗收紀錄見 docs/09 第 3、6 節。

### G6｜11/1：穩定、敘事與第一次全長彩排

- [ ] 只接受 P0／P1 修復、必要穩定性修正與經核准的低風險 P2。
- [ ] 每位 owner 完成自己的技術說明、指標解讀、失敗案例與商業價值講稿。
- [ ] 組長完成開場、跨模組串場、整合價值、結論與時間控制。
- [ ] 第一次 36 分鐘全長彩排完成；記錄每段實際時間。
- [ ] live local demo 失敗時的切換語句、本機 LINE 模擬器與預錄備援均演練。
- [x] Release Candidate 1 通過 Mac smoke 與完整 E2E。（10/18 `v1.0-rc1`：Mac smoke 全過、Golden 25／25（#127）、斷網完整流程 19／19（#125）、GitHub Actions 2586 passed）

證據連結／備註：10/18 `v1.0-rc1` 已建並通過 Mac smoke 與完整 E2E；講稿、全長彩排、備援演練還沒做（建議 10/31 第一次全長彩排，日期待組長定）。

### G7｜11/8：最終放行

- [x] 正式 Mac 連續三次從乾淨啟動跑完 Golden Case。（10/18 main `569f6bc`，產品程式跟 `v1.0-rc2` 一樣：每次新建資料庫→migration→seed→M4 模型核對→建索引→Golden，連跑三次都 25／25（36.6、32.7、31.3 秒；M2 Paddle 讀對、M4／M5 沒退回、稽核鏈驗證通過）：`reports/golden_case/liujingwendeMacBook-Pro.local-20261018T223418.json`、`…T223540.json`、`…T223656.json`。`v1.0-demo` 若改了程式要重跑）**11/7 重跑**：M3 #135～#140、M5 #138 改了程式，在 main `e7d9fb9`（`v1.0-demo` 清單的來源版本）同樣連跑三次，migration 含 011，三次都 25／25（53.2、32.4、30.4 秒；Paddle 預設、本機 Gemma、沒有 fallback）：`reports/golden_case/liujingwendeMacBook-Pro.local-20261107T181814.json`、`…T181953.json`、`…T182110.json`。**11/8 重跑**：#142 併入資料庫連線池，在 main `cb68b8d`（`v1.0-demo` 清單 11/8 破例重做後的來源版本）同樣連跑三次，三次都 25／25（46.6、30.8、30.9 秒；Paddle 預設、本機 Gemma、沒有 fallback）：`reports/golden_case/liujingwendeMacBook-Pro.local-20261108T154248.json`、`…T154419.json`、`…T154534.json`。
- [ ] 至少兩次全員全長彩排，內容控制在 36 分鐘內，保留 4 分鐘緩衝。
- [x] Final release tag `v1.0-demo`、manifest、測試報告與 rollback release 完成。（11/8：annotated tag `v1.0-demo` 物件 `8514b0c` → `2b2125d`（#143 合併；產品程式＝`cb68b8d`，#142 連線池）；清單 `releases/v1.0-demo/manifest.yaml`（來源 `cb68b8d`；11/7 版因併入連線池由組長核准破例重做，舊版在 `3210e8f`）；測試報告：GitHub Actions main `cb68b8d` 2793 passed、28 skipped，Golden 三次見 G7 第一格「11/8 重跑」；rollback＝`v1.0-rc2`）
- [ ] 投影片、影片、字型、轉接頭、電源、離線文件及只讀備份齊全。
- [ ] 關閉自動更新、通知與可能搶資源的程式；Demo 帳號與資料重置流程驗證。（10/18 Demo 帳號與資料重置已驗證：從第二份備份還原展示庫 25 張表筆數一致；8 個 Demo 帳號登入與角色正確，沒登入 401、不存在的帳號 404、自己填的角色被忽略，報修者／技師看不到整合頁（403）、主管／稽核看得到；Mac 檢查全過。從零重建由上一格三次 Golden 涵蓋。**關閉自動更新與通知要組長展示前做，照實不勾**）
- [ ] P0＝0、P1＝0；簡報聲明與量化結果相符，不誇稱真實企業 ROI 或現場驗證。

證據連結／備註：10/18 三次乾淨啟動 Golden 已預跑通過、Demo 帳號與資料重置已驗證（見上兩格）。`v1.0-rc2`（或 `v1.0-rc1`）可當 `v1.0-demo` 的 rollback；兩次全員彩排、備援錄影、`v1.0-demo` tag 與清單、第二份備份上傳 Google Drive 並核對、關閉自動更新與通知都待做。

### 11/9｜展前封存

- [ ] 最後一次 10–15 分鐘 smoke 通過。
- [ ] Mac、充電器、轉接頭、滑鼠／簡報筆與網路備援備妥。
- [ ] 正式 release 與備份可在無網路環境讀取。
- [ ] 除 P0 外不再改碼、升級套件、重建索引或更換模型。
- [ ] 全員確認 11/10 報到、順序、口令及備援切換責任。

## 4. Mac smoke 節奏

### 分工後第 3 週起每週 Mac smoke

從分工後第 3 週（G4）起，每週跑一次 10–15 分鐘 Mac smoke（`python -m app.common.smoke`）；這不是會議。由 E2E／備援負責人執行、owner 在失敗時處理自己的模組。

| 日期 | Release ID | 啟動 | DB／資產 | Golden Case | LINE 模擬器 | 結果／trace |
|---|---|---|---|---|---|---|
| 分工後第 3 週 |  |  |  |  |  |  |
| G4 之後至 10/25 |  |  |  |  |  |  |
| 10/26–11/1 |  |  |  |  |  |  |
| 11/2–11/8 |  |  |  |  |  |  |
| 11/9 |  |  |  |  |  |  |

## 5. 每人每週最低證據

- 每個實際開發日結束前推送當日可追蹤進度；每週至少三次有意義 commit。
- 每週更新：完成項目、下一項、風險、需要的共同介面決定。
- 至少附一項可驗證證據：測試輸出、指標檔、API response、畫面、資料版本或 release artifact。
- 不鼓勵拆碎或空 commit；未實際開發的日子不必假裝提交。

## 6. Gate 失敗處理

1. Gate 判為 `FAIL` 後，owner 在 24 小時內提出：根因、缺項、修復步驟、證據與新驗收時間。
2. 組長可立即停止 bonus、新實驗或非核心美化，並指定一位協作者。
3. 協作者協助排障、測試或介面，不接管 ownership；原 owner 仍負責實作、說明、驗收與 11/10 展示。
4. `main` 必須保留上一個可工作的 baseline；未完成版本留在 feature branch，不能破壞整合版。
5. 技術方法若不可行，可以更換；必須維持相同業務輸入、輸出、指標、核心成果與失敗分析。
6. 不得以 Gate 失敗為由換題、刪除模組、跳過 AI／baseline 比較或把責任轉給組長。
7. 若組長實質修改模組，owner 必須 review、重測，並在 README／簡報透明記錄貢獻。

## 7. P0／P1 放行規則

| 時點 | P0 | P1 | 可否合併／放行 |
|---|---:|---:|---|
| 日常 feature branch | 可暫存但必須有 owner | 可暫存但必須有 owner | 不得 merge 會觸發 P0 的版本；P1 需明確標記 |
| G4 完整 E2E | 0 | 可有已排程項目 | 僅供整合測試，不是正式 release |
| G5 10/25 freeze | **0** | **0** | 才可建立 feature-freeze tag |
| G6／G7 release | **0** | **0** | 才可作彩排與正式展示版 |
| 11/9 封存 | **0** | **0** | 除新發現 P0 外不再改動 |

P0／P1 定義以《06｜共同整合契約》為準。live LINE 失效但本機模擬器可完整完成流程屬 P1；本機備援也失效則為 P0。

## 8. 驗收紀錄總表

由組長依第 1 節判定並記錄，不另簽名。

| Gate | 自動契約測試 | 組長確認 | 結果 | 日期 |
|---|---|---|---|---|
| G0 |  |  |  |  |
| G1 |  |  |  |  |
| G2 |  |  |  |  |
| G3 |  |  |  |  |
| G4 |  |  |  |  |
| G5 |  |  |  |  |
| G6 |  |  |  |  |
| G7 |  |  |  |  |

## 9. 共同規則

全組遵守：10/25 是所有核心功能與整合完成日，不是開始整合日；10/26–11/8 只用於修錯、效能／安全／穩定性／重現性、fallback、文件、簡報與演練，不改功能、schema 或模型。11/8 建立 `v1.0-demo` 後僅 P0 可用新 patch tag 修補並重跑受影響測試與完整 Golden Case。題目一經分配不得更換，Gate 失敗也不轉移 owner 責任。本規則自組長公布分工起生效，不另簽名。

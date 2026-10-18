# M5 工單決策與結案

把 M1～M4 的結果整理成「等待主管核准」的工單草稿；主管核准、指派，技師作業、送驗，主管驗證後結案。
AI 只能**建議**，不能核准、指派或結案；每一步都寫進稽核紀錄（契約：`docs/05_工單決策人工核准與結案.md`）。

評估結果在 [REPORT.md](REPORT.md)。**2026-10-17 正式結果**：完整 20 案鎖定驗收**量測項目通過**（端到端 10／10、安全 10／10、
AI 建議＋草稿 p95 14.4 秒），**但正式成績的版本（沒有措辭防護）沒做到 docs/05 第 10.2 節**；鎖定組 9 案比較兩種方法都 9／9。
**10/18**：低信心措辭防護 `m5-wording-guard-v2` 已在 #122 合併，只用 development／合成資料驗證；正式成績仍屬於修正前的版本（REPORT 第 6 節第 8 點）。
開發組 38 份審核（AI 協助、由組長確認）規則版改 0 欄、AI 版改 9 欄（9.5%），AI 版沒有比規則版少改（REPORT 第 1 節）。

## 怎麼啟動

1. 照最外層 README 的「第一次使用」，把專案和共用資料庫跑起來（`docker compose up -d`、`python -m app.common.db migrate`、`python -m app.common.db seed`）。
2. 啟動網站：

   ```
   fastapi dev app/main.py
   ```

3. 另開一個終端機，放展示資料（每次新增 2 張等待主管核准的工單：一張資料齊全、一張上游有問題；模擬的 M1、M3、M4 結果會寫進共用資料表，工單引用的紀錄才查得到）：

   ```
   python -m app.modules.work_order.demo
   ```

   要看 AI 版的草稿，改成 `python -m app.modules.work_order.demo --ai`。要先開 Ollama；沒開的話，系統會自動改用固定模板。

4. 打開下面的頁面，在上方切換 Demo 帳號。

| 頁面 | 網址 | 給誰 |
|---|---|---|
| 主管工單 | http://127.0.0.1:8000/demo/supervisor/work-orders | 主管 |
| 技師工單 | http://127.0.0.1:8000/demo/technician/work-orders | 技師 |
| 整合頁（共用） | http://127.0.0.1:8000/demo/cases | 主管、稽核 |

## Demo 帳號

| 帳號 | 在 M5 可以做什麼 |
|---|---|
| 主管 A、主管 B | 產生決策建議、建立和修改草稿、核准、拒絕、退回補件、指派、驗證結案、退回重做 |
| 技師 A、技師 B | 只看指派給自己的工單；開始作業、填完工回報送驗 |
| 稽核 | 只能看：工單、稽核紀錄、整合頁 |
| 報修者 A、報修者 B | M5 的頁面不能用；看自己的案件狀態走共用案件頁 |
| Demo 管理 | M5 的頁面不能用 |
| 系統 Agent | 不能登入；AI 用這個身分產生建議、建立草稿（不能核准） |

## 怎麼測試

```
pytest app/modules/work_order/tests -q
```

- 包含 56 個情境（端到端 30、越權 20、重複送出 6）。要用資料庫的測試需要先 `docker compose up -d`；資料庫沒開時會略過，不會失敗。
- 測試一律用假的模型，不會連到真的 Ollama。
- 看狀態轉換、建立草稿花多久：`pytest app/modules/work_order/tests/test_timing.py -q -s`

**只在正式 Mac 上跑的**（要先開 Ollama：`sh evaluation/llm_bakeoff/serve_ollama_local.sh`）：

- 真的模型：`LLM_LIVE_TEST=1 pytest app/modules/work_order/tests/test_agent.py -q`
- 規則版和 AI 版比較：`python -m app.modules.work_order.compare`（結果存在 `comparison/`，一次一個檔）
- 規則版和 AI 版比較（真的 M1、M3、M4）：`python -m app.modules.work_order.real_compare --split development`（要另開一個資料庫，說明在 `real_compare.py` 開頭）
- 主管逐案審核的統計（審完才揭曉方法）：`python -m app.modules.work_order.review`
- 完整鎖定驗收（20 案）：先 `python -m app.modules.work_order.acceptance --validate-warnings --run <開發結果檔>`，組長確認後 `--freeze --validation <驗證報告>`，正式 `--final` 只跑一次（說明在 `acceptance.py` 開頭）
- **10/17 都已經跑過**（固定、鎖定組 9 案比較、20 案驗收各一次），不要再跑正式的；結果和指令見 REPORT 第 4.1、5.3、8 節。
  要在有 `data_factory/work/m4_models`、`data_factory/releases/draft-v001/m3/case_files` 的資料夾跑（不進 git，缺了會被開跑前檢查擋下）。

## 狀態通知（交給 M1 的 LINE 發送）

案件狀態改變時，M5 在共用的 `notifications` 表放一筆「待送」的通知；M5 自己不送 LINE，由 M1 的 LINE 功能發送、更新送達狀態，送不出去的之後重試（docs/05 第 8 節）。

- 送到 LINE 的只有三格：案件代碼、簡化狀態、內部連結（`/demo/intake?case_code=案件代碼`，只帶代碼、不帶 case_id；M1 送出前接上內部／VPN 網址）。
- 簡化狀態只有固定的幾句：已受理，等待安排維修／需要補充資料／不安排維修，案件結束／已安排技師／維修中／維修完成，確認中／已結案。
- 報修者看得到的狀態沒變就不再送（「等待主管核准」和「已核准」都是「已受理，等待安排維修」）；被擋下的操作、重送同一個請求不會多一筆。
- 沒有案件代碼的案件（沒經過 M1 建立，例如 `demo.py` 的展示資料）不放通知。

## 檔案

| 檔案 | 做什麼 |
|---|---|
| `notifications.py` | 狀態通知：狀態改變時放一筆待送的 LINE 通知 |
| `router.py` | API（docs/05 第 5 節） |
| `state_machine.py` | 狀態機：誰在什麼狀態可以做什麼（也包括 M1 的 3 個動作；M1 透過 `app/common/case_state.py` 呼叫） |
| `store.py` | 資料庫、稽核紀錄、防重複送出、同時操作、核准前的檢查 |
| `baseline.py` | 規則版：固定模板，也是 AI 版的安全下限和備援 |
| `agent.py` | AI 版：受限 Agent，輸出檢查、修復一次、不行就改用固定模板 |
| `upstream.py` | 讀 M1～M4 的結果：共用資料表（`case_inputs`、M2 照片的 view `evidence_current`、`fault_analyses`、`knowledge_answers`），加上測試登記的紀錄 |
| `pages.py`、`templates/` | 主管頁、技師頁 |
| `demo.py` | 展示資料 |
| `compare.py`、`comparison/` | 規則版和 AI 版的比較，和每次比較的結果 |
| `real_compare.py` | 規則版和 AI 版的比較，用真的 M1、M3、M4（配對檔 `comparison/real_upstream_cases.json`） |
| `review.py` | 主管逐案審核（草稿 A／B 盲審）和統計 |
| `warning_table.py` | 鎖定驗收的警告對照表：照上游實際資料判斷警告對不對 |
| `acceptance.py`、`acceptance_evidence.py` | 完整鎖定驗收（20 案）和跑現有情境測試時逐案存證據的外掛 |
| `REPORT.md` | 評估報告 |

## 限制

- 引用的上游紀錄：建立草稿和核准前都檢查要查得到、而且屬於同一個案件，查不到或屬於別的案件一律回 404、留安全紀錄（docs/06 第 5.2 節）。10/6 以前用舊版 `demo.py` 建的展示草稿，引用的紀錄只存在記憶體，現在核准會被擋；重跑 `demo.py` 產生新的就好。
- AI 版（提示詞 v2）沒有防護時會措辭過頭：把「報修沒回報安全疑慮」寫成「沒有安全風險」、M3 低信心時把標題寫成確定的因果（開發組審核改了 9 欄，REPORT 第 6 節第 8 點），**違反 docs/05 第 10 節第 2 點**。
  10/18 #122 加上低信心措辭防護 `m5-wording-guard-v2`：上游低信心、缺資料、手冊證據不足時，標題固定是「設備 報修症狀，原因待確認」；安全提醒固定是 SOP 提醒＋依安全疑慮有／沒有／沒填的一句範本（模型原始輸出照存）。
  只用 development／合成資料驗證；**10/17 的正式結果是沒有這道防護的成績**，沒有加上防護後的鎖定組成績。
- 修改比例的審核是「AI 協助、由組長確認」，不是主管真人獨立盲審；正式樣本小（鎖定組真上游 9 案），速度只代表這台 Mac（REPORT 第 7 節）。
- 沒開 Ollama、或沒有選定的模型時，AI 版會自動改用固定模板；其他功能照常。

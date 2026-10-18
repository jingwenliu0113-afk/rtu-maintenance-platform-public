# M1 報修受理與資料補全

報修人在公司內部報修頁（或在 LINE 傳「開始報修」）建立案件，系統用規則版從對話抽出地點、設備、症狀、開始時間、
影響程度、安全疑慮，只追問還缺的欄位；報修人確認後送出分析，交給後面的模組。正式流程不用 AI、不用雲端服務。
契約：`docs/01_AI報修受理與資料補全.md`；評估結果：[REPORT.md](REPORT.md)；出錯時怎麼交給人：[FAILURE_CASES.md](FAILURE_CASES.md)。

## 怎麼啟動

第一次先照根目錄 README 建好 `.venv`、`.env`（`.env` 的密碼自己改，不要給別人看）。之後在專案資料夾
（Windows PowerShell；Mac 把 `.venv\Scripts\python` 換成 `.venv/bin/python`）：

```
docker compose up -d --wait
.venv\Scripts\python -m app.common.db migrate
.venv\Scripts\python -m app.common.db seed
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- `migrate` 會建 M1 自己的兩張表（`db/migrations/007_m1_intake.sql`）：`intake_drafts`（報修草稿）、
  `intake_line_users`（從 LINE 開始的案件是哪個 LINE 使用者，送狀態通知用）。案件本身存共用的 `cases`，
  送出時報修欄位存共用的 `case_inputs`，地點、設備讀共用的 `sites`、`assets`（`seed` 放進去的名冊）。
- 頁面右上角「切換帳號」選 Demo 帳號登入：

| 頁面 | 網址 | 誰用 |
|---|---|---|
| 內部報修頁 | http://127.0.0.1:8000/demo/intake | 報修者（報修者 A、B）建立、填寫、送出；主管可以改欄位；稽核只能看 |
| 用案件代碼打開 | http://127.0.0.1:8000/demo/intake?case_code=案件代碼 | LINE 回覆和狀態通知裡的連結。案件「需要補充資料」時，報修者本人直接在這頁補 |
| LINE 模擬器 | http://127.0.0.1:8000/demo/intake/line-simulator | 模擬 LINE 的「開始報修」「查詢」；看收到的狀態通知、按「送出待送通知」（主管或 Demo 管理） |
| 評估頁 | http://127.0.0.1:8000/demo/intake/evaluation | 規則版的指標（只算 development＋validation） |
| AI 對照展示 | http://127.0.0.1:8000/demo/intake/ai-demo | 展示用：同一段文字規則版和 Gemma 並排（見下面「AI 對照展示」）；不寫入正式資料 |

API 在 http://127.0.0.1:8000/docs 的「M1 報修受理」。

## 怎麼測試

```
.venv\Scripts\python -m pytest app/modules/intake -q
```

- 大部分測試要用資料庫（測試會用另一個 `_test` 資料庫，每個測試前清空，不會動到展示資料）。
  **沒先 `docker compose up` 的話，這些測試會「跳過」（skipped），不算通過**：skipped 變成幾百個就是資料庫沒開。
  GitHub 的自動檢查一定會跑。
- LINE 只用本機模擬器和假的連線測，不會真的送到 LINE（真的 LINE 推播有則數上限）。
- 評估：`python -m app.modules.intake.evaluate`（development＋validation；**不讀 holdout**，正式分數由組長跑）。

## 環境變數（放在 `.env`，這裡只寫名稱和用途）

| 名稱 | 要不要填 | 用途 |
|---|---|---|
| `DATABASE_URL` | 要 | 共用資料庫（跟 `POSTGRES_*` 一起照根目錄 README 設） |
| `LINE_CHANNEL_SECRET` | 接真的 LINE 才要 | 驗證 LINE webhook 的簽章；沒填時真的 webhook 回 503，展示改用模擬器 |
| `LINE_CHANNEL_ACCESS_TOKEN` | 接真的 LINE 才要 | 把回覆、狀態通知送到 LINE；沒填就不送（記成 `not_configured`） |
| `INTAKE_INTERNAL_BASE_URL` | 選填 | 狀態通知裡內部連結的開頭（公司內部／VPN 網址，例如 `https://intra.example`）。沒填就只送站內路徑 `/demo/intake?case_code=…`。網址裡帶帳號密碼或 `?` 查詢參數的不會用（連結不能帶登入資訊） |

## 狀態通知（tasks/M1 第 8 步第 3 點）

M5 改案件狀態時，會在共用的 `notifications` 表放一筆待送的通知；M1 負責送出去：

- 網頁：LINE 模擬器頁按「送出待送通知」，或用 API `POST /api/v1/integrations/line/notifications/dispatch`
  （主管或 Demo 管理；可以帶 `Idempotency-Key`，同一個 key 重送不會再送一次）
- 指令：`.venv\Scripts\python -m app.modules.intake.notify`

送什麼、送給誰：

- 只送三格：案件代碼、簡化狀態（M5 的固定句子）、內部連結，用跟「查詢」一樣的白名單句子
- 從真的 LINE 開始的案件 → 推播給那個 LINE 使用者；從模擬器開始的 → 出現在模擬器頁；
  從內部報修頁開始的 → 沒有 LINE 帳號，記成 `failed`、`no_line_user`，不再試
- 送到了 `sent`；送不出去 `failed`、`attempts` 加一、`last_error` 寫原因（HTTP 狀態碼或原因代號），
  下次再按會重試，試滿 5 次就不再試
- 同時有兩個人按，同一筆也只會送一次；每送一筆寫一筆稽核紀錄（不含 LINE 使用者識別值）
- LINE 收下了但回應沒收到、或寫回資料庫時中斷，重按會再送一次：每筆通知帶固定的 retry key
  （`notification_id`）放在 `X-Line-Retry-Key`，LINE 擋掉重複並回 409，系統當成送到（`detail` 是 `already_accepted`）。
  LINE 的 retry key 只在 24 小時內有效，超過 24 小時才重按就擋不住

## AI 對照展示（獨立頁，不是正式流程；組長 2026-10-10 定案）

同一段報修文字，**規則版**（正式流程用的 rule-v1）和 **Gemma 4** 各抽一次欄位，並排給人看。頁面在 `/demo/intake/ai-demo`（任何 Demo 帳號；例子都是自己編的句子），只呼叫這一個函式：

```python
from app.modules.intake.experiments import ai_demo

result = ai_demo.compare("桃園一廠的 RTU-03 從昨天晚上開始送風不冷。")   # 可加 sent_at=、prompt="v1"
```

| 回傳 | 內容 |
|---|---|
| `notice` | 頁面上要顯示的說明（展示用、不寫入正式資料、正式流程還是規則版） |
| `rule` | 規則版：`version`、`fields`（7 個欄位＋`observed_at_unknown`）、`missing_fields`、`next_question`、`processing_ms` |
| `ai` | Gemma：`status`（`ok`／`unavailable` 模型沒開或連不上／`invalid` 輸出不合格）、`fields`（`ok` 才有）、`rejected`（被改成 null 的值和原因）、`next_question`、`raw_output`、`error`、`model_version`、`prompt`、`processing_ms`、`output_tokens`、`done_reason` |
| `differences` | 兩邊不一樣的欄位（AI 是 `ok` 才比） |

- **正式報修流程維持規則版**：內部報修頁、LINE、API 都不呼叫 `ai_demo`；這裡的結果**不寫入**正式報修草稿、`case_inputs` 或 M5，
  也不連資料庫（測試會擋）。不算進任何成績；評估數字只看 REPORT 的離線比較。
- Gemma 走共用的 `llm.generate_json(module="m1_demo")`：選型的唯一模型與 digest、同一套呼叫設定，輸出上限沿用 M1 選型時的 512 tokens，
  逾時 120 秒（跟離線比較一樣）。提示詞預設 v2（可選 v1）、輸出格式和檢查（名冊、時間格式、原文依據）也跟離線比較一樣。
- 文字是空的、超過 2000 字、提示詞版本不對 → `ValueError`（還沒叫模型），頁面顯示訊息即可。
- 模型沒開（`unavailable`）或輸出不合格（`invalid`）：規則版照樣有結果，AI 那一欄顯示原因，不補值、不重試。
  要試真的模型，先開 Ollama：`sh evaluation/llm_bakeoff/serve_ollama_local.sh`。Gemma 一次大約要十幾到二十幾秒，頁面要有等待狀態。

## 限制

- LINE 上的安全事件、**模擬器收到的通知**放在記憶體：伺服器重開就清空（通知本身的送達狀態在資料庫，不會不見）。
  LINE 事件去重和「回覆有沒有送到」存在共用的 `idempotency_keys`，重開也記得，LINE 重送同一個事件不會再建一個案件
- 安全事件和抽不出欄位的紀錄沒有寫進 `audit_logs`：內部頁的跟著草稿存在 `intake_drafts`，LINE 上的只在記憶體
  （見 [FAILURE_CASES.md](FAILURE_CASES.md)「還沒做的」）
- 聊天裡認得的地點說法（代碼和「一廠」→ TY-PLANT-01 這種別名）寫在 `roster.py` 程式裡；名冊加了新地點，
  聊天裡認不出來，要在「直接修改欄位」的地點選單選（選單讀資料庫的名冊）
- 規則版的已知弱點寫在 `rules.py` 開頭（例如客服問「是中午 12 點嗎」、報修人回「對啊」時不知道「對」的是什麼）；
  分數和限制見 [REPORT.md](REPORT.md)
- 狀態通知不會自動送，要有人按或跑指令

## 接真的 LINE 官方帳號（tasks/M1 第 5 步）

平常展示用**本機 LINE 模擬器**（`/demo/intake/line-simulator`）就好，不用申請任何東西。
下面是要接真的 LINE 時才需要做的。LINE 的畫面偶爾會改版，名稱跟這裡寫的不一樣時，以
[LINE 官方說明](https://developers.line.biz/en/docs/messaging-api/getting-started/) 為準。

### 1. 申請 LINE 官方帳號、打開 Messaging API

1. 用自己的 LINE 帳號登入 [LINE Official Account Manager](https://manager.line.biz/)，建立一個官方帳號（免費方案就夠）。
2. 進到這個官方帳號的「設定 → Messaging API」，按「啟用 Messaging API」，選一個提供者（Provider，沒有就新建一個）。
3. 到 [LINE Developers Console](https://developers.line.biz/console/)，找到剛剛那個提供者底下的頻道（channel）：
   - 「Basic settings」分頁的 **Channel secret** → 驗證簽章用
   - 「Messaging API」分頁最下面的 **Channel access token**，按「Issue」產生 → 把回覆送回 LINE 用

### 2. 把兩個密鑰放進 `.env`

在專案資料夾的 `.env`（沒有的話先 `copy .env.example .env`）填上：

```
LINE_CHANNEL_SECRET=剛剛的 Channel secret
LINE_CHANNEL_ACCESS_TOKEN=剛剛的 Channel access token
```

- 改完要**重開伺服器**才會讀到（`app/common/db.py` 啟動時讀 `.env`）。
- `.env` 不會上傳 GitHub。密鑰**只能放在 `.env`**：不要寫進程式、`.env.example`、PR、聊天訊息或截圖；
  不小心外流就到 LINE Developers Console 重新產生（Channel secret 按「Issue」、access token 按「Reissue」）。
- 只填 secret、沒填 access token：webhook 照樣會處理（建立案件、去重），只是回覆不會送回 LINE，
  回應的 `warnings` 會寫「沒有設定 LINE_CHANNEL_ACCESS_TOKEN」。

### 3. 設定 webhook

1. LINE 要能從網路上連到這個網址：`https://你的網址/api/v1/integrations/line/webhook`（一定要 https）。
   我們的伺服器只開在自己電腦（127.0.0.1），LINE 連不到，要用 tunnel 工具（例如 Cloudflare 的 cloudflared）臨時開一個 https 網址。
   **tunnel 不要直接指到主程式**（不然整個網站，包含不用密碼就能切換帳號的 Demo 登入，外面都連得到），
   要指到「**只放行 webhook 的閘道**」`line_gateway.py`：它只把 LINE 的 webhook 原封不動轉給主程式，其他網址一律 404。
   開三個終端機，依序執行（Windows PowerShell；Mac 把 `.venv\Scripts\python` 換成 `.venv/bin/python`）：

   ```
   .venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   .venv\Scripts\python -m app.modules.intake.line_gateway
   cloudflared tunnel --url http://127.0.0.1:8090
   ```

   第三行會印出一個 `https://……trycloudflare.com` 的網址（每次開都不一樣）。**測完就按 Ctrl+C 把 tunnel 關掉**。
2. LINE Developers Console →「Messaging API」分頁 → Webhook settings：
   - Webhook URL 填「tunnel 的網址 + `/api/v1/integrations/line/webhook`」，按「Verify」，出現 Success 就代表簽章和網址都對
   - 打開「Use webhook」
3. LINE Official Account Manager →「設定 → 回應設定」：
   - **Webhook 打開**
   - **自動回應訊息關掉**、**加入好友的歡迎訊息關掉**（不然 LINE 會自己再回一次；歡迎訊息由我們的程式回）

### 4. 試試看

1. 用手機加這個官方帳號好友 → 會收到我們的歡迎訊息
2. 傳「開始報修」→ 收到案件代碼和內部報修頁的連結
3. 傳「查詢 案件代碼」→ 收到概略狀態
4. 傳故障描述或照片 → 只會收到「請到內部報修頁填寫」的說明（LINE 不收故障描述，docs/01 第 3 節第 7–8 點）

每個事件送回 LINE 的結果，寫在 webhook 回應每個事件的 `delivery`：
`sent`（送到了）、`not_configured`（沒設定 access token）、`failed`（LINE 回錯誤或連不上，附 HTTP 狀態碼）、
`skipped`（模擬器、已經送到過的重送事件、沒有要回的）。

「案件已建立」和「回覆已送到」分開記：同一個事件重送時案件不會重建；上次沒送到的會再送一次，
replyToken 已經不能用時改主動推播給同一個人（`delivery` 是 `sent`、detail 是 `push`）。

### 送狀態通知

M5 的狀態通知用同一個官方帳號主動推播（要 `LINE_CHANNEL_ACCESS_TOKEN`），怎麼送見上面「狀態通知」。

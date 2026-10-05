# M1 報修受理與資料補全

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

### 給第 8 步：主動送訊息給報修者

`line_api.notify_reporter(record)` 會把這個案件目前的概略狀態（白名單的「status」那句：案件代碼、簡化狀態、內部連結）
送給建立案件的 LINE 使用者。在內部報修頁開始的案件沒有 LINE 帳號，不送（`skipped`、`no_line_user`）。
M5 的狀態通知（共用 `notifications` 表）第 8 步接上這個函式，送完更新送達狀態。

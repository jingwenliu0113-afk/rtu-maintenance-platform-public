# 共用元件(請勿更動)

五個模組共用的程式，由組長維護。需要改的話跟組長說。

| 檔案 | 用途 |
|---|---|
| `schemas.py` | 共同回應格式 `SuccessEnvelope`／`ErrorEnvelope`、案件狀態 |
| `errors.py` | 回錯誤用的 `ApiError`；所有錯誤都轉成 `ErrorEnvelope` |
| `auth.py` | Demo 登入、`current_actor`（現在是誰在操作） |
| `db.py` | 連共用的 PostgreSQL、migration、展示資料 |
| `audit.py` | 寫稽核紀錄：五個模組串在同一條防竄改的雜湊鏈上 |
| `case_state.py` | 改案件狀態（M1 用）：照 M5 的狀態機規則檢查，再改狀態、記狀態歷程、寫稽核紀錄 |
| `cases.py` | 共用案件頁 `GET /api/v1/cases/{case_id}`（整合案件視圖） |
| `llm.py` | 叫模型（M4、M5、整合頁摘要、M1 AI 對照展示頁；M1 正式流程不用）：只用選型的 Gemma 4、只連本機 |
| `assets.py` | 展示要用的檔案（Golden Case 素材、M4 手冊 PDF）在不在、雜湊對不對；健康檢查的 `assets` |
| `openapi.py` | 產生 API 規格檔 `docs/openapi.json`：`python -m app.common.openapi`（契約的網址、還沒做好的標 planned） |
| `smoke.py` | Mac 檢查：`python -m app.common.smoke`，網站、資料庫、migration、資產、模型一次查完 |

用法都寫在根目錄的 `README.md`「怎麼寫你的 API」。

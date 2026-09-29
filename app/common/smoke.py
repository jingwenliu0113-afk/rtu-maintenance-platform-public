"""
Mac 檢查（docs/08 G2：Mac 輕量啟動、API、DB、資產路徑檢查；docs/08 第 4 節：第 3 週起每週在正式 Mac 跑一次；共用，組長）

    python -m app.common.smoke

一項一項檢查，每一行開頭寫「通過」「沒過」或「提醒」，沒過的會寫怎麼修；
最後一行寫「全部通過」或「有 N 項沒過」。全部通過回 0，有沒過的回 1。
模型沒開只算提醒：M1 不用模型，M4、M5 會自動改用固定模板。
"""

import sys
import warnings
from pathlib import Path

with warnings.catch_warnings():  # 套件自己的過時提醒，跟檢查結果無關，不要印出來嚇到人
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from app.common import assets, db, llm

ROOT = Path(__file__).resolve().parents[2]
PASS, FAIL, NOTE = "通過", "沒過", "提醒"


def _show(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _asset_fix(item: dict) -> str:
    path = Path(item["path"])
    if item["status"] == "hash_mismatch":
        return f"{_show(path)} 的內容跟記的雜湊不一樣：重新下載，或確認是不是換了版本（換版本要先跟組長說）"
    if path.parent == assets.M4_SOURCES:
        return f"找不到 {_show(path)}：照 M4 文件清冊（document_manifest.csv）的下載網址下載（下載前先跟組長說）"
    return f"找不到 {_show(path)}：這個檔案在 git 裡，執行 git checkout -- {_show(path)} 拿回來"


def run() -> list[tuple[str, str, str]]:
    """每一項：(通過／沒過／提醒, 項目, 說明)。"""
    results = []

    try:
        from app.main import app

        code = TestClient(app).get("/api/v1/health").status_code
        results.append((PASS, "網站程式", "載得起來，健康檢查回 200") if code == 200
                       else (FAIL, "網站程式", f"健康檢查回 {code}：先跑 pytest 看是哪裡壞了"))
    except Exception as error:  # 程式載不起來：只寫錯誤類型，不把細節印出來
        results.append((FAIL, "網站程式", f"載不起來（{type(error).__name__}）：先跑 pytest 看是哪裡壞了"))

    database = db.status()
    if database == "ok":
        pending = db.pending_migrations()
        results.append((FAIL, "資料表", f"還有 {len(pending)} 個 migration 沒做（{'、'.join(pending)}）："
                        "執行 python -m app.common.db migrate") if pending
                       else (PASS, "資料庫", "連得上，migration 都做過了"))
    elif database == "not_configured":
        results.append((FAIL, "資料庫", "還沒設定：把 .env.example 複製成 .env，照 README 填好密碼"))
    else:
        results.append((FAIL, "資料庫", "連不上：先打開 Docker Desktop，再執行 docker compose up -d --wait"))

    checked = assets.check()
    for item in checked:
        if item["status"] != "ok":
            results.append((FAIL, item["name"], _asset_fix(item)))
    if all(item["status"] == "ok" for item in checked):
        results.append((PASS, "資產", f"{len(checked)} 個檔案都在，雜湊都對"))

    model = llm.status()
    results.append((PASS, "模型", "Gemma 4 已經開著") if model == "ok"
                   else (NOTE, "模型", f"狀態是 {model}：M4、M5 會改用固定模板；要用 AI 版先開 Ollama"))
    return results


def main() -> int:
    results = run()
    for level, item, detail in results:
        print(f"{level}｜{item}：{detail}")
    failed = sum(1 for level, _, _ in results if level == FAIL)
    print("全部通過" if not failed else f"有 {failed} 項沒過，照上面的說明修好再跑一次")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

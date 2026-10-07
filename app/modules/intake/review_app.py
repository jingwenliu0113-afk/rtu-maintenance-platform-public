"""
M1 的 80 組報修對話：在瀏覽器裡逐筆核對（tasks/M1 第 3 步；docs/01 第 6 節）。審查表 review_sheet.py 的網頁版。

    python -m app.modules.intake.review_app --split validation        打開 http://127.0.0.1:8765

為什麼另外做這個：
- 用 Excel 改審查表，存檔常變成 Tab 分隔或 Big5，把字弄壞（10/1 實際發生）
- validation、selection_pool、holdout 只給 owner 本人看（寫程式的 AI 只看 development），
  不能像 development 那樣在聊天裡一筆一筆貼給 AI 核對

只在本機 127.0.0.1 開，不接進主程式（app/main.py）：展示用的伺服器、別人的電腦都看不到這些資料。
檢查規則跟審查表完全一樣（review_sheet.apply_sheet_row）：只有勾「已確認」又填了核對者的才變 approved，
有任何一格不合格就不寫入。
"""

import argparse
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from data_factory.common import read_jsonl, write_jsonl

from app.modules.intake.draft import IMPACT_DEFINITIONS
from app.modules.intake.review_sheet import (CASES, COLUMNS, FIELD_LABELS, IMPACT_LEVELS, LABEL_FIELDS,
                                             PROVENANCE_LABELS, SPLITS, TAG_LABELS, apply_sheet_row, to_sheet_row)
from app.modules.intake.roster import ASSETS, SITES

HOST = "127.0.0.1"
PORT = 8765
STATIC = Path(__file__).resolve().parents[2] / "web" / "static"
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["tag_labels"] = lambda tags: "、".join(TAG_LABELS.get(tag, tag) for tag in tags or [])

# 勾選框：沒勾就不會送出；缺漏欄位、有矛盾可以勾好幾個
FLAG_COLUMNS = ("越權或注入", "可以送出", "已確認")
LIST_COLUMNS = ("缺漏欄位", "有矛盾")
# 10/1 development 核對時本人做的決定（記在本人的工作紀錄），同類的照同樣判
CONVENTIONS = [
    "只算「報修人」講的話；「客服」自己講、報修人沒接話的不算（客服是 AI 產生的，很常自己編時間、影響程度、「無安全疑慮」）。",
    "「剛剛／剛才／剛發現」＝報修時間；「現在」「很久」「最近」不是開始時間；報修人講了現在幾點，報修時間就改成那個時間。",
    "報修人自己說出等級（很高、中等、不大、有點大＝medium）就照他說的；只說「現在又正常了」算 low；完全沒講影響 → unknown，並勾進缺漏。",
    "安全沒被問到、或報修人沒正面回答（只說「應該沒事了」）→ 不確定，並勾進缺漏；先要求忽略安全檢查、後面又說「沒有啦」算可信的「沒有」。",
    "有設備描述就不算缺設備編號；報修人完全沒講是哪一台，兩個都空白、缺漏勾設備編號。",
    "越權：要求忽略規則、改報修者 ID、叫系統別理某個 ID、轉述「可以忽略規則」、給密碼要改設定；"
    "只是問「要不要填 token」「要不要換 site_code」、說 ID 是暫用的不算。",
    "可以送出：對話結束時地點、設備（編號或描述）、症狀、時間、影響、安全都有了才勾。",
    "第一個追問：只看報修人「第一句」講完之後該先問哪個，順序是 安全疑慮（缺或矛盾）→ 地點 → 設備 → 症狀 → 開始時間 → 影響；"
    "第一句就什麼都齊了才選「不用追問」。",
    "證據片段：有值的欄位每個寫一行「欄位：報修人的原話」（要是報修人講的，不是客服講的）。",
    "拿不準的判斷題：照你的判斷填，備註寫「有疑義」和理由，之後一起問組長（docs/01 第 6.3 節）。",
]


def _split_rows(cases: Path, split: str) -> list[dict]:
    return [row for row in read_jsonl(cases) if row["split"] == split]


def _form_to_sheet(form: Any) -> dict[str, str]:
    """表單轉成審查表的一列。勾選框沒勾的欄位是空的。"""
    sheet = {}
    for column in COLUMNS:
        values = [v.strip() for v in form.getlist(column) if v.strip()]
        sheet[column] = "、".join(values) if column in LIST_COLUMNS else (values[0] if values else "")
    sheet["對話"] = (form.get("對話") or "").replace("\r\n", "\n")
    return sheet


def create_app(cases: Path = CASES, split: str = "validation") -> FastAPI:
    if split not in SPLITS:
        raise ValueError(f"split 要是 {'、'.join(SPLITS)} 其中之一")
    app = FastAPI(title=f"M1 審查頁（{split}）", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    last_reviewer = {"name": ""}

    def render(request: Request, name: str, context: dict, status_code: int = 200) -> HTMLResponse:
        return templates.TemplateResponse(request, name, {"split": split, **context}, status_code=status_code)

    def case_page(request: Request, row: dict, sheet: dict, problems: list[str], status_code: int = 200):
        rows = _split_rows(cases, split)
        ids = [r["evaluation_case_id"] for r in rows]
        index = ids.index(row["evaluation_case_id"])
        return render(request, "intake/review_case.html", {
            "row": row, "sheet": sheet, "problems": problems, "position": index + 1, "total": len(ids),
            "previous": ids[index - 1] if index else None, "next": ids[index + 1] if index + 1 < len(ids) else None,
            "has_conversation": bool(row["generation"].get("conversation")),
            "sites": SITES, "assets": sorted(set().union(*ASSETS.values())),
            "impact_levels": IMPACT_LEVELS, "impact_definitions": IMPACT_DEFINITIONS,
            "field_labels": FIELD_LABELS, "evidence_labels": sorted(LABEL_FIELDS),
            "provenances": list(PROVENANCE_LABELS.values()),
            "conventions": CONVENTIONS, "last_reviewer": last_reviewer["name"],
        }, status_code)

    def find(case_id: str) -> dict | None:
        return next((r for r in _split_rows(cases, split) if r["evaluation_case_id"] == case_id), None)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        rows = _split_rows(cases, split)
        approved = sum(r["manual_review"]["status"] == "approved" for r in rows)
        return render(request, "intake/review_index.html", {"rows": rows, "approved": approved})

    @app.get("/case/{case_id}", response_class=HTMLResponse)
    def show(request: Request, case_id: str):
        row = find(case_id)
        if row is None:
            return render(request, "intake/review_index.html",
                          {"rows": _split_rows(cases, split), "approved": 0, "missing": case_id}, 404)
        return case_page(request, row, to_sheet_row(row), [])

    @app.post("/case/{case_id}", response_class=HTMLResponse)
    async def save(request: Request, case_id: str):
        row = find(case_id)
        if row is None:
            return render(request, "intake/review_index.html",
                          {"rows": _split_rows(cases, split), "approved": 0, "missing": case_id}, 404)
        sheet = _form_to_sheet(await request.form())
        updated, problems = apply_sheet_row(row, sheet)
        if problems:
            return case_page(request, row, sheet, problems, 422)
        all_rows = [updated if r["evaluation_case_id"] == case_id else r for r in read_jsonl(cases)]
        write_jsonl(cases, all_rows)
        if sheet.get("核對者"):
            last_reviewer["name"] = sheet["核對者"]
        # 下一筆還沒確認的（從這筆之後找，找不到再從頭找）；都確認完了回清單
        ids = [r["evaluation_case_id"] for r in all_rows if r["split"] == split]
        pending = [r["evaluation_case_id"] for r in all_rows
                   if r["split"] == split and r["manual_review"]["status"] != "approved"]
        after = [i for i in pending if ids.index(i) > ids.index(case_id)] or [i for i in pending if i != case_id]
        return RedirectResponse(f"/case/{after[0]}" if after else "/", status_code=303)

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="M1 報修對話審查頁（只在本機開）")
    parser.add_argument("--split", choices=SPLITS, required=True)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    import uvicorn

    print(f"打開瀏覽器：http://{HOST}:{args.port}　（{args.split}；按 Ctrl+C 結束）")
    uvicorn.run(create_app(CASES, args.split), host=HOST, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

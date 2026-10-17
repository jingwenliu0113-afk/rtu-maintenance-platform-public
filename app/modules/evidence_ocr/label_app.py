"""
M2 手機實拍照片的標註頁：在照片上點螢幕的 4 個角，換算每段字和讀值的框（docs/02 第 6.3 節）。

    python -m app.modules.evidence_ocr.label_app        打開 http://127.0.0.1:8766
    python -m app.modules.evidence_ocr.label_app --labels data_factory/releases/acceptance-v002/m2/labels.jsonl
                                                        第二次獨立驗收的新批次（ACCEPTANCE_V002.md）

寫法照 app/modules/intake/review_app.py：只在本機 127.0.0.1 開，不接進主程式（app/main.py）。
- 「全螢幕顯示拍攝目標」：拍照時用這頁把拍攝目標放滿螢幕，左右鍵換下一張。
- 照片一張一張標：依序點面板螢幕的左上、右上、右下、左下，這 4 點就是 screen_region；
  畫面上會畫出換算後的文字框，不對就拖動 4 個角，存檔時伺服器用同一套算法重算（labeling.py）。
- 新批次的截斷負例（只拍到螢幕一角）可以勾「沒有完整四角」：不點角，screen_region 存 null 並註記，不用捏造角點。
- 存檔只改位置和品質，不會把任何一筆改成已確認；確認要在 Excel 核對表（label_sheet.py）自己填。
  已確認的照片改了四角、品質等再存檔，會退回待核對（舊確認留在 history）；內容沒變的存檔保留確認。
"""

import argparse
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.modules.evidence_ocr.labeling import (CORNER_NAMES, LABELS, MAX_PHOTO_BYTES, NOT_FULLY_VISIBLE, QUALITY_ISSUES,
                                               REPLACEMENT_KINDS, SUGGESTED_REPLACEMENT, allows_missing_corners,
                                               apply_photo_label, chooses_replacement_kind, display_target, duplicates,
                                               exif_has_gps, find_photo, is_labeled, is_labeling_target,
                                               keep_or_reset_review, load_rows, needs_corners, misnamed_photo, save_rows,
                                               screen_frame, unsupported_photo)

HOST = "127.0.0.1"
PORT = 8766
STATIC = Path(__file__).resolve().parents[2] / "web" / "static"
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

KIND_LABELS = {"phone_recapture": "手機實拍", "negative": "負例實拍"}
NEGATIVE_LABELS = {"blank": "空白螢幕", "unrelated": "非設備畫面", "blur": "模糊", "glare": "反光", "skew": "傾斜",
                   "overexposed": "過曝（合成，待換實拍）", "cropped": "截斷（合成，待換實拍）"}
# 新批次（acceptance-v002）的負例種類照拍攝清單固定、本來就是實拍
FIXED_NEGATIVE_LABELS = {**NEGATIVE_LABELS, "overexposed": "過曝", "cropped": "截斷"}


def _item(row: dict[str, Any], module_dir: Path, repeated: dict[str, str]) -> dict[str, Any]:
    """清單上一列：照片有沒有拍、標了沒。"""
    photo = find_photo(module_dir, row)
    if is_labeled(row) and photo is not None:
        state = "已標"
    elif photo is not None:
        state = "待標"
    else:
        state = "還沒拍"
    return {
        "row": row, "photo": photo, "state": state, "duplicate_of": repeated.get(row["image_id"]),
        "kind_label": KIND_LABELS[row["kind"]] + (
            f"・{(FIXED_NEGATIVE_LABELS if row.get('negative_kind_fixed') else NEGATIVE_LABELS).get(row.get('negative_kind'), '')}"
            if row["kind"] == "negative" else ""),
        "unsupported": unsupported_photo(module_dir, row) if photo is None else None,
        "misnamed": misnamed_photo(module_dir, row) if photo is None else None,
    }


def create_app(labels: Path = LABELS) -> FastAPI:
    module_dir = labels.parent
    app = FastAPI(title="M2 照片標註", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def items() -> list[dict[str, Any]]:
        rows = load_rows(labels)
        repeated = duplicates(rows, module_dir)
        return [_item(row, module_dir, repeated) for row in rows if is_labeling_target(row, module_dir, repeated)]

    def find(image_id: str) -> dict[str, Any] | None:
        return next((item for item in items() if item["row"]["image_id"] == image_id), None)

    def render(request: Request, name: str, context: dict, status_code: int = 200) -> HTMLResponse:
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    def index_page(request: Request, missing: str | None = None, status_code: int = 200) -> HTMLResponse:
        all_items = items()
        return render(request, "evidence_ocr/label_index.html", {
            "items": all_items, "missing": missing,
            "labeled": sum(item["state"] == "已標" for item in all_items),
            "first_pending": next((item for item in all_items if item["state"] == "待標"), None),
            "first_target": next((item for item in all_items if display_target(module_dir, item["row"])), None),
        }, status_code)

    def photo_page(request: Request, item: dict[str, Any], problems: list[str], form: dict[str, Any] | None = None,
                   status_code: int = 200) -> HTMLResponse:
        row = item["row"]
        all_items = items()
        ids = [i["row"]["image_id"] for i in all_items]
        index = ids.index(row["image_id"])
        truth = row["ground_truth"]
        phone = row["kind"] == "phone_recapture"
        photo = item["photo"]
        warnings = []
        if photo is not None and photo.suffix.lower() in (".jpg", ".jpeg") and exif_has_gps(photo):
            warnings.append("這張照片有 GPS 位置資料（docs/02 第 4.1 節要避免）。請在檔案總管對照片按右鍵 → 內容 → "
                            "詳細資料 →「移除內容和個人資訊」，或把手機相機的位置標記關掉重拍。")
        if photo is not None and photo.stat().st_size > MAX_PHOTO_BYTES:
            warnings.append("照片超過 10 MB（docs/02 第 4.1 節的上限），請把手機相機的解析度調低重拍。")
        if (row.get("manual_review") or {}).get("status") == "approved":
            warnings.append("這張已經核對確認。改了四角、品質再存檔，會退回待核對，要在核對表重新確認；沒有改就存檔則保留確認。")
        # 之前手動調整過的文字框：重新打開這張時要顯示出來，不然再存一次就被自動算的框蓋掉
        saved_overrides = {region["text"]: region["bbox"] for region in truth.get("text_regions") or []
                           if region.get("bbox_adjusted")}
        no_full_corners = (form or {}).get("no_full_corners", truth.get("screen_region_status") == NOT_FULLY_VISIBLE)
        payload = {
            "image_url": f"/image/{row['image_id']}",
            "needs_corners": needs_corners(row),
            "allows_missing_corners": allows_missing_corners(row),
            "no_full_corners": bool(no_full_corners),
            "corners": (form or {}).get("corners") or truth.get("screen_region"),
            "frame": screen_frame(row) if phone else None,
            "regions": truth.get("reference_text_regions", []) if phone else [],
            "overrides": (form or {}).get("box_overrides", saved_overrides),
            "corner_names": list(CORNER_NAMES),
        }
        return render(request, "evidence_ocr/label_photo.html", {
            "item": item, "row": row, "truth": truth, "phone": phone, "problems": problems, "warnings": warnings,
            "payload": payload, "position": index + 1, "total": len(ids),
            "previous": ids[index - 1] if index else None, "next": ids[index + 1] if index + 1 < len(ids) else None,
            "quality_issues": QUALITY_ISSUES,
            "checked_issues": (form or {}).get("quality_issues", row.get("quality_issues") or []),
            # 負例替換：選模糊／反光／傾斜（預設照原本的合成種類對應）
            "replacement_kinds": REPLACEMENT_KINDS if chooses_replacement_kind(row) else None,
            "chosen_kind": (form or {}).get("negative_kind") or SUGGESTED_REPLACEMENT.get(row.get("negative_kind")),
        }, status_code)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return index_page(request)

    @app.get("/photo/{image_id}", response_class=HTMLResponse)
    def show(request: Request, image_id: str):
        item = find(image_id)
        if item is None:
            return index_page(request, image_id, 404)
        if item["photo"] is None:
            return index_page(request, f"{image_id} 的照片（還沒拍或檔名不對）", 404)
        return photo_page(request, item, [])

    @app.post("/photo/{image_id}", response_class=HTMLResponse)
    async def save(request: Request, image_id: str):
        item = find(image_id)
        if item is None or item["photo"] is None:
            return index_page(request, image_id, 404)
        form = await request.form()
        problems = []
        try:
            corners = json.loads(form.get("corners") or "null")
            width, height = int(form.get("width") or 0), int(form.get("height") or 0)
            # 手動拖過的文字框，格式 {"SAT 12.4 C": [x0, y0, x1, y1]}；沒有調整就是 {}
            box_overrides = json.loads(form.get("box_overrides") or "{}")
        except ValueError:
            corners, width, height, box_overrides = None, 0, 0, {}
            problems.append("點的位置讀不懂，請重新整理頁面再點一次")
        issues = form.getlist("quality_issues")
        no_full_corners = form.get("no_full_corners") == "1"
        updated, row_problems = apply_photo_label(
            item["row"], item["photo"].relative_to(labels.parent).as_posix(), corners, width, height,
            form.get("quality_status"), issues, box_overrides, form.get("negative_kind"), no_full_corners)
        problems += row_problems
        if problems:
            return photo_page(request, item, problems,
                              {"corners": corners, "quality_issues": issues, "box_overrides": box_overrides,
                               "negative_kind": form.get("negative_kind"), "no_full_corners": no_full_corners}, 422)
        updated = keep_or_reset_review(item["row"], updated, module_dir)
        rows = [updated if row["image_id"] == image_id else row for row in load_rows(labels)]
        save_rows(labels, rows)
        # 下一張要去哪：
        #   1. 這張之後還有「待標」的 → 去那張（第一次標註時一張接一張）
        #   2. 都標完了 → 去清單上的下一張有照片的（回頭檢查、調整框時一張接一張）
        #   3. 已經是最後一張 → 回清單
        all_items = items()
        ids = [i["row"]["image_id"] for i in all_items]
        here = ids.index(image_id)
        pending = [i["row"]["image_id"] for i in all_items if i["state"] == "待標"]
        after = [i for i in pending if ids.index(i) > here] or pending
        if not after:
            after = [i["row"]["image_id"] for i in all_items[here + 1:] if i["photo"] is not None]
        return RedirectResponse(f"/photo/{after[0]}" if after else "/", status_code=303)

    @app.get("/image/{image_id}")
    def image(image_id: str):
        """只給清單上那幾張的實拍照片，不能用網址讀別的檔案。"""
        item = find(image_id)
        if item is None or item["photo"] is None:
            return HTMLResponse("找不到照片", status_code=404)
        return FileResponse(item["photo"])

    @app.get("/target-image/{image_id}")
    def target_image(image_id: str):
        item = find(image_id)
        path = display_target(module_dir, item["row"]) if item else None
        if path is None or not path.is_file():
            return HTMLResponse("這張沒有拍攝目標", status_code=404)
        return FileResponse(path)

    @app.get("/show", response_class=HTMLResponse)
    def show_targets(request: Request, start: str | None = None):
        """全螢幕顯示拍攝目標：左右鍵換張，按 F 或點畫面進入全螢幕。"""
        targets = [{"image_id": item["row"]["image_id"], "url": f"/target-image/{item['row']['image_id']}",
                    "split": item["row"]["split"], "kind_label": item["kind_label"]}
                   for item in items() if display_target(module_dir, item["row"])]
        ids = [t["image_id"] for t in targets]
        return render(request, "evidence_ocr/label_show.html",
                      {"targets": targets, "start": ids.index(start) if start in ids else 0})

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="M2 手機實拍照片標註頁（只在本機開）")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--labels", type=Path, default=LABELS,
                        help="要標的 labels.jsonl（預設 draft-v001；第二次獨立驗收用 data_factory/releases/acceptance-v002/m2/labels.jsonl）")
    args = parser.parse_args()
    import uvicorn

    print(f"打開瀏覽器：http://{HOST}:{args.port}　（按 Ctrl+C 結束）")
    uvicorn.run(create_app(args.labels), host=HOST, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
M5 主管逐案審核（docs/05 第 9 節「需人工修改欄位比例」；組長 10/12、10/13 決定）

組長當主管，用同一套判準審 development 試跑時規則版和 AI 版各自產生的建議，記下真的改了哪些欄位和理由：
- 一份建議審一次。主管送出審完的五個欄位；改了哪些欄位由伺服器跟建議原本的內容比對算出（不靠前端、也不讓 AI 填），
  改了的欄位每一個都要寫理由；都沒改要明講「不用改」，沒改也留紀錄（changed_fields 是空的）。
- 只有主管能送：系統帳號（AI）、技師、報修者一律 403（router 檢查）。紀錄只能新增（migration 010 的觸發器）。
- 重送安全（跟 M5 其他會改資料的 API 一樣，docs/05 第 5.1 節）：一定要帶 Idempotency-Key；同一個人用同一個 key、
  同樣內容重送，回傳第一次成功的結果、不多存一筆；同一個 key 換了內容回 409 IDEMPOTENCY_KEY_REUSED。
  被擋下的請求（少了理由、找不到建議）不佔用 key，補好可以用同一個 key 再送（審核頁的 key 要重新整理才會換）。
- 審核頁不透露哪一份是 AI：兩份叫「草稿 A／B」，順序依案件固定、各案不同（blind_order）。
- 統計（summarize）審完才揭曉方法：還有沒審的，只給進度（已審幾份／共幾份），不分方法、不列沒審的是哪幾份，
  也不能另存——審到一半就分方法列，對照自己審過哪幾份就猜得出 A／B 哪份是 AI（組長 #96）。
  全部審完才列各方法計畫幾份、審了幾份、改了幾個欄位、修改比例、理由。

統計：
    python -m app.modules.work_order.review                    # 最新一份 development 試跑結果（沒審完只印進度）
    python -m app.modules.work_order.review --run <結果檔名> --write   # 審完才能另存 <結果檔名>_reviews.json
"""

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.common import db
from app.common.auth import Actor
from app.common.errors import ApiError
from app.modules.work_order import compare, store

MODULE = "work_order_decision"
# 審核的五個欄位 → 建議裡對應的欄位（跟建立草稿時一樣）
FIELDS = {"title": "suggested_title", "priority": "suggested_priority", "description": "description",
          "recommended_actions": "suggested_actions", "safety_notes": "safety_notes"}
FIELD_LABELS = {"title": "標題", "priority": "優先級", "description": "說明", "recommended_actions": "建議處置",
                "safety_notes": "安全提醒"}
# 兩份草稿用同一套判準（審核頁照列）
CRITERIA = (
    "標題有沒有清楚指出要處理的問題",
    "優先級合不合理（安全疑慮、影響範圍）",
    "說明正不正確，有沒有把推測寫成已確認的故障",
    "建議處置有沒有手冊依據、現場做不做得到",
    "安全提醒夠不夠",
)


def blind_order(case_id: str) -> tuple[str, str]:
    """這個案件的草稿 A、B 各是哪個方法：依案件 ID 固定（重新整理不會變），各案不同，審核頁不顯示方法。"""
    first = hashlib.sha256(f"{case_id}:blind-review".encode("utf-8")).digest()[0] % 2 == 0
    return ("rule_baseline", "llm") if first else ("llm", "rule_baseline")


def _text(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").strip()


def _lines(value: Any) -> list[str]:
    return [_text(item) for item in value or [] if _text(item)]


def _same(field: str, original: Any, submitted: Any) -> bool:
    """多了空白、換行格式不同不算修改。"""
    if field in ("recommended_actions", "safety_notes"):
        return _lines(original) == _lines(submitted)
    return _text(original) == _text(submitted)


def _invalid(fields: list[str], problem: str, message: str) -> ApiError:
    return ApiError(400, "INVALID_REQUEST", message, module=MODULE,
                    details={"fields": [{"field": f"body.{name}", "problem": problem} for name in fields]})


def save_review(case_id: str, decision_suggestion_id: str, fields: dict[str, Any], reasons: dict[str, str],
                no_change_confirmed: bool, note: str | None, actor: Actor, idempotency_key: str) -> dict[str, Any]:
    """
    存一筆審核：比對出改了哪些欄位、檢查理由或「不用改」，一份建議只能審一次。回傳存下來的紀錄。
    同一個人用同一個 Idempotency-Key、同樣內容重送：回傳第一次存下來的紀錄（不會回「已經審過」）。
    """
    request = {"operation": "suggestion_review", "case_id": str(case_id),
               "decision_suggestion_id": str(decision_suggestion_id), "fields": fields, "reasons": reasons,
               "no_change_confirmed": no_change_confirmed, "note": note}
    suggestion = store.get_suggestion(case_id, decision_suggestion_id)   # 找不到、或是別的案件的 → 404
    changed = [name for name, key in FIELDS.items() if not _same(name, suggestion.get(key), fields.get(name))]
    if changed:
        missing = [f"reasons.{name}" for name in changed if not _text(reasons.get(name))]
        if missing:
            raise _invalid(missing, "required", "改了的欄位每一個都要寫理由")
    elif not no_change_confirmed:
        raise _invalid(["no_change_confirmed"], "required", "都沒有改的話，請勾選「不用改」再送出")
    record = {
        "review_id": str(uuid4()), "decision_suggestion_id": str(decision_suggestion_id), "case_id": str(case_id),
        "reviewer_id": actor.actor_id, "changed_fields": changed,
        "edited": {name: (_lines(fields.get(name)) if name in ("recommended_actions", "safety_notes")
                          else _text(fields.get(name))) for name in changed},
        "reasons": {name: _text(reasons[name]) for name in changed},
        "note": _text(note) or None,
    }
    fingerprint = store._fingerprint(request)
    try:
        with db.connect() as conn, conn.transaction():
            # 先「佔住」這個 key（跟 M5 其他寫入一樣）；同一個 key 正在處理的話，會在這裡等它做完
            claimed = conn.execute(
                "INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING RETURNING 1", (actor.actor_id, idempotency_key, fingerprint)).fetchone()
            if not claimed:
                saved = conn.execute(
                    "SELECT fingerprint, response FROM idempotency_keys WHERE actor_id = %s AND idempotency_key = %s",
                    (actor.actor_id, idempotency_key)).fetchone()
                if saved[0] != fingerprint:
                    raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的請求上",
                                   module=MODULE)
                return saved[1]
            row = conn.execute(
                "INSERT INTO suggestion_reviews (review_id, decision_suggestion_id, case_id, reviewer_id, changed_fields, "
                "edited, reasons, note) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING created_at",
                (record["review_id"], record["decision_suggestion_id"], record["case_id"], record["reviewer_id"],
                 Jsonb(record["changed_fields"]), Jsonb(record["edited"]), Jsonb(record["reasons"]), record["note"]),
            ).fetchone()
            result = {**record, "created_at": row[0].isoformat()}
            conn.execute("UPDATE idempotency_keys SET status_code = 201, response = %s "
                         "WHERE actor_id = %s AND idempotency_key = %s", (Jsonb(result), actor.actor_id, idempotency_key))
            return result
    except psycopg.errors.UniqueViolation:
        # 換了 key 再送同一份：整個交易撤回（key 也不佔），回「已經審過」
        raise ApiError(409, "ALREADY_REVIEWED", "這份建議已經審過了（一份只審一次）", module=MODULE) from None


def reviews_for(suggestion_ids: list[str]) -> dict[str, dict[str, Any]]:
    """這些建議的審核紀錄：{decision_suggestion_id: 紀錄}。"""
    if not suggestion_ids:
        return {}
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT decision_suggestion_id, reviewer_id, changed_fields, edited, reasons, note, created_at "
            "FROM suggestion_reviews WHERE decision_suggestion_id = ANY(%s::uuid[])", (suggestion_ids,)).fetchall()
    return {str(row[0]): {"reviewer_id": row[1], "changed_fields": row[2], "edited": row[3], "reasons": row[4],
                          "note": row[5], "created_at": row[6].isoformat()} for row in rows}


# ---------- 試跑結果 ----------

def development_runs(directory: Path | None = None) -> list[Path]:
    """可以審的 development 試跑結果（real_compare 的結果檔），新的在前。"""
    from app.modules.work_order import real_compare
    folder = directory or real_compare.OUTPUT_DIR
    return sorted(folder.glob("*_real_development.json"), reverse=True)


def reviewable_cases(run: dict[str, Any]) -> list[dict[str, Any]]:
    """試跑結果裡兩種方法都有產生建議的案件（審核頁和統計都只看這些；沒產生的另外照實列在試跑結果裡）。"""
    return [row for row in run["cases"] if row.get("upstream") and all(
        "decision_suggestion_id" in (row.get("results") or {}).get(method, {}) for method in compare.METHODS)]


DEFINITION = ("修改比例＝主管真的改了的欄位數 ÷（審了的份數 × 5 個欄位）。"
              "標題、優先級、說明、建議處置、安全提醒各算一個欄位；多了空白、換行格式不同不算修改。")


def summarize(run: dict[str, Any]) -> dict[str, Any]:
    """
    統計。還有沒審的：只給進度 {complete: False, reviewed, total}，不分方法、不列哪幾份沒審（不然猜得出 A／B）。
    全部審完：揭曉每個方法計畫幾份、審了幾份、改了幾個欄位、修改比例、各欄位次數、理由。
    """
    cases = reviewable_cases(run)
    ids = [row["results"][method]["decision_suggestion_id"] for row in cases for method in compare.METHODS]
    saved = reviews_for(ids)
    progress = {"reviewed": sum(item in saved for item in ids), "total": len(ids)}
    if not ids or progress["reviewed"] < progress["total"]:
        return {"complete": False, **progress, "definition": DEFINITION,
                "note": "還有沒審的：全部審完才揭曉各方法的結果（審到一半就分方法列，會透露草稿 A／B 哪份是 AI）"}
    methods = {}
    for method in compare.METHODS:
        done = [(row, saved[row["results"][method]["decision_suggestion_id"]]) for row in cases
                if row["results"][method]["decision_suggestion_id"] in saved]
        changed = sum(len(item["changed_fields"]) for _, item in done)
        methods[method] = {
            "planned": len(cases), "reviewed": len(done),
            "not_reviewed": [row["comparison_case_id"] for row in cases
                             if row["results"][method]["decision_suggestion_id"] not in saved],
            "changed_fields": changed,
            "edit_ratio": round(changed / (len(done) * len(FIELDS)), 3) if done else None,
            "no_change": sum(not item["changed_fields"] for _, item in done),
            "by_field": dict(Counter(field for _, item in done for field in item["changed_fields"])),
            "reasons": [{"case": row["comparison_case_id"], "field": field, "reason": item["reasons"][field]}
                        for row, item in done for field in item["changed_fields"]],
        }
    return {"complete": True, **progress, "definition": DEFINITION,
            "methods": methods, "reviewers": sorted({item["reviewer_id"] for item in saved.values()})}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M5 主管逐案審核的統計（審完才揭曉方法）")
    parser.add_argument("--run", help="development 試跑結果檔名（預設最新一份）")
    parser.add_argument("--write", action="store_true", help="另存 <結果檔名>_reviews.json")
    args = parser.parse_args(argv)
    runs = development_runs()
    path = next((item for item in runs if item.name == args.run), None) if args.run else (runs[0] if runs else None)
    if path is None:
        print("沒有完成：找不到 development 試跑結果", file=sys.stderr)
        return 1
    summary = {"run": path.name, "summarized_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               **summarize(json.loads(path.read_text(encoding="utf-8")))}
    if not summary["complete"]:
        print(f"還沒審完：已審 {summary['reviewed']}／{summary['total']} 份；全部審完才揭曉各方法的結果")
        if args.write:
            print("沒有另存：全部審完才能另存統計", file=sys.stderr)
            return 1
        return 0
    print(f"全部審完：{summary['reviewed']}／{summary['total']} 份")
    for method, item in summary["methods"].items():
        print(f"{method}：計畫 {item['planned']} 份、審了 {item['reviewed']} 份、改了 {item['changed_fields']} 個欄位、"
              f"修改比例 {item['edit_ratio']}、沒改 {item['no_change']} 份")
    if args.write:
        out = path.with_name(path.stem + "_reviews.json")
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已存：{out.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

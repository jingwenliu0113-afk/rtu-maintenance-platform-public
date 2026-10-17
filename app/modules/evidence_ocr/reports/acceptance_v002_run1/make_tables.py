"""
M2 第二次獨立驗收（acceptance-v002，批次 acceptance-v002-run1）：從本機的執行紀錄整理逐張結果表（per_image.csv）。

    python app/modules/evidence_ocr/reports/acceptance_v002_run1/make_tables.py <批次資料夾> <輸出資料夾>

- 批次資料夾：runtime/m2_acceptance/acceptance-v002-<資料指紋前 16 碼>/（journal.jsonl、results/，只留本機）
- 只讀：用 acceptance.outcomes_from_journal（會核對每個結果檔的雜湊）和跟 acceptance.score 一樣的判斷，不重跑辨識
- 每一列是一個「方法 × 照片」；最後拿逐張加總跟 report.json 的分子分母對一次，不一樣就停
"""

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT))

from app.modules.evidence_ocr import acceptance  # noqa: E402
from app.modules.evidence_ocr.evaluation import alarm_of, edit_distance, normalize, reading_outcomes  # noqa: E402

COLUMNS = ("method", "image_id", "kind", "truth_quality", "state", "output_quality", "rejected", "false_reject",
           "alarm_truth", "alarm_output", "alarm_result", "high_confidence_error", "readings_correct", "readings_wrong",
           "readings_missed", "cer_errors", "cer_chars", "status", "wall_ms", "model_version", "paddle_fallback",
           "manual_frame_note", "error")


def rows_for(method: str, rows: list[dict], outcomes: dict[str, dict]) -> list[dict]:
    table = []
    for row in rows:
        item = outcomes[row["image_id"]]
        out = item["output"] if item["state"] == "completed" else None
        readable = row["quality_status"] == "readable"
        truth_alarm = alarm_of(row["ground_truth"].get("alarm_code"))
        got_alarm = alarm_of(out.data.get("alarm_code")) if out else None
        rejected = out is not None and out.data.get("quality_status") != "readable"
        if readable and truth_alarm:
            alarm_result = "correct" if got_alarm == truth_alarm else ("wrong" if got_alarm else "missing")
        else:
            alarm_result = "wrong" if got_alarm is not None and got_alarm != truth_alarm else "n/a"
        counts = {"correct": 0, "wrong": 0, "missed": 0}
        errors = chars = ""
        if readable:
            for result in reading_outcomes(row["ground_truth"]["readings"], (out.data.get("readings") or []) if out else []):
                counts[result] += 1
            reference = normalize(row["ground_truth"]["normalized_text"])
            errors = edit_distance(reference, normalize(out.data.get("recognized_text") if out else ""))
            chars = len(reference)
        wrong_alarm = got_alarm is not None and got_alarm != truth_alarm
        notes = [w for w in (out.warnings if out else []) if w.startswith(acceptance.MANUAL_FRAME_NOTE)]
        table.append({
            "method": method, "image_id": row["image_id"], "kind": row["kind"], "truth_quality": row["quality_status"],
            "state": item["state"], "output_quality": out.data.get("quality_status") if out else "",
            "rejected": rejected, "false_reject": readable and rejected,
            "alarm_truth": truth_alarm or "", "alarm_output": got_alarm or "", "alarm_result": alarm_result,
            "high_confidence_error": bool(out) and wrong_alarm and out.status == "success",
            "readings_correct": counts["correct"] if readable else "", "readings_wrong": counts["wrong"] if readable else "",
            "readings_missed": counts["missed"] if readable else "", "cer_errors": errors, "cer_chars": chars,
            "status": out.status if out else "", "wall_ms": item.get("wall_ms"),
            "model_version": out.model_version if out else "",
            "paddle_fallback": bool(out) and "+fallback" in (out.model_version or ""),
            "manual_frame_note": "；".join(n.removeprefix(acceptance.MANUAL_FRAME_NOTE) for n in notes),
            "error": item.get("error") or "",
        })
    return table


def check(method: str, table: list[dict], metrics: dict) -> None:
    """逐張加總要跟 report.json 的分子分母一樣。"""
    readable = [r for r in table if r["truth_quality"] == "readable"]
    unreadable = [r for r in table if r["truth_quality"] != "readable"]
    pairs = {
        "alarm_accuracy": (sum(r["alarm_result"] == "correct" for r in readable),
                           sum(r["alarm_truth"] != "" for r in readable)),
        "cer_whole": (sum(r["cer_errors"] for r in readable), sum(r["cer_chars"] for r in readable)),
        "reading_accuracy": (sum(r["readings_correct"] for r in readable),
                             sum(r["readings_correct"] + r["readings_wrong"] + r["readings_missed"] for r in readable)),
        "unreadable_recall": (sum(r["rejected"] for r in unreadable), len(unreadable)),
        "unreadable_precision": (sum(r["rejected"] for r in unreadable), sum(r["rejected"] for r in table)),
        "high_confidence_error_rate": (sum(r["high_confidence_error"] for r in table), len(table)),
        "readable_false_reject_rate": (sum(r["false_reject"] for r in readable), len(readable)),
    }
    for key, (top, bottom) in pairs.items():
        saved = metrics[key]
        expected = (saved["errors"], saved["chars"]) if key == "cer_whole" else (saved["successes"], saved["total"])
        if (top, bottom) != expected:
            raise SystemExit(f"{method} {key}：逐張加總 {top}/{bottom} 跟 report.json {expected} 不一樣")


def main() -> int:
    folder, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    rows = acceptance.load_rows()
    outcomes = acceptance.outcomes_from_journal(folder, rows)
    table = []
    for method in acceptance.ORDER:
        part = rows_for(method, rows, outcomes[method])
        check(method, part, {**report["scored"], **report["reference"]}[method])
        table += part
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "per_image.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(table)
    print(f"per_image.csv：{len(table)} 列（{len(acceptance.ORDER)} 個方法 × {len(rows)} 張），逐張加總跟 report.json 一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

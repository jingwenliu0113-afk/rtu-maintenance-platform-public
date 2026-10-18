"""
E2E 測試報告（docs/08 G4「第一次完整 E2E 測試報告列出耗時、失敗點、trace ID 與 owner」；共用，組長）

把 golden_run 的結果檔（reports/golden_case/<電腦>-<時間>.json）整理成 Markdown：
- 每一步：負責模組與負責人（照 tasks/README.md 的分工）、耗時、HTTP 狀態、trace ID
- 各模組耗時加總；失敗點：沒過的檢查、在哪一步、誰負責、那一步的 trace ID
trace ID：錯誤回應有 trace_id 就用它；成功回應用 request_id（建立案件、工單狀態轉移等步驟，稽核紀錄 audit_logs 存的是同一個；
有些步驟的回應另外產生新的 request_id，不一定查得到稽核紀錄）。
整合頁是網頁，沒有 ID。10/18 以前的結果檔沒記 ID，照實寫「舊結果沒有記」。

    python -m app.common.e2e_report reports/golden_case/<結果>.json --out reports/e2e/<報告>.md
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

UNKNOWN = "（沒有對應）"
OWNERS = {"M1": "M1 報修受理（士軒）", "M2": "M2 照片辨識（閔暄）", "M3": "M3 故障分析（伯勳）", "M4": "M4 查手冊（品臻）",
          "M5": "M5 工單流程（景文）"}
SHARED = {"整合頁": "共用（組長）"}


def owner(step_name: str) -> str:
    """golden_run 每一步的名稱開頭是模組代號（例如「M4 查手冊」）；整合頁是共用。"""
    if step_name in SHARED:
        return SHARED[step_name]
    return OWNERS.get(step_name.split(" ", 1)[0], UNKNOWN)


def _trace(step: dict[str, Any]) -> str:
    if "request_id" not in step and "trace_id" not in step:
        return "舊結果沒有記"
    ident = step.get("trace_id") or step.get("request_id")
    return f"`{ident}`" if ident else "網頁，沒有"


def render(report: dict[str, Any]) -> str:
    steps, checks = report.get("steps", []), report.get("checks", [])
    passed = sum(1 for check in checks if check.get("passed"))
    ok = bool(report.get("passed")) and passed == len(checks)
    llm = report.get("llm") or {}
    lines = [f"# E2E 測試報告：Golden Case（{str(report.get('run_at', ''))[:10]}）", "",
             "> 由 `python -m app.common.e2e_report` 從 golden_run 結果檔產生（docs/08 G4）。trace ID：錯誤回應用 `trace_id`，"
             "成功回應用 `request_id`；整合頁是網頁，沒有 ID。", "",
             f"- 結果：**{'通過' if ok else '沒過'}（{passed}／{len(checks)} 項檢查）**",
             f"- 時間：{report.get('run_at')}；總耗時 {report.get('total_seconds')} 秒",
             f"- 受測 commit：`{str(report.get('git_commit', ''))[:7]}`；案件 `{report.get('case_id')}`",
             f"- 環境：{report.get('platform')}；模型 {llm.get('model')}（digest `{str(llm.get('digest', ''))[:12]}`）；"
             f"索引 {report.get('index_version')}；最大記憶體 {report.get('max_memory_mb')} MB"]
    if report.get("error"):
        lines.append(f"- 中途出錯：{report['error']}")
    lines += ["", "## 每一步", "", "| 步驟 | 動作 | 負責 | 耗時（秒） | HTTP | trace ID |", "|---|---|---|---|---|---|"]
    lines += [f"| {s['step']} | {s['name']} | {owner(s['name'])} | {s['seconds']:.2f} | {s['status_code']} | {_trace(s)} |"
              for s in steps]
    totals: dict[str, list[float]] = {}
    for step in steps:
        totals.setdefault(owner(step["name"]), []).append(step["seconds"])
    lines += ["", "## 各模組耗時", ""]
    lines += [f"- {name}：{sum(seconds):.2f} 秒（{len(seconds)} 步）"
              for name, seconds in sorted(totals.items(), key=lambda item: -sum(item[1]))]
    lines += ["", "## 失敗點", ""]
    failed = [check for check in checks if not check.get("passed")]
    if not failed:
        lines.append(f"這次沒有失敗點：{passed}／{len(checks)} 項檢查都通過。" if ok
                     else f"沒有沒過的檢查，但這次沒有跑完：{report.get('error')}")
    for check in failed:
        same = [s for s in steps if str(s["step"]) == str(check["step"])]
        who = "、".join(dict.fromkeys(owner(s["name"]) for s in same)) or UNKNOWN
        where = "；".join(f"{s['name']} HTTP {s['status_code']}、trace ID {_trace(s)}" for s in same) or "這一步沒有 API 紀錄"
        lines.append(f"- 步驟 {check['step']}｜{check['check']}｜負責：{who}｜細節：{json.dumps(check.get('detail'), ensure_ascii=False)}｜{where}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 golden_run 結果檔整理成 E2E 測試報告（docs/08 G4）")
    parser.add_argument("result", help="reports/golden_case/ 底下單次的結果檔")
    parser.add_argument("--out", help="報告寫到哪裡（沒給就印出來）")
    args = parser.parse_args(argv)
    report = json.loads(Path(args.result).read_text(encoding="utf-8"))
    if "runs" in report:
        print("這是連跑的結果檔（--repeat），請用單次的結果檔", file=sys.stderr)
        return 1
    text = render(report)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"已寫入 {args.out}")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())

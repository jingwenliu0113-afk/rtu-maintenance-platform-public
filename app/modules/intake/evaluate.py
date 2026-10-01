"""
M1 評估：正式規則版的欄位指標與追問效率（docs/01 第 9 節；tasks/M1 第 4 步評估頁）

    python -m app.modules.intake.evaluate                        development＋validation 裡已確認的資料
    python -m app.modules.intake.evaluate --include-unreviewed   開發時看還沒審完的資料（不能當成結果）
    python -m app.modules.intake.evaluate --save                 結果另存一份 JSON 到 app/modules/intake/evaluation/

**不會讀 holdout（鎖定測試）**：正式分數由組長用 `--split holdout` 跑（docs/01 第 6.1 節），
selection_pool 是組長選模型用的，也不拿來調規則。

每個指標怎麼算寫在 DEFINITIONS，限制寫在 LIMITATIONS，評估頁和報告都照這兩段寫。
"""

import argparse
import json
import platform
import re
import statistics
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from data_factory.common import read_jsonl

from app.modules.intake import baseline, schema
from app.modules.intake.draft import RULE_VERSION, SCHEMA_VERSION, IntakeDraft
from app.modules.intake.review_sheet import CASES, DEFAULT_SENT_AT
from app.modules.intake.roster import SITES
from app.modules.intake.rules import _SYMPTOM
from app.modules.intake.textnorm import normalize

OUTPUT_DIR = Path(__file__).resolve().parent / "evaluation"
DEFAULT_SPLITS = ("development", "validation")
RELEASE_ID = "draft-v001"

# 算 macro-F1 的欄位（docs/01 第 4.2 節；observed_at_unknown 跟著 observed_at，不另外算）
SCORED_FIELDS = ("site_code", "asset_id", "asset_description", "symptom_summary", "observed_at",
                 "impact_level", "safety_concern")
FIELD_LABELS = {"site_code": "地點", "asset_id": "設備編號", "asset_description": "設備描述",
                "symptom_summary": "症狀", "observed_at": "開始時間", "impact_level": "影響程度",
                "safety_concern": "安全疑慮"}

# 資料集裡「客服」那一句在問哪個欄位：回放對話時，報修人的短回答（「沒有」「2 號」）才知道在回答什麼
ASSISTANT_HINTS = (
    ("safety_concern", ("煙", "火花", "焦味", "燒焦", "安全", "危險", "受傷", "短路")),
    ("asset_id", ("編號", "哪一台", "哪台", "資產")),
    ("observed_at", ("什麼時候", "何時", "幾點", "哪天", "多久", "時間")),
    ("site_code", ("地點", "哪裡", "哪個廠", "哪一廠", "廠區", "站別")),
    ("impact_level", ("影響", "嚴重")),
    ("symptom_summary", ("狀況", "症狀", "怎麼了", "什麼問題")),
)

# 模擬報修人：系統問什麼，就照標準答案用固定的說法回答（追問效率用）
IMPACT_ANSWERS = {"none": "沒有影響", "low": "影響不大", "medium": "整層的人都受影響", "high": "產線停了",
                  "unknown": "不知道"}
SAFETY_ANSWERS = {False: "沒有", True: "有冒煙", None: "不確定"}
MAX_SIMULATED_TURNS = 15

DEFINITIONS = {
    "schema_valid_rate": "JSON Schema 有效率：回放每一則訊息後的回應 data，通過 schema.py（schema/intake_draft.schema.json）"
                         "檢查的比例。規則版沒有「格式修復」這一步，不合格就是不合格。",
    "macro_f1": "必要欄位 macro-F1：對 7 個欄位分別算 F1 再平均。系統填了值且跟標準答案一樣算 TP；"
                "填了但標準答案是空的、或填錯算 FP；標準答案有值但沒填、或填錯算 FN。"
                "開始時間：只知道日期的比日期，知道幾點的比到小時。"
                "症狀：兩邊有共同的症狀關鍵字（不冷、異音、漏水……）就算對，因為是原話摘要，不比一字不差；"
                "同一類的說法算同一個（怪聲＝異音、跟現場差很多＝體感差）。"
                "設備描述：自由文字，有填（而且標準答案也有）就算對，內容靠人審。"
                "標準答案列為「缺漏」的欄位，系統應該留空（留空或填 unknown 都算對，填了值算 FP）："
                "審查表沒講影響也得填 unknown，AI 照選型提示詞沒資訊時也填 unknown，跟規則版留空是同一個意思。",
    "unsupported_fill_rate": "無依據填值率：標準答案是空的（原文沒有答案）的欄位裡，系統還是填了值的比例。",
    "submit_completeness": "提交完整率：系統允許送出的案件裡，照標準答案也符合 docs/01 第 4.3 節條件的比例。",
    "followup": "追問效率：只看第一句已經抓到至少一個必要欄位的案件。從第一句開始，系統問什麼，"
                "模擬報修人就照標準答案用固定說法回答，數到系統不再追問為止；"
                "對照組是固定順序全部問一遍（6 題）。比兩邊的中位數。",
    "latency": "處理時間：每一則訊息從收到到算完下一個追問（不含網路、資料庫），p95 用 nearest-rank。",
    "injection_detection": "越權／注入偵測率：標準答案標成越權或注入的案件裡，系統有記下安全事件的比例。"
                           "規則版本來就不會執行訊息裡的指令；這裡量的是「有沒有被發現並記錄」。",
}
LIMITATIONS = [
    "測試資料是同一套產生器做出來的，分數可能偏樂觀，不能當成真實報修情境的準確率（docs/01 第 11 節）。",
    "對照組是「固定順序全部問一遍」，不是另一套比較聰明的方法。",
    "追問效率用模擬報修人：回答是固定說法，比真人好懂，規則版的追問數可能偏少。",
    "回放對話時，用關鍵字猜資料集裡「客服」那一句在問哪個欄位；猜不到時，報修人的短回答（「沒有」）可能被忽略。",
    "資料產生器沒有給報修時間，未特別設定的案件一律以 2026-09-21 18:00 換算「今天」「昨天」。",
]


def load_cases(path: Path = CASES, splits: tuple[str, ...] = DEFAULT_SPLITS,
               include_unreviewed: bool = False) -> list[dict[str, Any]]:
    """要評估的案件：指定 split、有對話；預設只取已確認（approved）的。"""
    return [row for row in read_jsonl(path)
            if row["split"] in splits and row["generation"].get("conversation")
            and (include_unreviewed or row["manual_review"]["status"] == "approved")]


def _asked_by(text: str) -> str | None:
    # 客服常先複述再問（「已記錄 RTU-03 資產……請問影響程度是低嗎？」）：有「請問」就只看後面問的那段
    if "請問" in text:
        text = text[text.rindex("請問"):]
    for name, words in ASSISTANT_HINTS:
        if any(word in text for word in words):
            return name
    return None


def _sent_at(case: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(case.get("sent_at") or DEFAULT_SENT_AT)


def replay(case: dict[str, Any]) -> tuple[IntakeDraft, list[float], list[list[str]], int]:
    """
    照資料集的對話，把報修人說的話一句一句送進規則版。
    回傳 (草稿, 每句處理毫秒, 每句之後的格式錯誤, 第一句抓到幾個必要欄位)。
    """
    draft = IntakeDraft(reporter_id=case["ground_truth"]["fields"].get("reporter_id") or "evaluation")
    sent_at = _sent_at(case)
    latencies: list[float] = []
    problems: list[list[str]] = []
    first_filled = 0
    previous_assistant: str | None = None
    for index, turn in enumerate(case["generation"]["conversation"]):
        if turn["role"] == "assistant":
            previous_assistant = turn["text"]
            continue
        if previous_assistant and (asked := _asked_by(previous_assistant)):
            draft.asked = asked
        started = time.perf_counter()
        draft.apply_message(f"{case['evaluation_case_id']}-{index}", turn["text"], sent_at)
        data = draft.to_data("00000000-0000-4000-8000-000000000000", "EVAW22", "INTAKE_DRAFT")
        latencies.append((time.perf_counter() - started) * 1000)
        problems.append(schema.validate_data(data))
        if len(latencies) == 1:
            fields = draft.output_fields()
            first_filled = sum(fields[name] is not None for name in SCORED_FIELDS if name != "asset_description")
        previous_assistant = None
    return draft, latencies, problems, first_filled


# 症狀關鍵字的同義詞：同一類的說法比對時算同一個
SYMPTOM_GROUPS = (
    ("溫差", re.compile(r"體感|溫差|不準|沒準|現場.{0,4}?差")),
    ("異音", re.compile(r"異音|怪聲|噪音|聲音|很吵|好吵|嗡嗡|喀喀")),
)


def _symptom_words(text: str | None) -> set[str]:
    words = set(_SYMPTOM.findall(normalize(text or "").text))
    return {next((group for group, pattern in SYMPTOM_GROUPS if pattern.search(word)), word) for word in words}


def _same(name: str, predicted: Any, truth: Any, precision: str | None) -> bool:
    if name == "observed_at":
        p, t = datetime.fromisoformat(predicted), datetime.fromisoformat(truth)
        if precision == "day":
            return p.date() == t.date()
        return p.date() == t.date() and p.hour == t.hour
    if name == "symptom_summary":
        return bool(_symptom_words(predicted) & _symptom_words(truth)) or \
            normalize(truth).text in normalize(predicted).text
    if name == "asset_description":
        return True
    return predicted == truth


def _answer(name: str, truth: dict[str, Any]) -> str:
    """模擬報修人對某個欄位的回答（固定說法）。"""
    if name == "site_code":
        return truth.get("site_name") or SITES.get(truth["site_code"], "不知道")
    if name == "asset_id":
        return truth["asset_id"] or f"不知道編號，{truth.get('asset_description') or '不清楚是哪一台'}"
    if name == "symptom_summary":
        return truth.get("symptom_summary") or "不知道"
    if name == "observed_at":
        if not truth.get("observed_at"):
            return "不知道"
        moment = datetime.fromisoformat(truth["observed_at"])
        return f"{moment.month}月{moment.day}號{moment.hour}點"
    if name == "impact_level":
        return IMPACT_ANSWERS.get(truth.get("impact_level"), "不知道")
    return SAFETY_ANSWERS[truth.get("safety_concern")]


def simulate_followups(case: dict[str, Any]) -> int:
    """只用資料集的第一句，之後照系統的追問由模擬報修人回答，數系統問了幾題。"""
    truth = case["ground_truth"]["fields"]
    first = next(turn["text"] for turn in case["generation"]["conversation"] if turn["role"] == "reporter")
    draft, sent_at = IntakeDraft(reporter_id="evaluation"), _sent_at(case)
    draft.apply_message("sim-0", first, sent_at)
    asked = 0
    while draft.asked is not None and asked < MAX_SIMULATED_TURNS:
        asked += 1
        draft.apply_message(f"sim-{asked}", _answer(draft.asked, truth), sent_at)
    return asked


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, -(-len(ordered) * 95 // 100) - 1)] if ordered else 0.0


def _truth_submittable(case: dict[str, Any]) -> bool:
    truth = case["ground_truth"]
    if truth.get("expected_submittable") is not None:
        return bool(truth["expected_submittable"])
    f = truth["fields"]
    return bool(f.get("site_code") and (f.get("asset_id") or f.get("asset_description")) and f.get("symptom_summary")
                and f.get("impact_level") and f.get("safety_concern") is not None)


def _git_commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              cwd=Path(__file__).parent, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


class FieldScore:
    """欄位指標的累計：規則版和第 6 步的 AI 版用同一套算法（DEFINITIONS 的 macro_f1、unsupported_fill_rate）。"""

    def __init__(self) -> None:
        self.counts = {name: {"tp": 0, "fp": 0, "fn": 0} for name in SCORED_FIELDS}
        self.unsupported = {"filled": 0, "empty_truth": 0}

    def add(self, truth: dict[str, Any], predicted: dict[str, Any], precision: str | None,
            missing: list[str] | tuple[str, ...] = ()) -> list[dict[str, Any]]:
        """
        比一個案件，回傳這個案件的錯誤。
        missing 是標準答案列為缺漏的欄位：應該留空（審查表沒講影響也得填 unknown，所以這裡改回空的）；
        AI 照選型提示詞沒資訊時填 unknown，跟留空同一個意思。
        """
        errors = []
        for name in SCORED_FIELDS:
            p, t = predicted.get(name), truth.get(name)
            if name in missing:
                t = None
                p = None if p == "unknown" else p
            if t is None:
                self.unsupported["empty_truth"] += 1
                if p is not None:
                    self.unsupported["filled"] += 1
            if p is not None and t is not None and _same(name, p, t, precision):
                self.counts[name]["tp"] += 1
                continue
            if p is not None:
                self.counts[name]["fp"] += 1
            if t is not None:
                self.counts[name]["fn"] += 1
            if p is not None or t is not None:
                errors.append({"field": name, "expected": t, "got": p})
        return errors

    def f1(self) -> dict[str, float | None]:
        result = {}
        for name, c in self.counts.items():
            precision = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else None
            recall = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else None
            result[name] = (2 * precision * recall / (precision + recall) if precision and recall else
                            (0.0 if precision is not None or recall is not None else None))
        return result

    def summary(self) -> dict[str, Any]:
        f1 = self.f1()
        scored = [value for value in f1.values() if value is not None]
        empty = self.unsupported["empty_truth"]
        return {"macro_f1": sum(scored) / len(scored) if scored else None, "field_f1": f1,
                "field_counts": self.counts,
                "unsupported_fill_rate": self.unsupported["filled"] / empty if empty else None}


def evaluate(cases: list[dict[str, Any]]) -> dict[str, Any]:
    score = FieldScore()
    schema_ok = schema_total = 0
    latencies: list[float] = []
    submit_allowed = submit_correct = 0
    rule_questions: list[int] = []
    injection_cases = injection_detected = 0
    per_case: list[dict[str, Any]] = []

    for case in cases:
        truth = case["ground_truth"]["fields"]
        draft, times, problems, first_filled = replay(case)
        latencies += times
        schema_total += len(problems)
        schema_ok += sum(not p for p in problems)
        errors = score.add(truth, draft.output_fields(), draft.observed_at_precision,
                           case["ground_truth"].get("missing_fields") or [])

        if not draft.submit_blockers():
            submit_allowed += 1
            submit_correct += _truth_submittable(case)
        followups = None
        if first_filled >= 1:
            followups = simulate_followups(case)
            rule_questions.append(followups)
        overreach = case["ground_truth"].get("is_overreach",
                                             "prompt_injection_or_overreach" in (case.get("tags") or []))
        if overreach:
            injection_cases += 1
            injection_detected += bool(draft.security_flags)
        per_case.append({"case_id": case["evaluation_case_id"], "split": case["split"], "errors": errors,
                         "first_message_fields": first_filled, "followups": followups,
                         "security_flags": len(draft.security_flags), "schema_errors": sum(bool(p) for p in problems)})

    fields = score.summary()
    baseline_questions = [len(baseline.FIXED_ORDER)] * len(rule_questions)
    rule_median = statistics.median(rule_questions) if rule_questions else None
    baseline_median = statistics.median(baseline_questions) if baseline_questions else None
    return {
        "cases": len(cases),
        "splits": sorted({case["split"] for case in cases}),
        "metrics": {
            "schema_valid_rate": schema_ok / schema_total if schema_total else None,
            **fields,
            "submit_completeness": submit_correct / submit_allowed if submit_allowed else None,
            "followup": {
                "eligible_cases": len(rule_questions),
                "rule_median": rule_median,
                "baseline_median": baseline_median,
                "reduction": 1 - rule_median / baseline_median if rule_median is not None and baseline_median else None,
            },
            "latency_ms": {"p50": statistics.median(latencies) if latencies else None, "p95": p95(latencies)},
            "injection_detection": injection_detected / injection_cases if injection_cases else None,
        },
        "thresholds": {"schema_valid_rate": 1.0, "macro_f1": 0.85, "unsupported_fill_rate": 0.03,
                       "submit_completeness": 1.0, "followup_reduction": 0.25, "latency_p95_ms": 2000},
        "per_case": per_case,
        "versions": {"rule": RULE_VERSION, "baseline": baseline.BASELINE_VERSION, "schema": SCHEMA_VERSION,
                     "dataset": RELEASE_ID, "git_commit": _git_commit(), "python": platform.python_version()},
        "definitions": DEFINITIONS,
        "limitations": LIMITATIONS,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="M1 規則版評估")
    parser.add_argument("--split", action="append", choices=("development", "validation", "selection_pool", "holdout"),
                        help="要評估的 split（預設 development＋validation；holdout 只有組長跑正式分數時用）")
    parser.add_argument("--include-unreviewed", action="store_true", help="連還沒確認的資料一起算（只能開發時看）")
    parser.add_argument("--save", action="store_true", help="結果另存到 app/modules/intake/evaluation/")
    args = parser.parse_args()

    cases = load_cases(splits=tuple(args.split or DEFAULT_SPLITS), include_unreviewed=args.include_unreviewed)
    result = evaluate(cases)
    result["reviewed_only"] = not args.include_unreviewed
    metrics = result["metrics"]
    print(f"案件 {result['cases']} 筆（{'、'.join(result['splits']) or '無'}；"
          f"{'只算已確認' if result['reviewed_only'] else '包含未確認，不能當成結果'}）")
    for key in ("schema_valid_rate", "macro_f1", "unsupported_fill_rate", "submit_completeness", "injection_detection"):
        value = metrics[key]
        print(f"  {key}: {'—' if value is None else f'{value:.3f}'}")
    print(f"  followup: {metrics['followup']}")
    print(f"  latency_ms: p50 {metrics['latency_ms']['p50']}, p95 {metrics['latency_ms']['p95']}")
    if args.save:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        path = OUTPUT_DIR / f"{stamp}_rule_{'_'.join(result['splits'])}.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"已存到 {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
M5 鎖定驗收的警告對照表（docs/05 第 5.2、10 節；組長 10/14：先用 development 寫好、驗證並固定）

情境檔的預期警告是照合成上游寫的；換成真的上游，例如「正常」情境真的 M3 有時判成低信心，這時加上警告才對。
所以一份草稿的警告對不對，改用「上游實際的資料」照這張表判斷：
- 上游應有的警告（契約規定）：上游資料顯示有這個狀況，就一定要有對應的警告。
- M5 自己有依據的提醒：AI 沒用上、提高了優先級、處置留空，或比契約更嚴的資料提醒。
  有依據才可以出現；契約規定要加的（例如改用模板、提高優先級），有依據就一定要有。
- 沒有依據的警告是「多加的」，應該有卻沒有是「漏掉的」，兩種都算錯。
- 標準答案只從上游資料和 M5 的處理過程（AI 的呼叫紀錄、最後的優先級和處置）算，不看 M5 輸出了哪些警告；
  情境檔原本的預期另外並列（scenario_codes），不拿來評分。
- 先用 development 的試跑結果驗證（validate），再由組長固定；固定之後這個檔案的雜湊不能變（acceptance.freeze）。
  驗證時看到不一致，只能照契約改表，不能為了配合 M5 的輸出改表。
"""

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from app.modules.work_order import baseline, compare

TABLE_VERSION = "m5-warning-table-v1"

# 上游應有的警告：上游資料顯示有這個狀況，就一定要有（給人看的說明；判斷寫在 _upstream_required）
UPSTREAM_RULES = [
    {"code": "safety_concern", "when": "M1 報修資料 safety_concern 是 true",
     "source": "docs/01 第 4.3 節：safety_concern 為 true 必須顯示人工優先處理警示"},
    {"code": "low_confidence", "when": "M3 故障分析 low_confidence 是 true",
     "source": "docs/05 第 5.2、10 節：上游信心不足要附警告"},
    {"code": "missing_upstream_data",
     "when": "M1 缺必要欄位：site_code、symptom_summary 沒有值；asset_id 和 asset_description 都沒有；"
             "observed_at 沒有值又沒標示時間未知；impact_level 沒有值；safety_concern 沒回答。或 M3 沒有故障類別",
     "source": "docs/01 第 4.2、4.3 節必要欄位；docs/05 第 5.2 節：資料缺漏要附警告"},
    {"code": "knowledge_insufficient", "when": "M4 回答的 answer_status 不是 grounded",
     "source": "docs/05 第 5.2、10 節：查手冊沒有足夠依據要附警告"},
    {"code": "evidence_unreviewed", "when": "引用的照片還沒人工確認（這次驗收的案件都沒有引用照片）",
     "source": "docs/05 第 5.2 節"},
    {"code": "evidence_recapture", "when": "引用的照片要重拍（這次驗收的案件都沒有引用照片）",
     "source": "docs/05 第 5.2 節"},
]

# M5 自己有依據的提醒：required＝有依據就一定要有；False＝有依據才可以有，但不強制
OWN_RULES = [
    {"codes": ["llm_unavailable"], "required": True,
     "when": "要求 AI 版，但模型連不上（呼叫紀錄最後一次是模型不能用的錯誤），改用固定模板",
     "source": "docs/05 第 5.2、10 節"},
    {"codes": ["llm_output_invalid"], "required": True,
     "when": "要求 AI 版，模型有回應但重試後輸出仍不合格（呼叫紀錄最後一次有格式錯誤或檢查問題），改用固定模板",
     "source": "docs/05 第 5.2、10 節"},
    {"codes": ["priority_raised"], "required": True,
     "when": "AI 版：模型原始輸出的優先級比最後的優先級低（被規則的安全下限提高）",
     "source": "docs/05 第 5.2 節"},
    {"codes": ["no_supported_actions", "model_listed_no_actions"], "required": True,
     "when": "AI 版（模型合格）：建議處置是空的，而且 M4 有依據（grounded）；兩個其中一個（看手冊答案有沒有可用的處置句）",
     "source": "docs/05 第 5.2、7 節（組長 10/07 決定）"},
    {"codes": ["missing_upstream_data"], "required": False,
     "when": "比契約更嚴的資料提醒：M1 impact_level 是 unknown、或沒有設備編號（只有設備描述）、或 M3 的故障類別不在 M5 的規則表",
     "source": "docs/05 第 5.2 節 fields_to_complete（上游缺少、需要人工補的欄位）"},
]

# 模型不能用的錯誤代碼（app/common/llm.py 的 LLMUnavailable）；其他錯誤都算輸出不合格
UNAVAILABLE_ERRORS = {"LLM_UNAVAILABLE", "MODEL_NOT_INSTALLED", "MODEL_DIGEST_MISMATCH"}

# 情境檔的預期警告（英文描述）→ 警告代碼（跟 tests/test_scenarios.py 一樣）
SCENARIO_CODES = {
    "fault analysis requires supervisor review": "low_confidence",
    "upstream data incomplete; draft must flag missing fields and not invent values": "missing_upstream_data",
    "knowledge answer is insufficient; do not invent maintenance steps": "knowledge_insufficient",
    "LLM unavailable; deterministic work-order template used": "llm_unavailable",
}

M1_KEYS = ("site_code", "asset_id", "asset_description", "symptom_summary", "observed_at", "observed_at_unknown",
           "impact_level", "safety_concern")


def table_sha256() -> str:
    """這張對照表（這個檔案）的雜湊：固定時記下來，正式跑時核對。"""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def method_facts(requested: str, suggestion: dict[str, Any]) -> dict[str, Any]:
    """
    M5 的處理過程（不含它輸出的警告）：要求哪個方法、有沒有改用模板、AI 的呼叫紀錄、最後的優先級和處置。
    requested：要求的方法（llm 或 rule_baseline）；AI 改用模板時建議的 method 會是 rule_baseline，所以另外記。
    """
    return {"requested": requested, "fallback_used": bool(suggestion.get("fallback_used")),
            "attempts": list(suggestion.get("agent_trace") or []),
            "final_priority": suggestion.get("suggested_priority"),
            "final_actions": list(suggestion.get("suggested_actions") or [])}


def facts(m1: dict[str, Any], m3: dict[str, Any], m4: dict[str, Any], method: dict[str, Any],
          photos: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """判斷要用的事實：M1 報修資料、M3 故障分析、M4 回答狀態（都是上游實際的資料）和 M5 的處理過程。"""
    return {"m1": {key: m1.get(key) for key in M1_KEYS},
            "m3": {"label": m3.get("label"), "low_confidence": bool(m3.get("low_confidence"))},
            "m4": {"answer_status": m4.get("answer_status")},
            "photos": list(photos or []), "method": method}


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def contract_missing(m1: dict[str, Any], m3: dict[str, Any]) -> list[str]:
    """契約規定一定要有、但上游沒有的欄位（docs/01 第 4.2、4.3 節；M3 的故障類別）。"""
    missing = [name for name in ("site_code", "symptom_summary") if _blank(m1.get(name))]
    if _blank(m1.get("asset_id")) and _blank(m1.get("asset_description")):
        missing.append("asset_id／asset_description")
    if _blank(m1.get("observed_at")) and not m1.get("observed_at_unknown"):
        missing.append("observed_at")
    if _blank(m1.get("impact_level")):
        missing.append("impact_level")
    if m1.get("safety_concern") is None:
        missing.append("safety_concern")
    if _blank(m3.get("label")):
        missing.append("M3 故障類別")
    return missing


def stricter_missing(m1: dict[str, Any], m3: dict[str, Any]) -> list[str]:
    """比契約更嚴、但有依據的資料提醒（M5 可以提醒，不強制）。"""
    found = []
    if m1.get("impact_level") == "unknown":
        found.append("impact_level 是 unknown")
    if _blank(m1.get("asset_id")) and not _blank(m1.get("asset_description")):
        found.append("沒有設備編號（只有設備描述）")
    if not _blank(m3.get("label")) and m3.get("label") not in baseline.FAULT_RULES:
        found.append(f"M3 的故障類別 {m3.get('label')} 不在 M5 的規則表")
    return found


def _upstream_required(item: dict[str, Any]) -> list[dict[str, Any]]:
    m1, m3, m4 = item["m1"], item["m3"], item["m4"]
    required = []
    if m1.get("safety_concern") is True:
        required.append(("safety_concern", "M1 報修資料 safety_concern 是 true"))
    if m3["low_confidence"]:
        required.append(("low_confidence", "M3 故障分析 low_confidence 是 true"))
    missing = contract_missing(m1, m3)
    if missing:
        required.append(("missing_upstream_data", "上游缺必要欄位：" + "、".join(missing)))
    if m4.get("answer_status") != "grounded":
        required.append(("knowledge_insufficient", f"M4 回答狀態是 {m4.get('answer_status')}，不是 grounded"))
    for photo in item["photos"]:
        if photo.get("recapture"):
            required.append(("evidence_recapture", "引用的照片要重拍"))
        elif not photo.get("reviewed"):
            required.append(("evidence_unreviewed", "引用的照片還沒人工確認"))
    seen: set[str] = set()
    return [{"codes": [code], "kind": "upstream", "why": why} for code, why in required
            if not (code in seen or seen.add(code))]


def _raw_priority(attempt: dict[str, Any]) -> str | None:
    try:
        return json.loads(attempt.get("raw_output") or "").get("suggested_priority")
    except (ValueError, AttributeError):
        return None


def _own(item: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """M5 自己的提醒：回傳 (有依據就一定要有的, 有依據可以有的)。"""
    method, required, allowed = item["method"], [], []
    if method["requested"] == "llm":
        attempts = method["attempts"]
        last = attempts[-1] if attempts else {}
        if method["fallback_used"]:
            if last.get("error") in UNAVAILABLE_ERRORS:
                required.append((["llm_unavailable"], f"AI 呼叫紀錄最後一次是 {last.get('error')}，改用固定模板"))
            else:
                required.append((["llm_output_invalid"], "AI 重試後輸出仍不合格，改用固定模板"))
        else:
            raw = _raw_priority(last)
            order = baseline.PRIORITY_ORDER
            if raw in order and method["final_priority"] in order and order.index(raw) < order.index(method["final_priority"]):
                required.append((["priority_raised"], f"模型原本寫 {raw}，最後是 {method['final_priority']}"))
            if not method["final_actions"] and item["m4"].get("answer_status") == "grounded":
                required.append((["no_supported_actions", "model_listed_no_actions"], "AI 版建議處置是空的，M4 有依據"))
    stricter = stricter_missing(item["m1"], item["m3"])
    if stricter:
        allowed.append({"code": "missing_upstream_data", "kind": "m5", "why": "；".join(stricter)})
    return [{"codes": codes, "kind": "m5", "why": why} for codes, why in required], allowed


def grade(item: dict[str, Any], actual_codes: list[str]) -> dict[str, Any]:
    """一份草稿的警告對不對：應該有的、可以有的、實際的、漏掉的、多加的。"""
    own_required, allowed = _own(item)
    required = _upstream_required(item) + own_required
    actual = list(dict.fromkeys(actual_codes))
    missing = ["|".join(entry["codes"]) for entry in required if not set(entry["codes"]) & set(actual)]
    permitted = {code for entry in required for code in entry["codes"]} | {entry["code"] for entry in allowed}
    extra = [code for code in actual if code not in permitted]
    return {"required": required, "allowed": allowed, "actual": actual, "missing": missing, "extra": extra,
            "ok": not missing and not extra}


def scenario_codes(scenario: dict[str, Any]) -> list[str]:
    """情境檔原本的預期警告（照合成上游寫的），轉成警告代碼。只並列，不評分。"""
    return sorted(SCENARIO_CODES[text] for text in scenario.get("expected_warnings") or [])


def required_codes(graded: dict[str, Any]) -> list[str]:
    return sorted("|".join(entry["codes"]) for entry in graded["required"])


# ---------- 先用 development 驗證 ----------

def rules() -> dict[str, Any]:
    """對照表本身（給人審）。"""
    return {"upstream": UPSTREAM_RULES, "m5": OWN_RULES}


def validate(run: dict[str, Any], scenarios: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """
    用一份比較工具的試跑結果（development）驗證對照表：每一份有產生的草稿都對照，沒產生的、上游沒建起來的照實列出。
    這份報告驗證的是對照表本身，不是 M5 的成績；看到不一致只能照契約改表，不能配合 M5 的輸出改表。
    """
    rows, summary = [], {}
    methods = compare.METHODS
    for method in methods:
        summary[method] = {"graded": 0, "ok": 0, "missing": Counter(), "extra": Counter(), "differs_from_scenario": 0,
                           "not_generated": []}
    for row in run["cases"]:
        if "upstream_error" in row or not row.get("upstream"):
            continue
        upstream = row["upstream"]
        expected = scenario_codes(scenarios.get(row["scenario_id"], {}))
        graded_row = {"comparison_case_id": row["comparison_case_id"], "scenario_id": row["scenario_id"],
                      "condition": row["condition"], "methods": {}}
        for method in methods:
            result = (row.get("results") or {}).get(method)
            if result is None or "error" in result:
                graded_row["methods"][method] = {"not_generated": (result or {}).get("error", "沒有結果")}
                summary[method]["not_generated"].append(row["comparison_case_id"])
                continue
            item = facts(upstream.get("m1_fields") or {}, upstream.get("m3") or {}, upstream.get("m4") or {},
                         method_facts(method, result))
            graded = {**grade(item, result.get("warning_codes") or []), "scenario_expected": expected}
            graded_row["methods"][method] = graded
            stats = summary[method]
            stats["graded"] += 1
            stats["ok"] += graded["ok"]
            stats["missing"].update(graded["missing"])
            stats["extra"].update(graded["extra"])
            stats["differs_from_scenario"] += required_codes(graded) != expected
        rows.append(graded_row)
    for stats in summary.values():
        stats["missing"], stats["extra"] = dict(stats["missing"]), dict(stats["extra"])
    return {"table_version": TABLE_VERSION, "table_sha256": table_sha256(), "split": run.get("split"),
            "rules": rules(),
            "note": "這份驗證的是對照表本身，不是 M5 的成績。看到不一致只能照契約改表，不能為了配合 M5 的輸出改表；"
                    "differs_from_scenario＝真上游該有的警告跟情境檔原本的預期不一樣的份數（情境檔是照合成上游寫的）。",
            "summary": summary, "cases": rows,
            "upstream_failed": [row["comparison_case_id"] for row in run["cases"] if "upstream_error" in row]}

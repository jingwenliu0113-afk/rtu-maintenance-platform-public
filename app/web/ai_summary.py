"""
整合頁的「案件 AI 摘要」（組長 2026-10-10 決定：產品定位「AI 先做、人核准」，整合頁加一個看得見的 AI 功能）

- 主管或稽核在整合頁按一下，用選定的本機模型（app/common/llm.py）把這個案件的紀錄整理成最多 6 句
- 給模型的不是原始檔案，是整合頁已經在顯示的重點（facts_from_view）：案件狀態、M1～M5 各自的重點欄位；
  沒有資料的模組不會出現，檔案位置、雜湊也不會給模型
- 每一句都要標來源模組；引用了「還沒有資料」的模組、寫到案件沒走過的狀態、或含建議／處置字眼的句子直接丟掉
  （check_lines），畫面只顯示留下來的。這是最低限度的檢查，擋不住所有編造，所以每句都標來源給人對照
- 只讀：不寫入資料庫、不改任何狀態、不留稽核紀錄以外的東西；AI 不做任何決定，決定還是在人工決策那一段
- 模型沒開 → llm.LLMUnavailable；輸出不合格 → llm.LLMOutputInvalid；都由頁面接住顯示說明
"""

import json
from typing import Any

from app import web
from app.common import llm
from app.modules.fault_analysis.domain import LABEL_NAMES_ZH

MAX_LINES = 6
MODULE_LABELS = {"case": "案件", "m1": "M1 報修受理", "m2": "M2 照片辨識", "m3": "M3 故障分析",
                 "m4": "M4 查手冊", "m5": "M5 工單"}

SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["lines"],
    "properties": {"lines": {
        "type": "array", "minItems": 1, "maxItems": MAX_LINES,
        "items": {"type": "object", "additionalProperties": False, "required": ["text", "sources"],
                  "properties": {"text": {"type": "string", "maxLength": 120},
                                 "sources": {"type": "array", "minItems": 1,
                                             "items": {"type": "string", "enum": list(MODULE_LABELS)}}}}}},
}

SYSTEM = (
    "你是維運案件的摘要助手。你只能根據使用者給的 JSON 資料寫摘要：資料裡沒有的事一律不能寫，不能推測原因，"
    "也不能建議處置（處置由工單流程和主管決定）。用繁體中文，最多 6 句，每句不超過 60 字、講一件事；"
    "每句都要在 sources 標出來源模組代號（case、m1、m2、m3、m4、m5），而且只能標資料裡有的模組。"
    "信心是 null 就寫「沒有信心數值」；案件狀態用資料裡的中文名稱；不要重複同一件事。"
)


def facts_from_view(view: dict[str, Any]) -> dict[str, Any]:
    """整合頁視圖（app/common/cases.py）→ 給模型的重點。沒有資料的模組不放；不放檔案位置、雜湊。"""
    case = view["case"]
    facts: dict[str, Any] = {"case": {
        "state": case.get("state"),
        "state_label": web.STATE_LABELS.get(case.get("state"), case.get("state")),
        "site_code": case.get("site_code"),
        "created_at": web.taipei_time(case.get("created_at")),
        "updated_at": web.taipei_time(case.get("updated_at")),
        "transitions": [f"{web.STATE_LABELS.get(t['to_state'], t['to_state'])}（{t['role']}，"
                        f"{web.taipei_time(t['created_at'])}）" for t in view.get("state_transitions") or []],
    }}
    intake = view.get("intake") or []
    if intake:
        facts["m1"] = {"versions": max(item["version"] for item in intake),
                       "submitted_at": web.taipei_time(intake[-1]["created_at"])}
    evidence, ocr_results = view.get("evidence") or [], view.get("ocr_results") or []
    if evidence or ocr_results:
        facts["m2"] = {"photos": len(evidence),
                       "ocr_results": [{"model_version": item.get("model_version"),
                                        "review_status": item.get("review_status")} for item in ocr_results]}
    analyses = view.get("fault_analyses") or []
    if analyses:
        latest = analyses[-1]
        facts["m3"] = {"label": latest.get("label"), "confidence": latest.get("confidence"),
                       "low_confidence": bool(latest.get("low_confidence")),
                       "model_version": latest.get("model_version"), "analyses": len(analyses)}
    answers = view.get("knowledge_answers") or []
    if answers:
        latest = answers[-1]
        cites = [c for c in (view.get("citations") or []) if c.get("knowledge_answer_id") == latest["knowledge_answer_id"]]
        facts["m4"] = {"answer_status": latest.get("answer_status"), "refusal_reason": latest.get("refusal_reason"),
                       "citations": [_citation_label(c) for c in cites], "answers": len(answers)}
    wo = view.get("work_order")
    if wo:
        facts["m5"] = {"title": wo.get("title"), "priority": wo.get("priority"), "version": wo.get("version"),
                       "assignee_id": wo.get("assignee_id"), "warnings": len(wo.get("warnings") or []),
                       "completion": (wo.get("completion") or {}).get("work_summary"),
                       "verification": (wo.get("verification") or {}).get("note")}
    return facts


def _citation_label(citation: dict[str, Any]) -> str:
    label = str(citation.get("document_id") or "")
    if citation.get("page"):
        label += f" 第 {citation['page']} 頁"
    if citation.get("section"):
        label += f"「{citation['section']}」"
    return label


def available_modules(view: dict[str, Any]) -> set[str]:
    return set(facts_from_view(view))


# AI 不做決定、不建議處置（處置由 M5 和主管決定）：句子裡有這些字就丟掉
# 只抓「叫人去做」的寫法；「技師已更換零件」「主管已確認恢復正常」是完工／驗收紀錄裡的事實，要留下（10/10 組長反例）
ADVICE_WORDS = ("建議", "應該", "應立即", "請技師", "請主管", "請盡快", "請直接", "請先", "需更換", "需要更換", "必須更換",
                "立即", "馬上", "操作步驟")
# M3 沒把握（信心不足、沒有結果）時，不能把故障講成確認過的
CONFIRM_WORDS = ("已確認", "確認為", "確定是", "確定為", "判定為", "證實")
M3_UNSURE_LABELS = (None, "", "unknown")


def _allowed_state_labels(facts: dict[str, Any]) -> set[str]:
    """這個案件走過的狀態名稱（現在的狀態＋歷程裡出現過的）。"""
    allowed = {facts["case"].get("state_label") or ""}
    for item in facts["case"].get("transitions") or []:
        allowed.add(item.split("（", 1)[0])
    return {label for label in allowed if label}


def _state_words(label: str) -> set[str]:
    """一個狀態名稱的幾種寫法：「已結案」也抓「結案」（「已經結案」「結案了」都算）。"""
    words = {label, label.split("（", 1)[0]}
    if label.startswith("已"):
        words.add(label[1:])
        words.add(label.split("（", 1)[0][1:])
    return {w for w in words if len(w) >= 2}


def _m3_unsure(facts: dict[str, Any]) -> bool:
    m3 = facts.get("m3")
    return bool(m3) and (bool(m3.get("low_confidence")) or m3.get("label") in M3_UNSURE_LABELS)


def _contradicts(text: str, facts: dict[str, Any] | None) -> bool:
    """
    句子跟資料對不上就算矛盾：
    - 提到這個案件沒走過的狀態（還在待核准卻寫「已結案」「已經結案」「結案了」）
    - 提到的故障名稱不是 M3 判的那一類（M3 判風門卡住，卻寫送風溫度感測器偏移）
    - M3 沒把握（信心不足或沒有結果）卻寫「已確認」「判定為」
    """
    if not facts:
        return False
    norm = text.replace("已經", "已")
    allowed = _allowed_state_labels(facts)
    scrubbed = norm
    for label in sorted(allowed, key=len, reverse=True):   # 先把走過的狀態名稱遮掉，免得「待主管核准」被「核准」誤判
        scrubbed = scrubbed.replace(label, "＊")
    for label in web.STATE_LABELS.values():
        if label not in allowed and any(word in scrubbed for word in _state_words(label)):
            return True
    m3 = facts.get("m3")
    if m3:
        current = LABEL_NAMES_ZH.get(m3.get("label") or "unknown", "")
        others = [name for key, name in LABEL_NAMES_ZH.items() if name != current and key not in ("normal", "unknown")]
        if any(name in text for name in others):
            return True
        # 只擋「把故障講成確認過的」：句子要同時提到故障（故障名稱或「故障」二字）才算；
        # 「主管已確認設備恢復正常」是驗收紀錄的事實，不擋
        fault_words = [name for key, name in LABEL_NAMES_ZH.items() if key not in ("normal", "unknown")] + ["故障"]
        if (_m3_unsure(facts) and any(word in text for word in CONFIRM_WORDS)
                and any(word in text for word in fault_words)):
            return True
    return False


ANSWER_STATUS_ZH = {"grounded": "有依據", "insufficient_evidence": "證據不足", "conflicting_sources": "文件互相衝突",
                    "blocked_input": "擋下的輸入"}


def notices_from_facts(facts: dict[str, Any]) -> list[str]:
    """沒把握的地方用固定規則提示（不是 AI 寫的），每次都會顯示，不靠模型記得講。"""
    notices: list[str] = []
    if _m3_unsure(facts):
        notices.append("M3 故障分析信心不足或沒有結果：需人工確認，不能當成已確認的故障")
    m4 = facts.get("m4")
    if m4 and m4.get("answer_status") != "grounded":
        notices.append(f"M4 查手冊：{ANSWER_STATUS_ZH.get(m4.get('answer_status'), m4.get('answer_status'))}，沒有可用的手冊答案")
    m5 = facts.get("m5")
    if m5 and m5.get("warnings"):
        notices.append(f"M5 工單有 {m5['warnings']} 個警告，核准前請到主管頁看")
    return notices


def check_lines(lines: list[dict[str, Any]], available: set[str],
                facts: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], int]:
    """
    只留下站得住的句子；回傳 (留下的, 丟掉幾句)。丟掉的情況：
    空句子；來源不是資料裡有的模組；跟資料矛盾（沒走過的狀態、不是 M3 判的故障名稱、M3 沒把握卻說已確認）；
    含建議、處置這類字（AI 不做決定）。
    這只是最低限度的檢查，擋不住所有編造；所以畫面上每句都標來源，給人對照用。
    """
    kept: list[dict[str, Any]] = []
    dropped = 0
    for line in lines[:MAX_LINES]:
        text = str(line.get("text") or "").strip()
        sources = [s for s in (line.get("sources") or []) if s in MODULE_LABELS]
        if (not text or not sources or any(s not in available for s in sources)
                or any(word in text for word in ADVICE_WORDS) or _contradicts(text, facts)):
            dropped += 1
            continue
        kept.append({"text": text, "sources": sources, "labels": [MODULE_LABELS[s] for s in sources]})
    return kept, dropped


def ask_model(system: str, prompt: str, schema: dict[str, Any]) -> llm.LLMResult:
    """叫共用的模型介面（測試會換成假模型）。"""
    return llm.generate_json(module="web", system=system, prompt=prompt, schema=schema)


def generate(view: dict[str, Any]) -> dict[str, Any]:
    """產生一次摘要。模型的問題（沒開、輸出不合格）直接往外丟，由頁面顯示說明。"""
    facts = facts_from_view(view)
    result = ask_model(SYSTEM, json.dumps(facts, ensure_ascii=False, indent=1), SCHEMA)
    kept, dropped = check_lines(list(result.data.get("lines") or []), set(facts), facts=facts)
    return {"lines": kept, "dropped": dropped, "model_version": result.model_version,
            "processing_ms": result.processing_ms, "notices": notices_from_facts(facts)}

"""
報修草稿：把多則訊息的抽取結果合成一份，決定缺什麼、矛盾什麼、下一個要問什麼（docs/01 第 3 節第 3 點）。

這裡全是純邏輯：不碰資料庫、不看時鐘（時間來自訊息的 sent_at），每一條規則都能單獨測。
輸出格式照 docs/01 第 4、5.3 節。

合併規則：
- 地點、設備、開始時間：同一欄位後來講了不一樣的值，又沒說「不對、應該是」→ 矛盾，兩個都記下來、不選邊；
  被問到這個矛盾時的回答，或明確的更正，才會解開
- 症狀：累加，每則訊息講到的現象都留著
- 影響程度：取講過最嚴重的；被問到時的回答直接採用
- 安全疑慮：任何一則講到危險跡象就是 true，不會被後面的「沒有」蓋掉（寧可多報）
- 人工修正（PATCH）優先於規則版，另記在 manual_overrides，不覆蓋原本的出處
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.modules.intake import roster
from app.modules.intake.rules import IMPACT_ORDER, Extraction, Finding, extract

SCHEMA_VERSION = "1.0"
RULE_VERSION = "rule-v1"

# 必填欄位與追問順序。安全疑慮最先問（docs/01 第 5.3 節：有安全疑慮可先顯示警示；
# 資料集 data_factory 的標準答案也是安全 → 設備 → 時間）
ASK_ORDER = ("safety_concern", "site_code", "asset_id", "symptom_summary", "observed_at", "impact_level")
QUESTIONS = {
    "safety_concern": "現場是否有煙霧、火花、焦味或其他安全疑慮？",
    "site_code": "請問是哪一個地點？（桃園一廠、桃園辦公室、台中倉庫）",
    "asset_id": "請問設備編號是什麼？若不知道，請描述設備位置。",
    "symptom_summary": "請描述一下設備發生什麼狀況？",
    "observed_at": "異常大約是從什麼時候開始的？",
    "impact_level": "目前影響有多大？例如：沒影響、少數人覺得不舒服、整層都受影響、影響生產。",
}
# 同一個欄位最多問兩次，還是問不到就不再問，交給人工（docs/01 第 3 節第 5 點的 NEEDS_INFORMATION）
MAX_ASKS = 2

# impact_level 的固定定義（docs/01 第 4.2 節：依固定定義選擇，不得自行增加類別）
IMPACT_DEFINITIONS = {
    "none": "設備異常，但目前沒有人或作業受影響",
    "low": "輕微不便：少數人覺得不舒服，或還能正常使用",
    "medium": "一個區域或樓層的人受影響，例如悶熱、沒辦法正常工作或開會",
    "high": "停線、停工、影響生產或出貨，或影響機房等關鍵設施",
    "unknown": "報修人明確表示不知道影響多大",
}

# 會互相矛盾的欄位（症狀累加、影響取最嚴重、安全取 true，不會矛盾）
CONFLICTING = ("site_code", "asset_id", "observed_at")
FIELD_NAMES = ("site_code", "asset_id", "asset_description", "symptom_summary", "observed_at",
               "observed_at_unknown", "impact_level", "safety_concern", "evidence_ids", "reporter_id")
MAX_SYMPTOM_CHARS = 300

IntakeStatus = Literal["collecting", "ready_to_submit", "needs_information", "submitted"]


@dataclass
class FieldState:
    value: Any = None
    confidence: float | None = None
    sources: list[dict[str, str]] = field(default_factory=list)


@dataclass
class IntakeDraft:
    """一個案件的報修草稿。"""
    reporter_id: str
    fields: dict[str, FieldState] = field(default_factory=lambda: {
        name: FieldState() for name in ("site_code", "asset_id", "asset_description", "symptom_summary",
                                         "observed_at", "impact_level", "safety_concern")})
    symptom_pieces: list[str] = field(default_factory=list)
    observed_at_precision: str | None = None
    impact_explicit: bool = False
    answered_unknown: set[str] = field(default_factory=set)
    conflicts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    manual_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    rejected_values: list[dict[str, str]] = field(default_factory=list)
    security_flags: list[dict[str, str]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    asked: str | None = None
    ask_counts: dict[str, int] = field(default_factory=dict)
    message_ids: list[str] = field(default_factory=list)
    submitted: bool = False

    # ------------------------------------------------------------------
    # 收訊息
    # ------------------------------------------------------------------

    def apply_message(self, message_id: str, text: str, sent_at: datetime) -> None:
        """收一則報修訊息。同一個 message_id 重送只算一次。"""
        if message_id in self.message_ids:
            return
        self.message_ids.append(message_id)
        ex = extract(text, sent_at, self.asked)

        for quote in ex.injections:
            self.security_flags.append({"message_id": message_id, "type": "prompt_injection_or_overreach",
                                        "quote": quote})
        for item in ex.rejected:
            self.rejected_values.append({**item, "message_id": message_id})

        for name in CONFLICTING:
            self._merge_fact(name, ex, message_id)
        self._merge_description(ex, message_id)
        self._merge_symptom(ex, message_id)
        self._merge_impact(ex, message_id)
        self._merge_safety(ex, message_id)
        for name in ("asset_id", "observed_at", "safety_concern"):
            if name in ex.uncertain:
                self.answered_unknown.add(name)
        self._ask_next()

    def _source(self, message_id: str, finding: Finding) -> dict[str, str]:
        return {"message_id": message_id, "quote": finding.quote}

    def _set(self, name: str, finding: Finding, message_id: str, keep_sources: bool = False) -> None:
        state = self.fields[name]
        sources = state.sources if keep_sources else []
        self.fields[name] = FieldState(finding.value, finding.confidence, [*sources, self._source(message_id, finding)])
        if name == "observed_at":
            self.observed_at_precision = finding.precision
            self.answered_unknown.discard("observed_at")

    def _merge_fact(self, name: str, ex: Extraction, message_id: str) -> None:
        found = ex.findings.get(name, [])
        if not found or name in self.manual_overrides:
            return
        distinct = {f.value: f for f in found}
        state = self.fields[name]
        answering = self.asked == name or name in ex.corrected

        if len(distinct) > 1:
            # 同一則訊息講了兩個值、沒說哪個才對：不選邊
            self._add_conflict(name, [(f, message_id) for f in distinct.values()])
            return
        finding = next(iter(distinct.values()))
        if name in self.conflicts:
            if answering:
                del self.conflicts[name]
                self._set(name, finding, message_id)
            else:
                self._add_conflict(name, [(finding, message_id)])
        elif state.value is None:
            self._set(name, finding, message_id)
        elif state.value == finding.value:
            state.sources.append(self._source(message_id, finding))
        elif name in ex.corrected:
            self._set(name, finding, message_id)
        else:
            previous = Finding(state.value, state.sources[0]["quote"], state.confidence or 0, 0)
            self._add_conflict(name, [(previous, state.sources[0]["message_id"]), (finding, message_id)])

    def _add_conflict(self, name: str, items: list[tuple[Finding, str]]) -> None:
        entries = self.conflicts.setdefault(name, [])
        for finding, message_id in items:
            if all(e["value"] != finding.value for e in entries):
                entries.append({"value": finding.value, "message_id": message_id, "quote": finding.quote})
        self.fields[name] = FieldState()

    def _merge_description(self, ex: Extraction, message_id: str) -> None:
        found = ex.findings.get("asset_description")
        if found and self.fields["asset_description"].value is None and "asset_description" not in self.manual_overrides:
            self._set("asset_description", found[0], message_id)

    def _merge_symptom(self, ex: Extraction, message_id: str) -> None:
        if "symptom_summary" in self.manual_overrides:
            return
        state = self.fields["symptom_summary"]
        for finding in ex.findings.get("symptom_summary", []):
            if finding.value in self.symptom_pieces:
                continue
            self.symptom_pieces.append(finding.value)
            state.sources.append(self._source(message_id, finding))
            state.confidence = min(state.confidence or 1.0, finding.confidence)
        if self.symptom_pieces:
            state.value = "，".join(self.symptom_pieces)[:MAX_SYMPTOM_CHARS]

    def _merge_impact(self, ex: Extraction, message_id: str) -> None:
        found = ex.findings.get("impact_level")
        if not found or "impact_level" in self.manual_overrides:
            return
        finding, current = found[0], self.fields["impact_level"].value
        explicit = not ex.impact_from_comfort
        if self.asked == "impact_level" or "impact_level" in ex.corrected or current in (None, "unknown"):
            take = True
        elif explicit and not self.impact_explicit:
            take = True   # 明確講的影響，蓋過從「很悶」推出來的
        elif explicit == self.impact_explicit and finding.value != "unknown":
            take = IMPACT_ORDER.index(finding.value) > IMPACT_ORDER.index(current)
        else:
            take = False
        if take:
            self._set("impact_level", finding, message_id)
            self.impact_explicit = explicit

    def _merge_safety(self, ex: Extraction, message_id: str) -> None:
        found = ex.findings.get("safety_concern")
        if not found or "safety_concern" in self.manual_overrides:
            return
        finding, current = found[0], self.fields["safety_concern"].value
        if finding.value is True and current is False:
            self.notices.append("安全疑慮前後說法不同，以「有疑慮」處理，請人工確認")
        if current is None or finding.value is True:
            self._set("safety_concern", finding, message_id, keep_sources=current == finding.value)
            self.answered_unknown.discard("safety_concern")
        elif current == finding.value:
            self.fields["safety_concern"].sources.append(self._source(message_id, finding))

    # ------------------------------------------------------------------
    # 人工修正
    # ------------------------------------------------------------------

    def apply_manual(self, changes: dict[str, Any], actor_id: str, role: str) -> None:
        """報修者或主管改欄位。值要先經過 validate_manual 檢查。"""
        for name, value in changes.items():
            previous = self.output_fields()[name]
            self.manual_overrides[name] = {"value": value, "previous_value": previous,
                                           "actor_id": actor_id, "role": role}
            self.conflicts.pop(name, None)
            if name == "observed_at_unknown":
                if value:
                    self.answered_unknown.add("observed_at")
                    self.fields["observed_at"] = FieldState()
                else:
                    self.answered_unknown.discard("observed_at")
                continue
            self.fields[name] = FieldState(value=value, confidence=None, sources=self.fields[name].sources)
            if name == "observed_at":
                self.observed_at_precision = "manual" if value else None
                self.answered_unknown.discard("observed_at")
        if self.asked in changes:
            self.asked = None
        self._ask_next(only_if_new=True)

    # ------------------------------------------------------------------
    # 狀態與輸出
    # ------------------------------------------------------------------

    def missing_fields(self) -> list[str]:
        """還沒確定的必要欄位（docs/01 第 4.3 節）。矛盾中的欄位列在 conflicts，不算在這裡。"""
        missing = []
        for name in ASK_ORDER:
            if name in self.conflicts or self.fields[name].value is not None:
                continue
            if name == "observed_at" and "observed_at" in self.answered_unknown:
                continue   # 已經明確標示時間未知
            if name == "asset_id" and "asset_id" in self.answered_unknown \
                    and self.fields["asset_description"].value:
                continue   # 不知道編號，但有描述可以給人工辨識
            missing.append(name)
        return sorted(missing)

    def _pending(self) -> str | None:
        """下一個要問的欄位：安全疑慮 → 矛盾 → 其他缺漏；問過兩次的跳過。"""
        missing = set(self.missing_fields())
        order = [name for name in ("safety_concern",) if name in missing]
        order += [name for name in ASK_ORDER if name in self.conflicts]
        order += [name for name in ASK_ORDER if name in missing and name != "safety_concern"]
        return next((name for name in order if self.ask_counts.get(name, 0) < MAX_ASKS), None)

    def _ask_next(self, only_if_new: bool = False) -> None:
        """
        決定下一題並記下問了幾次。收到訊息後再問同一題算第二次；
        人工修正後畫面上還是同一題，不算多問一次（only_if_new）。
        """
        pending = None if self.submitted else self._pending()
        if pending is not None and not (only_if_new and pending == self.asked):
            self.ask_counts[pending] = self.ask_counts.get(pending, 0) + 1
        self.asked = pending

    def next_question(self) -> str | None:
        if self.asked is None:
            return None
        if self.asked in self.conflicts:
            quotes = "」和「".join(e["quote"] for e in self.conflicts[self.asked])
            return f"您提到「{quotes}」，請問是哪一個？"
        question = QUESTIONS[self.asked]
        return f"不好意思，還需要確認：{question}" if self.ask_counts.get(self.asked, 0) > 1 else question

    def exhausted_fields(self) -> list[str]:
        """問過兩次還是沒有答案的欄位：交給人工，案件要轉「需要補充資料」。"""
        blocking = set(self.missing_fields()) | set(self.conflicts)
        return sorted(name for name in blocking if self.ask_counts.get(name, 0) >= MAX_ASKS)

    def submit_blockers(self) -> list[str]:
        """不能送出分析的原因（docs/01 第 4.3 節），空的才可以送。"""
        blockers = [f"缺少 {name}" for name in self.missing_fields()]
        blockers += [f"{name} 前後說法不一致" for name in sorted(self.conflicts)]
        fields = self.output_fields()
        if not roster.is_valid_site(fields["site_code"]) and fields["site_code"] is not None:
            blockers.append("site_code 不在名冊")
        if fields["asset_id"] is not None and not roster.is_valid_asset(fields["asset_id"], fields["site_code"]):
            blockers.append("asset_id 不在這個地點的名冊")
        if fields["asset_id"] is None and not fields["asset_description"]:
            blockers.append("asset_id 與 asset_description 至少要有一項")
        return blockers

    def status(self) -> IntakeStatus:
        if self.submitted:
            return "submitted"
        if not self.submit_blockers():
            return "ready_to_submit"
        if self.asked is None and self.exhausted_fields():
            return "needs_information"
        return "collecting"

    def output_fields(self) -> dict[str, Any]:
        """docs/01 第 4.2 節的欄位。"""
        values = {name: state.value for name, state in self.fields.items()}
        if values["asset_id"] is not None and "asset_description" not in self.manual_overrides:
            values["asset_description"] = None   # 有設備編號就不需要描述（docs/01 第 4.2 節）
        return {
            "site_code": values["site_code"],
            "asset_id": values["asset_id"],
            "asset_description": values["asset_description"],
            "symptom_summary": values["symptom_summary"],
            "observed_at": values["observed_at"],
            "observed_at_unknown": values["observed_at"] is None,
            "impact_level": values["impact_level"],
            "safety_concern": values["safety_concern"],
            "evidence_ids": [],
            "reporter_id": self.reporter_id,
        }

    def safety_alert(self) -> dict[str, str] | None:
        """安全疑慮為真或未知時的高可見警示（docs/01 第 10 節）。AI 不自動停機、不通知外部。"""
        value = self.output_fields()["safety_concern"]
        if value is True:
            return {"level": "danger",
                    "message": "報修內容提到安全疑慮。請依示範 SOP 立即聯絡主管並手動處置；系統不會自動停機或通知外部人員。"}
        if value is None:
            return {"level": "warning", "message": "還沒確認現場有沒有煙霧、火花、焦味等安全疑慮。"}
        return None

    def to_data(self, intake_id: str, case_code: str, case_state: str) -> dict[str, Any]:
        """回應 data 的內容，格式照 docs/01 第 5.3 節。"""
        fields = self.output_fields()
        shown = {name for name, value in fields.items()
                 if value is not None and name in self.fields and name not in self.manual_overrides}
        return {
            "intake_id": intake_id,
            "intake_status": self.status(),
            "case_code": case_code,
            "case_state": case_state,
            "schema_version": SCHEMA_VERSION,
            "fields": fields,
            "missing_fields": self.missing_fields(),
            "conflicts": [{"field": name, "values": values} for name, values in self.conflicts.items()],
            "next_question": self.next_question(),
            "next_question_field": self.asked,
            "field_confidence": {name: self.fields[name].confidence for name in sorted(shown)
                                 if self.fields[name].confidence is not None},
            "field_sources": {name: self.fields[name].sources for name in sorted(shown)},
            "manual_overrides": self.manual_overrides,
            "observed_at_precision": self.observed_at_precision if fields["observed_at"] else None,
            "safety_alert": self.safety_alert(),
            "rejected_values": self.rejected_values,
            "security_flags": self.security_flags,
            "exhausted_fields": self.exhausted_fields(),
            "submit_blockers": self.submit_blockers(),
            "notices": self.notices,
        }

    def confidence(self) -> float | None:
        """整份草稿的信心：各欄位信心的平均。規則版的信心是固定值，不是機率。"""
        values = [state.confidence for name, state in self.fields.items()
                  if state.confidence is not None and state.value is not None and name not in self.manual_overrides]
        return round(sum(values) / len(values), 2) if values else None

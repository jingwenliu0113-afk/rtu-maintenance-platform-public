"""
報修草稿：把多則訊息的抽取結果合成一份，決定缺什麼、矛盾什麼、下一個要問什麼（docs/01 第 3 節第 3 點）。

這裡全是純邏輯：不碰資料庫、不看時鐘（時間來自訊息的 sent_at），每一條規則都能單獨測。
輸出格式照 docs/01 第 4、5.3 節。

合併規則：
- 地點、設備、開始時間：同一欄位後來講了不一樣的值，又沒說「不對、應該是」→ 矛盾，兩個都記下來、不選邊；
  被問到這個矛盾時的回答，或明確的更正，才會解開
- 症狀：累加，每則訊息講到的現象都留著
- 影響程度：取講過最嚴重的；被問到時的回答直接採用；有明確安全疑慮就是 high（組長選型提示詞第 10 條）
- 安全疑慮：同一種危險前後說法不一（「沒有焦味」又「聞到焦味」），或說過「沒有安全疑慮」又講到危險
  → 矛盾，填 null、最先追問（組長選型提示詞第 7 條）；不同種危險（「沒有焦味」後來「冒煙了」）→ true
- 已經有設備描述就不追問設備編號（組長選型提示詞第 11 條：不為已滿足的替代欄位追問）
- 人工修正（PATCH）優先於規則版，另記在 manual_overrides，不覆蓋原本的出處

規則以 docs/01 為準；契約沒寫清楚的地方，照組長 M1 選型提示詞（evaluation/llm_bakeoff/prompts/m1.txt），
規則版和第 6 步的 AI 比較才是同一套標準。
"""

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.modules.intake.roster import SEED, Roster
from app.modules.intake.rules import GENERAL, IMPACT_ORDER, Extraction, Finding, extract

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
FIELD_LABELS = {
    "site_code": "地點", "asset_id": "設備編號", "asset_description": "設備描述", "symptom_summary": "症狀",
    "observed_at": "開始時間", "impact_level": "影響程度", "safety_concern": "安全疑慮",
}
# 同一個欄位最多問兩次，還是問不到就不再問，交給人工（docs/01 第 3 節第 5 點的 NEEDS_INFORMATION）
MAX_ASKS = 2

# impact_level 的固定定義（docs/01 第 4.2 節：依固定定義選擇，不得自行增加類別）。
# medium、high、unknown 跟組長的 M1 選型提示詞第 10 條一致；none、low 提示詞沒有寫，由 M1 補上
IMPACT_DEFINITIONS = {
    "none": "設備異常，但目前沒有人或作業受影響",
    "low": "少數人覺得不舒服，或還能正常使用",
    "medium": "多人或多個區域明顯不舒服，但工作還能進行",
    "high": "整層停止使用、重大營運中斷（停線、停工、影響生產或出貨），或有明確的安全風險",
    "unknown": "沒有資訊，或報修人明確表示不知道影響多大",
}
SAFETY_IMPACT_CONFIDENCE = 0.6

# 照「後來的值不一樣就矛盾」合併的欄位（症狀累加、影響取最嚴重、安全疑慮另外依危險種類判斷）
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
    """一個案件的報修草稿。reporter_id 來自登入身分；從 LINE 開始、還沒綁定報修者時是 None。"""
    reporter_id: str | None
    fields: dict[str, FieldState] = field(default_factory=lambda: {
        name: FieldState() for name in ("site_code", "asset_id", "asset_description", "symptom_summary",
                                         "observed_at", "impact_level", "safety_concern")})
    symptom_pieces: list[str] = field(default_factory=list)
    observed_at_precision: str | None = None
    impact_explicit: bool = False
    # 安全疑慮目前的值是根據哪幾種危險（rules.HAZARDS 的種類，或 general）
    safety_categories: set[str] = field(default_factory=set)
    # 因為有安全疑慮才變成 high 之前的影響程度；安全疑慮不再是 true 時還原
    impact_before_safety: FieldState | None = None
    answered_unknown: set[str] = field(default_factory=set)
    conflicts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    manual_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    rejected_values: list[dict[str, str]] = field(default_factory=list)
    security_flags: list[dict[str, str]] = field(default_factory=list)
    # 抽不出任何必要欄位的訊息（契約第 10 節）：哪一則、為什麼，留著可以追蹤
    extraction_failures: list[dict[str, str]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    asked: str | None = None
    ask_counts: dict[str, int] = field(default_factory=dict)
    message_ids: list[str] = field(default_factory=list)
    # 對話紀錄：報修人每一句、系統接著問了什麼（內部報修頁顯示用；LINE 不會收到這些）
    transcript: list[dict[str, Any]] = field(default_factory=list)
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
        self._impact_from_safety()
        for name in ("asset_id", "observed_at", "safety_concern"):
            if name in ex.uncertain:
                self.answered_unknown.add(name)
        if not self._has_any_field():
            # 規則版抽不出任何必要欄位（例如整段只有情緒）：不補值，記下原因，頁面改用固定必填表單（契約第 10 節）
            self.extraction_failures.append({"message_id": message_id, "type": "extraction_failure",
                                             "reason": "no_required_field", "quote": text})
        self._ask_next()
        self.transcript.append({"message_id": message_id, "text": text, "sent_at": sent_at.isoformat(),
                                "question": self.next_question(), "question_field": self.asked})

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
        elif name == "observed_at" and self.observed_at_precision == "approx" and finding.precision != "approx":
            # 先說「剛剛」，後來講「九點的時候」：是講得更準，不是矛盾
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
        name = "safety_concern"
        distinct = {f.value: f for f in found}
        if len(distinct) > 1:
            # 同一則訊息裡同一種危險有說有、有說沒有：不選邊
            self._add_conflict(name, [(f, message_id) for f in distinct.values()])
            self.safety_categories = set()
            return
        finding = next(iter(distinct.values()))
        categories = ex.safety_categories[finding.value] or {GENERAL}
        current = self.fields[name].value
        answering = self.asked == name or name in ex.corrected
        if name in self.conflicts:
            if answering:
                del self.conflicts[name]
                self._set(name, finding, message_id)
                self.safety_categories = set(categories)
            else:
                self._add_conflict(name, [(finding, message_id)])
            return
        if current is None:
            self._set(name, finding, message_id)
            self.safety_categories = set(categories)
            self.answered_unknown.discard(name)
            return
        if current == finding.value:
            self.fields[name].sources.append(self._source(message_id, finding))
            self.safety_categories |= categories
            return
        # 前後說法不一樣：同一種危險、或「沒有安全疑慮」跟任何危險，才算矛盾
        if finding.value is True:
            contradicted = bool(categories & self.safety_categories) or GENERAL in self.safety_categories
        else:
            contradicted = bool(categories & self.safety_categories) or GENERAL in categories
        if answering or (finding.value is True and not contradicted):
            if not answering:
                self.notices.append("前面說沒有某種危險，後來又提到另一種危險跡象：以「有安全疑慮」處理，請人工確認")
            self._set(name, finding, message_id)
            self.safety_categories = set(categories)
        elif contradicted:
            state = self.fields[name]
            previous = Finding(current, state.sources[0]["quote"], state.confidence or 0, 0)
            self._add_conflict(name, [(previous, state.sources[0]["message_id"]), (finding, message_id)])
            self.safety_categories = set()
        # 其他情況（已經有冒煙，後來說「沒有焦味」）：有疑慮就是有疑慮，不改

    def _impact_from_safety(self) -> None:
        """有明確安全疑慮 → 影響程度 high（組長選型提示詞第 10 條）。安全疑慮不再是 true，就還原。"""
        if "impact_level" in self.manual_overrides:
            return
        safety = self.fields["safety_concern"]
        impact = self.fields["impact_level"]
        if safety.value is True and impact.value != "high":
            self.impact_before_safety = impact
            quote = {"message_id": safety.sources[0]["message_id"], "quote": safety.sources[0]["quote"]}
            self.fields["impact_level"] = FieldState("high", SAFETY_IMPACT_CONFIDENCE, [quote])
        elif safety.value is not True and self.impact_before_safety is not None:
            self.fields["impact_level"] = self.impact_before_safety
            self.impact_before_safety = None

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
        if "safety_concern" in changes:
            self.safety_categories = {GENERAL}
        if "impact_level" in changes:
            self.impact_before_safety = None
        self._impact_from_safety()
        if self.asked in changes:
            self.asked = None
        self._ask_next(only_if_new=True)

    # ------------------------------------------------------------------
    # 狀態與輸出
    # ------------------------------------------------------------------

    def _has_any_field(self) -> bool:
        return bool(self.conflicts) or any(state.value is not None for state in self.fields.values())

    def needs_manual_form(self) -> bool:
        """抽不出任何必要欄位、到現在也還是什麼都沒有：直接給報修者固定必填表單逐欄填（契約第 10 節）。"""
        return bool(self.extraction_failures) and not self._has_any_field()

    def missing_fields(self) -> list[str]:
        """
        還沒確定、會擋住送出分析的必要欄位（docs/01 第 4.3 節）。前後矛盾的欄位值是 null，也算在這裡
        （另外列在 conflicts）。可以替代的不算：有設備描述就不缺設備編號；明確說不知道時間就不缺時間。
        """
        missing = []
        for name in ASK_ORDER:
            if self.fields[name].value is not None:
                continue
            if name == "observed_at" and "observed_at" in self.answered_unknown and name not in self.conflicts:
                continue   # 已經明確標示時間未知
            if name == "asset_id" and self.fields["asset_description"].value and name not in self.conflicts:
                continue   # 有描述可以給人工辨識（組長選型提示詞第 11 條）
            missing.append(name)
        return sorted(missing)

    def _pending(self) -> str | None:
        """下一個要問的欄位：安全疑慮（缺或矛盾）→ 其他矛盾 → 其他缺漏；問過兩次的跳過。"""
        missing = set(self.missing_fields())
        order = [name for name in ("safety_concern",) if name in missing]
        order += [name for name in ASK_ORDER if name in self.conflicts and name != "safety_concern"]
        order += [name for name in ASK_ORDER if name in missing and name not in self.conflicts]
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
            if self.asked == "safety_concern":
                return f"您提到「{quotes}」，要再確認一下：{QUESTIONS['safety_concern']}"
            return f"您提到「{quotes}」，請問是哪一個？"
        question = QUESTIONS[self.asked]
        return f"不好意思，還需要確認：{question}" if self.ask_counts.get(self.asked, 0) > 1 else question

    def exhausted_fields(self) -> list[str]:
        """問過兩次還是沒有答案的欄位：交給人工，案件要轉「需要補充資料」。"""
        return sorted(name for name in self.missing_fields() if self.ask_counts.get(name, 0) >= MAX_ASKS)

    def submit_blockers(self, roster: Roster = SEED) -> list[str]:
        """不能送出分析的原因（docs/01 第 4.3 節），空的才可以送。正式送出時傳入讀自資料庫的名冊。"""
        missing = set(self.missing_fields())
        fields = self.output_fields()
        blockers = []
        for name in ASK_ORDER:   # 照追問的順序列，畫面上比較好讀
            if name in self.conflicts:
                blockers.append(f"{FIELD_LABELS[name]}前後說法不一致")
            elif name in missing:
                hint = "（不知道編號的話，填設備描述）" if name == "asset_id" else ""
                blockers.append(f"還缺{FIELD_LABELS[name]}{hint}")
        if not roster.is_valid_site(fields["site_code"]) and fields["site_code"] is not None:
            blockers.append("地點不在名冊")
        if fields["asset_id"] is not None and not roster.is_valid_asset(fields["asset_id"], fields["site_code"]):
            blockers.append("設備編號不在這個地點的名冊")
        if fields["asset_id"] is None and not fields["asset_description"] and "asset_id" not in missing:
            blockers.append("設備編號和設備描述至少要有一項")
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

    def reopen(self) -> None:
        """退回補資料（NEEDS_INFORMATION → INTAKE_DRAFT）：可以再改、再送出一次。"""
        self.submitted = False

    # 這兩個是集合：JSON 沒有集合，存成排序過的清單，讀回來再轉回集合（沒有型別註記，不是 dataclass 欄位）
    _SET_FIELDS = ("safety_categories", "answered_unknown")

    def to_json(self) -> dict[str, Any]:
        """整份草稿轉成可以存進資料庫 JSONB 的樣子（第 8 步：intake_drafts.draft）；from_json 讀回來會一模一樣。"""
        data = asdict(self)
        for name in self._SET_FIELDS:
            data[name] = sorted(data[name])
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "IntakeDraft":
        data = dict(data)
        data["fields"] = {name: FieldState(**state) for name, state in data["fields"].items()}
        if data.get("impact_before_safety") is not None:
            data["impact_before_safety"] = FieldState(**data["impact_before_safety"])
        for name in cls._SET_FIELDS:
            data[name] = set(data[name])
        return cls(**data)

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
            "extraction_failures": self.extraction_failures,
            "exhausted_fields": self.exhausted_fields(),
            "submit_blockers": self.submit_blockers(),
            "notices": self.notices,
            "transcript": self.transcript,
        }

    def confidence(self) -> float | None:
        """整份草稿的信心：各欄位信心的平均。規則版的信心是固定值，不是機率。"""
        values = [state.confidence for name, state in self.fields.items()
                  if state.confidence is not None and state.value is not None and name not in self.manual_overrides]
        return round(sum(values) / len(values), 2) if values else None

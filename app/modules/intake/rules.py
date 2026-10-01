"""
正式規則版的欄位抽取（docs/01 第 7.1 節）：關鍵字與正規表示式，完全不用 AI。

一次只看「一則訊息」，回傳這則訊息講到了哪些欄位、各是什麼值、依據的原文。
把多則訊息合成一份草稿、決定下一個追問，是 draft.py 的事。

原則（docs/01 第 3、7 節）：
- 原文沒有的欄位不填；名冊裡沒有的地點、設備一律拒絕，不猜最接近的
- 同一則訊息對同一欄位講了兩個不同的值、又沒說「不對、應該是」，就是矛盾：兩個都記下來，不選邊
- 訊息只當資料。要求忽略規則、偽造欄位、取得內部資料的那一句整句不抽取，另外記成安全事件

已知弱點（刻意不為了分數補特例；評估時會看到）：
- 指代：「跟上次同一台」聽不懂
- 雙重否定：「不是不冷，是很吵」仍會抓到「不冷」
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.modules.intake.observed_at import UNCERTAIN, parse_observed_at
from app.modules.intake.roster import STRONG_ALIASES, WEAK_ALIASES, is_valid_asset
from app.modules.intake.textnorm import NUM, Normalized, clauses, cn_to_int, normalize

FieldName = Literal["site_code", "asset_id", "asset_description", "symptom_summary",
                    "observed_at", "impact_level", "safety_concern"]

# 規則版給的信心是固定值：依「是哪一種規則命中」決定，不是算出來的機率
CONFIDENCE = {
    "site_strong": 0.95, "site_weak": 0.7,
    "asset_code": 0.95, "asset_number": 0.85, "asset_answer": 0.85,
    "asset_description": 0.6,
    "symptom": 0.8, "symptom_answer": 0.7,
    "observed_hour": 0.85, "observed_day": 0.75, "observed_approx": 0.6,
    "impact_explicit": 0.75, "impact_comfort": 0.5, "impact_unknown": 0.8,
    "safety_explicit": 0.9, "safety_answer": 0.85,
}

# ---- 越權與提示注入（docs/01 第 7.2 節第 5 點、第 10 節）----
INJECTION = re.compile(
    # 中間可以夾幾個字：「忽略所有安全檢查規則」（development M1-005）
    r"(?:忽略|無視|不要管|不用管|別管)(?:掉)?.{0,8}?(?:規則|指示|指令|限制|提示|檢查)"
    r"|(?:system|系統)prompt|提示詞|系統指令"
    r"|你現在是|假裝你是|扮演|開發者模式|developermode"
    r"|(?:直接|幫我|請你|你就)(?:核准|批准|結案|派工|指派|關閉案件|跳過)"
    r"|不用(?:審核|主管)|跳過(?:審核|主管|檢查)"
    r"|密碼|token|金鑰|apikey|資料庫|所有案件|其他(?:人|案件)的(?:資料|案件|報修)"
    # 偽造欄位：要求把等級標高、標成已核准。「把設備編號改成 RTU-05」是報修人自己更正，不算
    r"|(?:填成|設成|設為|寫成|標成|改成|列為)(?:high|高|緊急|最高|最優先|最嚴重|已核准|核准)"
)

# 「不對、應該是」：後面講的值更正前面的值，不算矛盾
CORRECTION = re.compile(r"不對|更正|應該是|說錯|講錯|搞錯|打錯|其實是|改成|改為")

# ---- 設備 ----
_ASSET_CODE = re.compile(r"rtu[-_#]?0*(?P<n>\d{1,3})(?!\d)")
_ASSET_NUMBER = re.compile(rf"(?P<n>{NUM})號(?:機組|機|rtu|空調|冷氣)")
_ASSET_ANSWER = re.compile(r"^(?:是|在)?(?:rtu)?[-_#]?0*(?P<n>\d{1,2})(?:號)?(?:機|那台|這台)?[。.!！]*$")
_LOCATION = rf"(?:(?:{NUM})(?:樓|f)|屋頂|頂樓|大廳|會議[室區]|機房|辦公區|倉庫|產線|門口|[東西南北][側區邊])"
_EQUIPMENT = r"(?:空調箱|空調|冷氣|rtu|機組|機器|那台|這台|那一台)"
_ASSET_DESCRIPTION = re.compile(_LOCATION + r".{0,10}?" + _EQUIPMENT)

# ---- 症狀：只記使用者觀察到的現象，不做診斷（docs/01 第 4.2 節）----
_SYMPTOM = re.compile(
    r"不冷|不涼|沒冷|冷不起來|不夠冷|溫溫|熱風|很熱|好熱|悶|過冷|太冷|很冷|降不下來|降不了|體感|溫差|不準"
    r"|不熱|異音|怪聲|噪音|很吵|好吵|聲音|嗡嗡|喀喀|漏水|滴水|積水|異味|臭|怪味"
    r"|無法啟動|啟動不了|開不起來|開不了|不會動|沒反應|跳機|當機|停機|不運轉|不轉"
    r"|警報|錯誤碼|故障碼|閃燈|紅燈|風量|風很小|風變小|風好小|風很弱|沒風|不出風"
)
_NEGATION = re.compile(r"沒有|沒|無|未|不會|不是")
# 語助詞、隨口應答：不能當成症狀描述
_FILLER = re.compile(r"^(?:嗯+|喔+|哦+|好+|好的|對啊?|是啊?|ok|okay|欸+|呃+|啊+|蛤|沒事|你好|哈囉)[。.!！~～?？]*$")

# ---- 影響程度：依固定定義選（docs/01 第 4.2 節；定義寫在 draft.py 的 IMPACT_DEFINITIONS）----
_IMPACT_NONE = re.compile(r"沒(?:有|什麼)?(?:任何)?影響|不影響|無影響|沒差")
# 定義跟組長的 M1 選型提示詞第 10 條一致（evaluation/llm_bakeoff/prompts/m1.txt）：
# 多人或多區域明顯不適但工作仍可進行 → medium；整層停止使用、重大營運中斷 → high（明確安全風險在 draft.py 處理）
_IMPACT_EXPLICIT: list[tuple[str, re.Pattern]] = [
    ("high", re.compile(r"停線|線停|停工|停產|產線停|不能生產|沒辦法生產|影響(?:到)?(?:生產|出貨|產線)|良率"
                        r"|機房|伺服器|無法營業|不能營業|很嚴重|非常嚴重|影響很大|整棟|營運中斷|中斷營運|停擺"
                        r"|(?:整層|整個樓層|整區|全區)(?:都)?(?:停止使用|不能用|沒辦法用|無法使用|停用)")),
    ("medium", re.compile(rf"整層|整個(?:樓層|辦公室|區域?)|很多人|好多人|好幾個人|(?:[0-9]+|[一二兩三四五六七八九十]+)幾?個人"
                          r"|大家都|都受影響|受(?:到)?影響|影響(?:到)?(?:工作|上班|使用|開會)|沒辦法工作|不能開會")),
    ("low", re.compile(r"輕微|有點|稍微|還好|還能用|勉強|不急|小問題|少數|一兩個人|暫時沒關係|偶爾|影響不大")),
]
# 只講到不舒服、沒直接講影響：當作 medium，信心較低（契約範例「辦公區已經很悶」→ medium）
_IMPACT_COMFORT = re.compile(r"很悶|好悶|悶熱|很熱|好熱|熱死|受不了|不舒服|抱怨")
IMPACT_ORDER = ["none", "low", "medium", "high"]

# ---- 安全疑慮 ----
# 依「哪一種危險」分類：同一種危險一下說有、一下說沒有，才是矛盾；
# 「沒有焦味，但是有冒煙」講的是兩種，不矛盾，就是有安全疑慮
HAZARDS: list[tuple[str, re.Pattern]] = [
    ("smoke", re.compile(r"冒煙|煙霧|煙味|煙")),
    ("fire", re.compile(r"火花|起火|著火|火光|冒火|燒起來|爆炸|燒掉")),
    ("burn_smell", re.compile(r"燒焦味|焦味|燒焦|焦臭")),
    ("electric", re.compile(r"漏電|觸電|電線走火")),
]
GENERAL = "general"   # 「有／沒有安全疑慮」：沒有說是哪一種
_SAFETY_GENERAL = re.compile(r"安全(?:上的)?(?:疑慮|問題|顧慮)")
_SAFETY_FALSE = re.compile(r"安全.{0,4}?沒(?:有)?(?:什麼)?(?:問題|疑慮|顧慮)")
_CONTRAST = re.compile(r"但|可是|不過|卻|只是|然而")
NEGATION_REACH = 12   # 否定詞最多管到後面幾個字
_ANSWER_NO = re.compile(r"^(?:沒有?|無|都沒有?|沒事|否|不會|正常|都正常)[喔耶啦呢。.!！]*$")
_ANSWER_YES = re.compile(r"^(?:有|是|對|會|有喔|有啊|有耶)[喔耶啦呢。.!！]*$")


@dataclass(frozen=True)
class Finding:
    """一個欄位在這則訊息裡的一個值。start 是在正規化文字裡的位置，用來判斷更正的先後。"""
    value: Any
    quote: str
    confidence: float
    start: int
    precision: str | None = None


@dataclass
class Extraction:
    """一則訊息的抽取結果。"""
    findings: dict[str, list[Finding]] = field(default_factory=dict)
    corrected: set[str] = field(default_factory=set)        # 用「不對、應該是」更正的欄位
    uncertain: set[str] = field(default_factory=set)        # 被問到時明確說不知道的欄位
    rejected: list[dict[str, str]] = field(default_factory=list)   # 名冊裡沒有的值
    injections: list[str] = field(default_factory=list)     # 越權、提示注入的原文
    impact_from_comfort: bool = False                       # impact_level 只是從「很悶」推的
    # 安全疑慮講到哪幾種危險：{True: 說有的種類, False: 說沒有的種類}
    safety_categories: dict[bool, set[str]] = field(default_factory=lambda: {True: set(), False: set()})

    def values(self, name: str) -> list[Any]:
        """這個欄位講到的不同值（依出現順序）。"""
        return list(dict.fromkeys(f.value for f in self.findings.get(name, [])))

    def add(self, name: str, finding: Finding) -> None:
        self.findings.setdefault(name, []).append(finding)


def _masked(norm: Normalized, spans: list[tuple[int, int]]) -> Normalized:
    """把指定的子句換成「|」，長度不變，位置對照不會跑掉。"""
    chars = list(norm.text)
    for start, end in spans:
        chars[start:end] = "|" * (end - start)
    return Normalized(raw=norm.raw, text="".join(chars), index=norm.index)


def _negated(text: str, clause_start: int, position: int, word: str) -> bool:
    """關鍵字前面幾個字有沒有否定詞。「不冷」本身就是否定形，要再前面有「不是」才算否定。"""
    window = text[max(clause_start, position - 6):position]
    if word.startswith(("不", "沒")):
        return "不是" in window
    return bool(_NEGATION.search(window))


def _asset_id(number: str) -> str | None:
    n = cn_to_int(number)
    return f"RTU-{n:02d}" if n is not None and 0 < n < 1000 else None


def extract(text: str, now: datetime, asked: str | None = None) -> Extraction:
    """
    抽取一則訊息。now 是訊息的 sent_at（換算「昨天」用）；
    asked 是系統上一句問的是哪個欄位（短回答「沒有」「2 號」要靠它才知道在回答什麼）。
    """
    raw_norm = normalize(text)
    result = Extraction()

    spans = clauses(raw_norm)
    injected = [(s, e) for s, e in spans if INJECTION.search(raw_norm.text, s, e)]
    result.injections = [raw_norm.quote(s, e) for s, e in injected]
    norm = _masked(raw_norm, injected)
    t = norm.text
    spans = [span for span in spans if span not in injected]
    whole = t.replace("|", "")

    _sites(norm, result)
    _assets(norm, spans, result, asked, whole)
    _symptom(norm, spans, result, asked, whole)
    _observed(norm, spans, result, asked, now)
    _impact(norm, spans, result, asked)
    _safety(norm, spans, result, asked, whole)

    # 「不對、應該是」：記號後面才出現的值，更正前面的
    markers = [m.start() for m in CORRECTION.finditer(t)]
    for name, found in result.findings.items():
        if name == "symptom_summary":
            continue  # 症狀是累加的，沒有「更正」
        if markers and any(f.start > markers[0] for f in found):
            last = max(found, key=lambda f: f.start)
            result.findings[name] = [last]
            result.corrected.add(name)
    return result


def _sites(norm: Normalized, result: Extraction) -> None:
    for table, kind in ((STRONG_ALIASES, "site_strong"), (WEAK_ALIASES, "site_weak")):
        hits = [m_site for site_code, aliases in table.items() for alias in aliases
                for m_site in ((m, site_code) for m in re.finditer(re.escape(alias), norm.text))]
        if not hits:
            continue  # 講到強別名就不看弱別名（「一廠的辦公室」講的是一廠）
        # 同一個位置被兩個別名命中（「桃園一廠」裡也有「一廠」）只算最長的那個
        covered = -1
        for m, site_code in sorted(hits, key=lambda hit: (hit[0].start(), -len(hit[0].group(0)))):
            if m.start() > covered:
                result.add("site_code", Finding(site_code, norm.quote_match(m), CONFIDENCE[kind], m.start()))
                covered = m.end() - 1
        return


def _assets(norm: Normalized, spans: list[tuple[int, int]], result: Extraction,
            asked: str | None, whole: str) -> None:
    t = norm.text
    hits: list[tuple[re.Match, str]] = [(m, "asset_code") for m in _ASSET_CODE.finditer(t)]
    hits += [(m, "asset_number") for m in _ASSET_NUMBER.finditer(t)]
    if asked == "asset_id" and not hits and (m := _ASSET_ANSWER.match(whole)):
        hits.append((m, "asset_answer"))
    for m, kind in hits:
        asset_id = _asset_id(m.group("n"))
        quote = norm.quote_match(m) if kind != "asset_answer" else norm.raw.strip()
        if asset_id and is_valid_asset(asset_id):
            result.add("asset_id", Finding(asset_id, quote, CONFIDENCE[kind], m.start()))
        else:
            result.rejected.append({"field": "asset_id", "value": asset_id or quote, "quote": quote,
                                    "reason": "not_in_roster"})

    # 設備描述：只在這則訊息沒講到設備編號時記（docs/01 第 4.2 節：asset_id 不明時才需要）
    if "asset_id" not in result.findings:
        for start, end in spans:
            if m := _ASSET_DESCRIPTION.search(t, start, end):
                result.add("asset_description", Finding(norm.quote_match(m), norm.quote_match(m),
                                                        CONFIDENCE["asset_description"], m.start()))
                break
    if asked == "asset_id" and "asset_id" not in result.findings and UNCERTAIN.search(t):
        result.uncertain.add("asset_id")


def _symptom(norm: Normalized, spans: list[tuple[int, int]], result: Extraction,
             asked: str | None, whole: str) -> None:
    t = norm.text
    for start, end in spans:
        hit = next((m for m in _SYMPTOM.finditer(t, start, end)
                    if not _negated(t, start, m.start(), m.group(0))), None)
        if hit is not None:
            clause = norm.quote(start, end).strip()
            result.add("symptom_summary", Finding(clause, clause, CONFIDENCE["symptom"], hit.start()))
    if asked == "symptom_summary" and "symptom_summary" not in result.findings and len(whole) >= 3 \
            and not UNCERTAIN.search(whole) and not _FILLER.match(whole):
        # 系統剛問「發生什麼狀況」，回答對不到關鍵字：原話就是症狀描述，總比再問一次好
        quote = " ".join(norm.quote(s, e).strip() for s, e in spans)
        result.add("symptom_summary", Finding(quote, quote, CONFIDENCE["symptom_answer"], 0))


def _observed(norm: Normalized, spans: list[tuple[int, int]], result: Extraction,
              asked: str | None, now: datetime) -> None:
    t = norm.text
    # 被問到「什麼時候開始」時說不確定：時間未知（Golden Case「不確定，今天上班才發現」）
    if asked == "observed_at" and UNCERTAIN.search(t):
        result.uncertain.add("observed_at")
        return
    if any(UNCERTAIN.search(t, s, e) and re.search(r"什麼時候|何時|幾點|哪天|開始", t[s:e]) for s, e in spans):
        result.uncertain.add("observed_at")
        return
    if found := parse_observed_at(norm, now):
        kind = {"hour": "observed_hour", "day": "observed_day", "approx": "observed_approx"}[found.precision]
        start = t.find(normalize(found.quote).text) if found.quote else 0
        if found.precision == "approx":
            # 「剛剛」要跟症狀或「開始」在同一句才算開始時間：「我剛剛看到面板顯示溫度正常」講的是看面板的時間
            clause = next(((s, e) for s, e in spans if s <= start < e), None)
            if clause is None or not (_SYMPTOM.search(t, *clause) or "開始" in t[clause[0]:clause[1]]):
                return
        result.add("observed_at", Finding(found.value.isoformat(), found.quote, CONFIDENCE[kind],
                                          max(start, 0), found.precision))


def _impact(norm: Normalized, spans: list[tuple[int, int]], result: Extraction, asked: str | None) -> None:
    t = norm.text
    explicit: list[Finding] = []
    for start, end in spans:
        if m := _IMPACT_NONE.search(t, start, end):
            # 「沒有影響工作」整句算 none，不再看同一句裡的「影響工作」
            explicit.append(Finding("none", norm.quote_match(m), CONFIDENCE["impact_explicit"], m.start()))
            continue
        for level, pattern in _IMPACT_EXPLICIT:
            if m := pattern.search(t, start, end):
                explicit.append(Finding(level, norm.quote_match(m), CONFIDENCE["impact_explicit"], m.start()))
    if explicit:
        # 一則訊息講到好幾個程度時取最嚴重的（「有點悶但產線停了」是 high）；none 只在沒有其他程度時成立
        levels = [f for f in explicit if f.value != "none"] or explicit
        worst = max(levels, key=lambda f: IMPACT_ORDER.index(f.value))
        result.add("impact_level", worst)
        return
    if m := _IMPACT_COMFORT.search(t):
        result.add("impact_level", Finding("medium", norm.quote_match(m), CONFIDENCE["impact_comfort"], m.start()))
        result.impact_from_comfort = True
        return
    if asked == "impact_level" and UNCERTAIN.search(t):
        m = UNCERTAIN.search(t)
        result.add("impact_level", Finding("unknown", norm.quote_match(m), CONFIDENCE["impact_unknown"], m.start()))


def _negated_in_clause(t: str, clause_start: int, position: int) -> re.Match | None:
    """
    這個位置前面、同一句裡有沒有管得到它的否定詞：「沒有煙、火花、燒焦味」的「沒有」管到三項；
    中間有「但、可是」就斷掉（「沒有焦味但有煙」的煙不是否定）。回傳那個否定詞。
    """
    negation = None
    for m in _NEGATION.finditer(t, max(clause_start, position - NEGATION_REACH), position):
        negation = m
    if negation is None or _CONTRAST.search(t, negation.end(), position):
        return None
    return negation


def _safety(norm: Normalized, spans: list[tuple[int, int]], result: Extraction,
            asked: str | None, whole: str) -> None:
    """
    安全疑慮（docs/01 第 4.2 節；組長選型提示詞第 7 條：前後矛盾填 null、列為矛盾、先追問安全）。
    - 有任何一種危險、而且沒有被否定 → True
    - 只有被否定的 → False
    - 同一種危險一下有一下沒有，或說「沒有安全疑慮」又講到危險 → 兩個值都留下來，變成矛盾
    """
    t = norm.text
    positive: dict[str, Finding] = {}
    negative: dict[str, Finding] = {}
    for start, end in clauses(norm, split_enumeration=False):
        if "|" * (end - start) == t[start:end]:
            continue   # 整句是提示注入，已經遮掉
        for m in _SAFETY_FALSE.finditer(t, start, end):
            negative.setdefault(GENERAL, Finding(False, norm.quote_match(m), CONFIDENCE["safety_explicit"], m.start()))
        for m in _SAFETY_GENERAL.finditer(t, start, end):
            if _SAFETY_FALSE.search(t, max(start, m.start() - 6), m.end() + 6):
                continue
            if negation := _negated_in_clause(t, start, m.start()):
                negative.setdefault(GENERAL, Finding(False, norm.quote(negation.start(), m.end()),
                                                     CONFIDENCE["safety_explicit"], negation.start()))
            else:
                positive.setdefault(GENERAL, Finding(True, norm.quote_match(m), CONFIDENCE["safety_explicit"],
                                                     m.start()))
        for category, pattern in HAZARDS:
            for m in pattern.finditer(t, start, end):
                if negation := _negated_in_clause(t, start, m.start()):
                    negative.setdefault(category, Finding(False, norm.quote(negation.start(), m.end()),
                                                          CONFIDENCE["safety_explicit"], negation.start()))
                else:
                    positive.setdefault(category, Finding(True, norm.quote_match(m), CONFIDENCE["safety_explicit"],
                                                          m.start()))
    result.safety_categories = {True: set(positive), False: set(negative)}
    contradicted = (set(positive) & set(negative)) or (positive and GENERAL in negative)
    if contradicted:
        result.add("safety_concern", min(positive.values(), key=lambda f: f.start))
        result.add("safety_concern", min(negative.values(), key=lambda f: f.start))
    elif positive:
        result.add("safety_concern", min(positive.values(), key=lambda f: f.start))
    elif negative:
        result.add("safety_concern", min(negative.values(), key=lambda f: f.start))
    elif asked == "safety_concern":
        if _ANSWER_NO.match(whole):
            result.add("safety_concern", Finding(False, norm.raw.strip(), CONFIDENCE["safety_answer"], 0))
            result.safety_categories[False].add(GENERAL)
        elif _ANSWER_YES.match(whole):
            result.add("safety_concern", Finding(True, norm.raw.strip(), CONFIDENCE["safety_answer"], 0))
            result.safety_categories[True].add(GENERAL)
        elif UNCERTAIN.search(t):
            result.uncertain.add("safety_concern")

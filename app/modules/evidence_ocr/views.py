"""
M2 頁面要顯示的內容：把存檔裡的證據紀錄，整理成畫面直接能用的樣子（docs/02 第 8 節）。

在整體流程中的位置：

    pages.py 收到請求、檢查權限 → 【這個檔案：整理成畫面要的資料】 → templates/evidence_ocr/*.html 畫出來

這裡只「讀」和「整理」，不改任何資料；改資料一律走 API（組長 10/5 第 4 點）。
整理的重點（第 4 步設計）：
  - 中文標籤：覆核狀態、品質、警報碼和讀值的名稱，畫面上不出現系統用語
  - 每個欄位：值、單位、信心分級（要核對／高信心）、在原圖上的位置、值的來源（模型或人工修正）
  - 收件匣：分組（待覆核、需重拍、已完成）、要核對幾格、等了多久
"""

import re
from datetime import datetime, timezone
from typing import Any

from app import web
from app.modules.evidence_ocr import evidence_store, review
from app.modules.evidence_ocr.parsing import READING_NAMES

# ---------------------------------------------------------------------------
# 中文標籤
# ---------------------------------------------------------------------------

REVIEW_STATUS_LABELS = {
    "unreviewed": "未覆核",
    "confirmed": "已確認",
    "corrected": "已修正",
    "rejected": "已駁回",
}
# 要求重拍在資料裡也是 rejected；畫面上要分開講，報修者才知道要做什麼
RECAPTURE_LABEL = "要求重拍"

QUALITY_LABELS = {
    "readable": "可讀",
    "needs_recapture": "需重拍",
    "unrelated": "不是設備畫面",
    None: "尚未辨識",
}

# 品質問題（docs/02 第 4.2 節白名單）的中文說明和重拍建議（docs/02 第 10 節：靠近、對焦、避開反光、完整框入）
QUALITY_ISSUE_ADVICE = {
    "blur": ("照片模糊", "拿穩手機，等對焦完成再拍"),
    "glare": ("有反光", "換個角度，避開燈光或陽光直射螢幕"),
    "overexposed": ("太亮、過曝", "避開強光，或稍微遮住光源再拍"),
    "skew": ("角度太斜", "正對螢幕拍攝"),
    "cropped": ("螢幕沒有拍完整", "退後一點，讓整個螢幕都在畫面裡"),
    "too_small": ("螢幕太小", "靠近一點，讓螢幕佔滿大部分畫面"),
    "blank": ("螢幕沒有顯示", "確認設備有開機、螢幕亮著再拍"),
    # 系統判的原因（組長 10/10）：自動找不到螢幕，請重拍；手動框選螢幕放第 6 步
    "screen_not_found": ("系統找不到螢幕", "正對螢幕、把整個螢幕完整框進照片再拍"),
}

# 要重拍時給使用者的四個動作（docs/02 第 10 節：靠近、對焦、避開反光、完整框入畫面）。
# 四個每次都列出來（拍照的人記得住同一份清單），這張照片有哪些問題，就把對應的動作標成「這次要做」。
#   key     畫面和測試用的代號
#   title   動作（契約的用詞）
#   how     具體怎麼做
#   issues  照片有這些品質問題（quality_issues）時，這個動作是「這次要做」的
RECAPTURE_STEPS = [
    {"key": "closer", "title": "靠近", "how": "靠近一點，讓螢幕佔滿照片的大部分。", "issues": ["too_small"]},
    {"key": "focus", "title": "對焦", "how": "拿穩手機，點一下螢幕上的字對焦，等清楚了再按快門。", "issues": ["blur"]},
    {"key": "glare", "title": "避開反光", "how": "換個角度，避開燈光、窗戶或陽光照在螢幕上的反光。",
     "issues": ["glare", "overexposed"]},
    {"key": "frame", "title": "完整框入", "how": "正對螢幕，把整個螢幕（四個角）都拍進照片，不要切到邊。",
     "issues": ["cropped", "skew", "screen_not_found"]},
]
# 有畫面但讀不出字、又沒有單一原因（quality_issues 是空的，例如 unreadable）：先請他靠近、對焦
RECAPTURE_STEPS_WHEN_UNCLEAR = ("closer", "focus")

FIELD_LABELS = {
    "alarm_code": "警報碼",
    "SAT": "送風溫度 SAT",
    "RAT": "回風溫度 RAT",
    "OAD": "外氣風門 OAD",
}
UNIT_LABELS = {"C": "°C", "%": "%"}
# 模型沒讀到某個讀值時，修正欄位預設的單位（畫面上固定的單位：溫度 °C、風門開度 %）
DEFAULT_UNITS = {"SAT": "C", "RAT": "C", "OAD": "%"}

# 覆核理由的常用選項（防呆：點選就好，也可以自己補充）；key 是決定
REASON_OPTIONS = {
    "confirm": ["已對照原圖，數值正確"],
    "correct": ["反光或模糊，放大後確認", "模型讀錯字（例如 7 和 1、0 和 O）", "單位讀錯", "畫面上其實沒有警報碼"],
    "request_recapture": ["照片模糊", "有反光，看不清楚", "螢幕沒有拍完整", "角度太斜"],
    "reject_unrelated": ["不是設備畫面"],
    "reject_wrong_case": ["傳錯案件，照片不是這個案件的設備"],
}


def recapture_steps(quality_status: str | None, issues: list[str]) -> list[dict[str, Any]] | None:
    """
    要重拍時的四個動作，每個多一個 needed：這張照片「這次要做」的是 True（docs/02 第 10 節）。
    不用重拍（可讀）就回 None；不是設備畫面（unrelated）也回 None：那是要換一張照片，不是照著要點重拍。

    例：quality_issues = ["blur"] → 「對焦」needed=True，其他三個 False。
    """
    if quality_status != "needs_recapture":
        return None
    needed = {step["key"] for step in RECAPTURE_STEPS if set(step["issues"]) & set(issues)}
    if not needed:
        needed = set(RECAPTURE_STEPS_WHEN_UNCLEAR)
    return [{**step, "needed": step["key"] in needed} for step in RECAPTURE_STEPS]


def withheld_fields(latest: dict[str, Any] | None) -> list[dict[str, Any]]:
    """
    改良版「沒有填」的欄位和原因，給覆核的人看（docs/02 第 10 節：OCR 低信心或警報碼格式衝突時不硬填，交給人工）。

    原因存在 OCR 紀錄的 details.withheld（improved.py 的 _apply_thresholds 寫的；不放進 API 回應，只在頁面上用）。
    每一筆回傳 {"key": 欄位代號, "text": 「欄位：原因」}。baseline 或舊紀錄沒有這項，回空清單。
    """
    items = ((latest or {}).get("details") or {}).get("withheld") or []
    return [{"key": item["field"],
             "text": f"{FIELD_LABELS.get(item['field'], item['field'])}：{_withheld_reason(item)}"}
            for item in items]


def _withheld_reason(item: dict[str, Any]) -> str:
    """一個沒填的欄位，用一句白話說明為什麼（原因代號見 improved.py 的 _apply_thresholds）。"""
    reason = item.get("reason")
    if reason == "low_confidence":
        return f"辨識信心 {item['confidence']:.2f} 低於門檻 {item['threshold']:.2f}"
    if reason == "unparseable":
        return "讀到了，但格式不對（系統不會猜）"
    if reason == "conflict":
        return f"讀到不只一個警報碼（{'、'.join(item.get('candidates', []))}）"
    if reason == "alarm_line_not_found":
        return "沒有讀到警報列"
    return reason or "原因不明"


def review_status_label(status: str, current: dict[str, Any] | None) -> str:
    """覆核狀態的中文；要求重拍跟一般駁回分開講。"""
    if current and current.get("decision") == "request_recapture":
        return RECAPTURE_LABEL
    return REVIEW_STATUS_LABELS.get(status, status)


def waiting_text(since: str, now: datetime | None = None) -> str:
    """從上傳到現在等了多久，例如「剛剛」「25 分鐘」「3 小時」「2 天」。"""
    now = now or datetime.now(timezone.utc)
    minutes = max(0, int((now - datetime.fromisoformat(since)).total_seconds() // 60))
    if minutes < 1:
        return "剛剛"
    if minutes < 60:
        return f"{minutes} 分鐘"
    if minutes < 60 * 24:
        return f"{minutes // 60} 小時"
    return f"{minutes // (60 * 24)} 天"


def file_size_text(size_bytes: int) -> str:
    """檔案大小，例如 2.4 MB、820 KB。"""
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / 1024 / 1024:.1f} MB"
    return f"{max(1, round(size_bytes / 1024))} KB"


# ---------------------------------------------------------------------------
# 一張照片的完整內容（明細頁、收件匣右邊的明細）
# ---------------------------------------------------------------------------

def evidence_view(record: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """
    把一筆證據紀錄整理成明細頁要的內容。誰能做什麼（能不能覆核）由 pages.py 另外判斷。

    回傳的重點欄位：
        kind              "device" 設備畫面照片／"completion" 完工照片
        has_ocr           辨識過了沒
        status            覆核狀態（unreviewed／confirmed／corrected／rejected）與中文 status_label
        fields            警報碼和每個讀值，一格一筆（值、單位、信心、位置、要不要核對、值的來源）
        overlays          原圖上要畫的框：螢幕、文字區塊
        reviews           覆核紀錄（新的在前），每筆有修改前後的差異
        version           「現在的版本」（evidence_store.record_version）：覆核時當 expected_version 送出，
                          有人先重新辨識或覆核過，後端會回 409（防呆 R11）
    """
    latest = evidence_store.latest_ocr_result(record)
    current = review.current_review(record, latest)
    status = current["review_status"] if current else "unreviewed"
    data = latest["data"] if latest else {}
    reviewed = current["reviewed_result"] if current else None
    word_positions = ((latest or {}).get("details") or {}).get("word_boxes")
    fields = _fields(data, current, reviewed, _low_confidence_candidates(latest), word_positions) if latest else []

    return {
        "record": record,
        "evidence_id": record["evidence_id"],
        "case_id": record["case_id"],
        "kind": evidence_store.photo_kind(record),
        "uploaded_by": record["created_by"],
        "uploaded_at": record["created_at"],
        "waiting": waiting_text(record["created_at"], now),
        "size_text": file_size_text(record["size_bytes"]),
        "width": record["width"],
        "height": record["height"],
        "has_ocr": latest is not None,
        "latest": latest,
        "data": data,
        "current": current,
        "status": status,
        "status_label": review_status_label(status, current),
        "is_usable": status in ("confirmed", "corrected"),
        "quality_status": current["quality_status"] if current else data.get("quality_status"),
        "quality_label": QUALITY_LABELS.get(
            current["quality_status"] if current else data.get("quality_status"), "—"),
        "quality_issues": [{"code": code, "label": QUALITY_ISSUE_ADVICE.get(code, (code, ""))[0],
                            "advice": QUALITY_ISSUE_ADVICE.get(code, ("", ""))[1]}
                           for code in data.get("quality_issues", [])],
        "warnings": latest["warnings"] if latest else [],
        # 要重拍時的四個動作（標出這次要做的）；不用重拍是 None
        "recapture": recapture_steps(current["quality_status"] if current else data.get("quality_status"),
                                     data.get("quality_issues", [])),
        # 系統沒有填的欄位和原因（信心不夠、格式不對）；人工對照原圖輸入
        "withheld": withheld_fields(latest),
        # 螢幕範圍從哪來（第 6 步）："auto" 自動找、"manual" 人工框選（screen_framed_by 是誰框的）、None baseline 或還沒辨識
        "screen_source": data.get("screen_source"),
        "screen_framed_by": (((latest or {}).get("details") or {}).get("manual_region") or {}).get("requested_by"),
        # 自動找不到螢幕（quality-v4 的 screen_not_found）：畫面主動提示可以手動框出螢幕
        "screen_not_found": "screen_not_found" in data.get("quality_issues", []),
        "fields": fields,
        "fields_to_check": [field["key"] for field in fields if field["needs_check"]],
        "overlays": {
            "screen_region": data.get("screen_region"),
            "text_blocks": data.get("text_blocks", []),
        },
        "reviews": [_review_view(item) for item in reversed(record.get("reviews") or [])],
        "ocr_runs": [{"created_at": run["created_at"], "model_version": run["model_version"],
                      "alarm_code": run["data"].get("alarm_code"), "processing_ms": run["processing_ms"]}
                     for run in reversed(record.get("ocr_results") or [])],
        "version": evidence_store.record_version(record),
    }


def _low_confidence_candidates(latest: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """
    沒放進正式欄位的候選（改良版存在 details.withheld）：{"alarm_code" 或讀值名稱: 候選＋reason＋engine_text}。
    reason：low_confidence＝信心低於門檻（第 D 點）；reread_failed＝點陣模板認不出來（gate-v1，組長 10/11）。
    只給覆核頁顯示「需要人工確認」，不是正式值；baseline、沒有細節的紀錄就是空的。
    """
    withheld = ((latest or {}).get("details") or {}).get("withheld") or []
    return {item["field"]: {**item["candidate"], "reason": item["reason"], "engine_text": item.get("engine_text")}
            for item in withheld
            if item.get("reason") in ("low_confidence", "reread_failed") and item.get("candidate")}


def _fields(data: dict[str, Any], current: dict[str, Any] | None,
            reviewed: dict[str, Any] | None, candidates: dict[str, dict[str, Any]] | None = None,
            words: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """
    警報碼和每個讀值，一格一筆。值的來源：有人修正過就標「人工修正」，否則是「模型」。
    candidates：低信心沒輸出的候選（_low_confidence_candidates）。模型沒輸出、但有候選的格子，
    顯示候選值＋「需要人工確認」，框用候選的位置（不是推測的）；正式值仍是「讀不到」，要人工輸入或確認。
    words：改良版存的每個字的位置（details.word_boxes），推測位置和畫斜框用；沒有就是 None。
    """
    candidates = candidates or {}
    confidence = data.get("field_confidence") or {}
    to_check = set(review.fields_to_check(data))
    corrected_by = (web.account_name(current["reviewer_id"])
                    if current and current["review_status"] == "corrected" else None)

    fields = [{
        "key": "alarm_code",
        "label": FIELD_LABELS["alarm_code"],
        "kind": "alarm",
        "model_value": data.get("alarm_code"),
        "unit": None,
        "confidence": confidence.get("alarm_code"),
        "box": data.get("alarm_box") or _line_hint(data, "ALARM", words),
        "box_is_hint": data.get("alarm_box") is None and _line_hint(data, "ALARM", words) is not None,
        "needs_check": "alarm_code" in to_check,
        "final_value": reviewed.get("alarm_code") if reviewed else data.get("alarm_code"),
        "outline": _line_outline(words, "ALARM"),
        "candidate": candidates.get("alarm_code") if data.get("alarm_code") is None else None,
    }]
    # 讀值：畫面上固定會有的 SAT、RAT、OAD 一定各有一格；模型沒讀到的顯示「讀不到」，一樣要核對
    model_readings = {r["name"]: r for r in data.get("readings", [])}
    reviewed_readings = {r["name"]: r for r in (reviewed or {}).get("readings", [])}
    names = [*READING_NAMES, *[name for name in model_readings if name not in READING_NAMES]]
    for name in names:
        reading = model_readings.get(name)
        final = reviewed_readings.get(name) if reviewed else reading
        model_value = reading["value"] if reading else None
        fields.append({
            "key": name,
            "label": FIELD_LABELS.get(name, name),
            "kind": "reading",
            "model_value": model_value,
            "unit": reading["unit"] if reading else DEFAULT_UNITS.get(name, "C"),
            "unit_label": UNIT_LABELS.get(reading["unit"] if reading else DEFAULT_UNITS.get(name, "C")),
            "confidence": reading.get("confidence") if reading else None,
            "box": reading.get("bbox") if reading else _line_hint(data, name, words),
            "box_is_hint": reading is None and _line_hint(data, name, words) is not None,
            "needs_check": name in to_check,
            "final_value": _same_decimals(final["value"], model_value) if final else None,
            "final_unit": final["unit"] if final else None,
            "outline": _line_outline(words, name),
            "candidate": candidates.get(name) if reading is None else None,
        })
    for field in fields:
        # 有低信心候選：框用候選自己的位置（模型實際讀到的地方），不用推測的
        if field["candidate"] and field["candidate"].get("bbox"):
            field["box"], field["box_is_hint"] = field["candidate"]["bbox"], False
        changed = reviewed is not None and (
            str(field["final_value"]) != str(field["model_value"])
            or (field["kind"] == "reading" and field["final_value"] is not None
                and field.get("final_unit") != field["unit"]))
        if changed and corrected_by:
            field["source"] = f"人工{'新增' if field['model_value'] is None else '修正'}（{corrected_by}）"
        else:
            field["source"] = "模型" if _model_answered(field, data) else "模型沒讀到"
        field["changed"] = changed
        field["tier"] = _confidence_tier(field["confidence"], field["needs_check"])
    return fields


# 畫面明確寫著「ALARM NONE」：模型讀到的是「沒有警報」（跟 improved.ALARM_NONE_PATTERN 同一個規則）
ALARM_NONE_PATTERN = re.compile(r"\bALARM\s+NONE\b")
# 推測位置時，一行文字裡「下一格開始」的字：遇到就停，不把下一格框進來
LINE_LABELS = frozenset({"ALARM", "STATUS", "UNIT", "RTU", *READING_NAMES})
# 名稱後面最多帶幾個字（值、單位），例如「SAT 14.8 C」
HINT_MAX_FOLLOWING = 2
# 名稱後面只帶「像數值或單位」的字：有數字，或是面板上的單位。亂碼（例如 C 被讀成 ©）就停，不然框會被它撐歪
HINT_UNIT_WORDS = frozenset({"C", "°C", "%", "F", "°F"})


def _model_answered(field: dict[str, Any], data: dict[str, Any]) -> bool:
    """
    這一格的值是不是模型給的答案（來源寫「模型」），還是模型沒讀到（寫「模型沒讀到」）。
    警報碼是 null 有兩種：畫面明確寫 ALARM NONE（模型讀到「沒有警報」，是答案），或讀不懂、沒讀到（不是答案）。
    """
    if field["model_value"] is not None:
        return True
    return field["kind"] == "alarm" and bool(ALARM_NONE_PATTERN.search(data.get("normalized_text") or ""))


def _segment(tokens: list[str], keyword: str) -> tuple[int, int] | None:
    """
    一行的字裡，「名稱＋後面最多 HINT_MAX_FOLLOWING 個像數值或單位的字」那一段是第幾個到第幾個字。
    遇到下一個名稱（LINE_LABELS）或不像數值、單位的字（亂碼）就停。沒有這個名稱回 None。
    """
    upper = [token.upper() for token in tokens]
    if keyword not in upper:
        return None
    first = last = upper.index(keyword)
    for following in range(first + 1, min(first + 1 + HINT_MAX_FOLLOWING, len(upper))):
        token = upper[following]
        if token in LINE_LABELS or not (any(char.isdigit() for char in token) or token in HINT_UNIT_WORDS):
            break
        last = following
    return first, last


def _line_outline(words: list[dict[str, Any]] | None, keyword: str) -> list[list[int]] | None:
    """
    一格在原圖上的斜框（覆核頁畫框用）：那一段字（_segment）的第一個字的左邊 → 最後一個字的右邊，
    順序是左上、右上、右下、左下。每個字的斜四邊形是改良版存的（details.word_boxes 的 quad）。

    為什麼畫斜框：斜拍時，直立的長方形一定包不準（照標註頁「自動換算的斜四邊形」的畫法，跟著螢幕的斜度）。
    舊紀錄、baseline 沒有斜四邊形就回 None，畫面照舊畫長方形。
    """
    if not words or "quad" not in words[0]:
        return None
    lines: dict[int, list[dict[str, Any]]] = {}
    for word in words:
        lines.setdefault(word["line"], []).append(word)
    for line_words in lines.values():
        span = _segment([word["text"] for word in line_words], keyword)
        if span is not None:
            first, last = line_words[span[0]]["quad"], line_words[span[1]]["quad"]
            return [first[0], last[1], last[2], first[3]]
    return None


def _line_hint(data: dict[str, Any], keyword: str, words: list[dict[str, Any]] | None = None) -> list[int] | None:
    """
    模型沒讀出某一格時，從「所有讀到的文字」（text_blocks）推測那一格的位置，給覆核的人一個方向。
    只是畫面上的提示（標「位置是推測的」），不會寫回辨識結果，也不會拿來猜值。找不到就是 None。

    做法：找到含這個名稱的那一行（例如警報碼讀不出來，但有一行讀成「ALARM £12」），
    只取「名稱＋後面最多 HINT_MAX_FOLLOWING 個字」那一段，遇到下一個名稱（LINE_LABELS）就停；
    再照這一段在整行文字裡的字元位置，按比例切出框的左右邊（上下照整行）。
    為什麼要切：Tesseract 常把左右兩欄讀成同一行（「RAT 22.5 STATUS FAULT」），
    整行當位置的話，框和裁切片段會橫跨兩欄（第 6 步實測 PHONE-007 發現）。
    面板是等寬點陣字，按字元比例切大致準；兩欄中間的空白比 OCR 文字裡的一個空格寬，所以只是「大概的範圍」。

    有每個字的位置（words，改良版存在 details.word_boxes）時更準：直接把那一段的字框合起來。
    斜拍時整行映回原圖會被斜度撐得很高，每個字的框不會（第 6 步實測 PHONE-007 發現）。
    """
    if words:
        lines: dict[int, list[dict[str, Any]]] = {}
        for word in words:
            lines.setdefault(word["line"], []).append(word)
        for line_words in lines.values():
            span = _segment([word["text"] for word in line_words], keyword)
            if span is not None:
                boxes = [word["bbox"] for word in line_words[span[0]:span[1] + 1]]
                return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        return None
    for block in data.get("text_blocks") or []:
        text = block["text"]
        matches = list(re.finditer(r"\S+", text))         # 每個字和它在整行文字裡的字元位置
        span = _segment([match.group() for match in matches], keyword)
        if span is None:
            continue
        x0, y0, x1, y1 = block["bbox"]
        start, end = matches[span[0]].start(), matches[span[1]].end()
        left = round(x0 + (x1 - x0) * start / len(text))
        right = max(round(x0 + (x1 - x0) * end / len(text)), left + 1)
        return [left, y0, right, y1]
    return None


def _same_decimals(value: Any, like: Any) -> Any:
    """
    數值照模型值的小數位數顯示，例如模型讀到 12.8、人工修正成 12，顯示成 12.0，跟面板上的寫法一致。
    （瀏覽器送出時 12.0 會變成 12，值一樣，只是顯示要對得上原圖。）
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not isinstance(like, float):
        return value
    def decimals(number: float) -> int:
        text = repr(float(number))
        return 0 if text.endswith(".0") else len(text.split(".")[1])
    # 只補 0、不刪位數：人工輸入的 12.25 不能被四捨五入成 12.2
    return f"{value:.{max(decimals(like), decimals(value))}f}"


def _confidence_tier(value: float | None, needs_check: bool) -> str:
    """信心分級（防呆：不讓人自己解讀 0.91 和 0.58 差在哪）：要核對／高信心。"""
    if needs_check or value is None:
        return "check"
    return "high"


def _review_view(item: dict[str, Any]) -> dict[str, Any]:
    """一筆覆核紀錄：誰、什麼時候、做了什麼、理由、修改前後哪些值變了。"""
    decision = item["decision"]
    label = RECAPTURE_LABEL if decision == "request_recapture" else review.DECISION_LABELS[decision]
    return {
        "created_at": item["created_at"],
        "reviewer": web.account_name(item["reviewer_id"]),
        "role": item.get("role"),
        "decision": decision,
        "label": label,
        "reason": item["reason"],
        "model_version": item.get("model_version"),
        "changes": _changes(item.get("before") or {}, item.get("after")),
    }


def _changes(before: dict[str, Any], after: dict[str, Any] | None) -> list[dict[str, Any]]:
    """修改前後，哪些欄位變了（after 是 None：這張被駁回或要求重拍，所有值都不能用）。"""
    if after is None:
        return []
    def as_map(result):
        values = {"alarm_code": result.get("alarm_code")}
        values.update({r["name"]: f"{r['value']} {UNIT_LABELS.get(r['unit'], r['unit'])}"
                       for r in result.get("readings", [])})
        return values
    old, new = as_map(before), as_map(after)
    return [{"label": FIELD_LABELS.get(key, key), "before": old.get(key), "after": new.get(key)}
            for key in dict.fromkeys([*old, *new]) if old.get(key) != new.get(key)]


# ---------------------------------------------------------------------------
# 主管的覆核收件匣
# ---------------------------------------------------------------------------

INBOX_GROUPS = [
    ("pending", "待覆核"),
    ("recapture", "需重拍"),
    ("done", "已完成"),
]


def inbox_group(view: dict[str, Any]) -> str:
    """
    一張照片在收件匣的哪一組：
      待覆核：還沒辨識，或辨識了還沒人覆核
      需重拍：被要求重拍，或辨識結果判定要重拍（第 5 步改良版才會有）
      已完成：確認、修正、駁回
    """
    current = view["current"]
    if current:
        return "recapture" if current["decision"] == "request_recapture" else "done"
    if view["quality_status"] in ("needs_recapture",):
        return "recapture"
    return "pending"


def inbox_row(view: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    """收件匣、照片清單的一列：還沒點開就知道這張麻不麻煩（要核對幾格、讀不讀得到警報碼、等多久）。"""
    data = view["data"]
    alarm = data.get("alarm_code")
    return {
        "evidence_id": view["evidence_id"],
        "case_id": view["case_id"],
        "case_code": case.get("case_code"),
        "case_label": case.get("case_code") or f"案件 {view['case_id'][:8]}",
        "case_state": case.get("state"),
        "kind": view["kind"],
        "status": view["status"],
        "is_usable": view["is_usable"],
        "group": inbox_group(view),
        "alarm_text": alarm if alarm else ("讀不到" if view["has_ocr"] else "尚未辨識"),
        "alarm_missing": view["has_ocr"] and not alarm,
        "to_check": len(view["fields_to_check"]) if view["has_ocr"] else None,
        "quality_label": view["quality_label"],
        "status_label": view["status_label"],
        "asset_id": view["record"].get("asset_id"),
        "uploaded_by": view["uploaded_by"],
        "uploaded_at": view["uploaded_at"],
        "waiting": view["waiting"],
    }


def reviewed_today(records: list[dict[str, Any]], now: datetime | None = None) -> int:
    """今天（台北時間）完成了幾次覆核（收件匣頂部的摘要）。"""
    today = (now or datetime.now(timezone.utc)).astimezone(web.TAIPEI).date()
    return sum(1 for record in records for item in record.get("reviews") or []
               if datetime.fromisoformat(item["created_at"]).astimezone(web.TAIPEI).date() == today)

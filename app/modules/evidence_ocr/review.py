"""
M2 人工覆核的規則：檢查修正值、組出覆核紀錄、算出現在的覆核狀態（docs/02 第 3 節第 6 點、第 5.5 節）。

在整體流程中的位置：

    PATCH /evidence/{id}/review（router.py） → access.check_review 檢查權限
        → 【這個檔案：檢查請求內容、組出覆核紀錄】 → evidence_store.add_review 存下來

原則：
  - 模型的結果（ocr_results）永遠不改；人工的判斷另外存成一筆覆核紀錄（docs/02 第 5.5 節）。
  - 覆核是針對「某一次辨識結果」：之後重新辨識，新的結果要重新覆核。
  - 每次覆核都以「目前的有效值」為基底（有人確認或修正過就是那個值，沒有就是模型的值）：
    第二次只改 SAT，第一次改好的警報碼不會被還原成模型讀的。
  - 確認、修正後的狀態看「有效值跟模型的值一不一樣」：一樣是 confirmed，不一樣是 corrected
    （例如別人改成 E01 之後再按確認，確認的是 E01，狀態仍是 corrected）。
  - 重送不重複記錄（docs/02 第 5.5 節冪等）：有帶 Idempotency-Key 的，同一個人、同一個 key 只記一筆；
    沒帶的，跟最新一筆一模一樣才算重送。

修正值（corrections）的格式（不改 API，只是把這個欄位的內容定下來）：

    {"alarm_code": "E07" 或 null（畫面上沒有警報碼）,
     "readings": [{"name": "SAT", "value": 18.4, "unit": "C"}, ...]}

    兩個都可以只給一個，沒給的沿用目前的有效值；給了 readings 就是「修正後完整的讀值清單」。
    名稱、單位只能用 parsing.py 認得的（SAT／RAT／OAD、C／%），警報碼要是 E 加兩位數字。
"""

import math
from typing import Any

from app.common.errors import ApiError
from app.modules.evidence_ocr.parsing import ALARM_CODE_FORMAT, READING_NAMES, READING_UNITS

MODULE = "evidence_ocr"

# 信心低於這個值的欄位，覆核時要逐格核對。
# 門檻要用驗證集決定（docs/02 第 7.2 節第 4 點，第 5 步）；還沒決定前是 None：所有欄位都要核對。
REVIEW_CONFIDENCE_THRESHOLD: float | None = None

DECISION_TO_STATUS = {
    "confirm": "confirmed",
    "correct": "corrected",
    "reject": "rejected",
    "request_recapture": "rejected",
}

# 畫面上的說法（防呆：駁回和重拍用情境說法，不用系統用語）
DECISION_LABELS = {
    "confirm": "確認",
    "correct": "修正",
    "reject": "駁回",
    "request_recapture": "要求重拍",
}


def model_result(ocr_data: dict[str, Any]) -> dict[str, Any]:
    """模型讀到的、要給人覆核的值：警報碼和讀值（不含信心和位置）。"""
    return {
        "alarm_code": ocr_data.get("alarm_code"),
        "readings": [{"name": r["name"], "value": r["value"], "unit": r["unit"]}
                     for r in ocr_data.get("readings", [])],
    }


def validate_corrections(corrections: dict[str, Any]) -> dict[str, Any]:
    """
    檢查修正值的格式，回傳整理好的修正值。格式不對回 400 INVALID_CORRECTIONS，訊息寫出是哪一格。
    """
    unknown = set(corrections) - {"alarm_code", "readings"}
    if unknown:
        raise _invalid(f"只能修正警報碼（alarm_code）和讀值（readings），不認得：{'、'.join(sorted(unknown))}")

    cleaned: dict[str, Any] = {}
    if "alarm_code" in corrections:
        code = corrections["alarm_code"]
        if code is not None:
            if not isinstance(code, str):
                raise _invalid("警報碼要是文字，例如 E07")
            code = code.strip().upper()
            if not ALARM_CODE_FORMAT.fullmatch(code):
                raise _invalid(f"警報碼「{code}」格式不對：要是 E 加兩位數字，例如 E07；畫面上沒有警報碼請選「沒有警報碼」")
        cleaned["alarm_code"] = code

    if "readings" in corrections:
        readings = corrections["readings"]
        if not isinstance(readings, list):
            raise _invalid("讀值（readings）要是清單")
        cleaned_readings, seen = [], set()
        for reading in readings:
            if not isinstance(reading, dict):
                raise _invalid("每一筆讀值要有 name、value、unit")
            name, value, unit = reading.get("name"), reading.get("value"), reading.get("unit")
            if name not in READING_NAMES:
                raise _invalid(f"讀值名稱「{name}」不認得，只能是 {'、'.join(READING_NAMES)}")
            if name in seen:
                raise _invalid(f"讀值 {name} 出現兩次")
            seen.add(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise _invalid(f"{name} 的數值要是數字")
            if unit not in READING_UNITS:
                raise _invalid(f"{name} 的單位只能是 {'、'.join(READING_UNITS)}")
            cleaned_readings.append({"name": name, "value": value, "unit": unit})
        cleaned["readings"] = cleaned_readings
    return cleaned


def effective_result(ocr_data: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    """
    目前的有效值：最後一次覆核確認或修正後的值；沒覆核過、或最後一次是駁回／要求重拍，就是模型的值。
    下一次覆核以這個為基底（只改 SAT 時，警報碼沿用這裡的值）。
    能不能拿來用，要另外看覆核狀態（confirmed、corrected 才能用）。
    """
    if current and current.get("reviewed_result") is not None:
        return current["reviewed_result"]
    return model_result(ocr_data)


def build_review(*, ocr_result: dict[str, Any], decision: str, corrections: dict[str, Any], reason: str,
                 reviewer_id: str, role: str, request_id: str, previous: dict[str, Any] | None,
                 idempotency_key: str | None = None, fingerprint: str | None = None) -> dict[str, Any]:
    """
    檢查覆核請求的內容，組出要存下來的覆核紀錄（還沒存）。

    before／after 是稽核紀錄要的「修改前、修改後」：before 是覆核前大家看到的值
    （上一次覆核後的值；沒覆核過就是模型的值），after 是這次覆核後的值（駁回、要求重拍是 None：這張不能用）。
    idempotency_key、fingerprint 一起存下來，重送時用 find_by_idempotency_key 找回這一筆。
    """
    reason = reason.strip()
    if not reason:
        raise ApiError(400, "REASON_REQUIRED", "請寫覆核理由", module=MODULE)

    model = model_result(ocr_result["data"])
    base = effective_result(ocr_result["data"], previous)
    cleaned = validate_corrections(corrections)
    if decision == "correct":
        if not cleaned:
            raise ApiError(400, "CORRECTIONS_REQUIRED", "選擇修正時，要填修正後的值", module=MODULE)
        reviewed = {**base, **cleaned}
        if _same_values(reviewed, base):
            raise ApiError(400, "CORRECTIONS_UNCHANGED", "修正後的值跟目前的值一樣；如果沒有要改，請選「確認」",
                           module=MODULE)
    elif decision == "confirm":
        reviewed = base
    else:
        reviewed = None

    if reviewed is None:
        status = DECISION_TO_STATUS[decision]
    else:
        status = "confirmed" if _same_values(reviewed, model) else "corrected"

    before = previous["after"] if previous else model
    return {
        "ocr_result_id": ocr_result["ocr_result_id"],
        "model_version": ocr_result["model_version"],
        "decision": decision,
        "review_status": status,
        "quality_status": "needs_recapture" if decision == "request_recapture" else ocr_result["data"].get(
            "quality_status"),
        "corrections": cleaned,
        "model_result": model,
        "reviewed_result": reviewed,
        "reason": reason,
        # ---- 稽核紀錄要的欄位（docs/06 第 3 節）----
        "action": f"evidence_review_{decision}",
        "reviewer_id": reviewer_id,
        "role": role,
        "before": before,
        "after": reviewed,
        "request_id": request_id,
        "idempotency_key": idempotency_key,
        "request_fingerprint": fingerprint,
    }


def find_by_idempotency_key(record: dict[str, Any], reviewer_id: str, idempotency_key: str,
                            fingerprint: str) -> dict[str, Any] | None:
    """
    同一個人用同一個 Idempotency-Key 送過的那一筆覆核；沒有就回 None。
    不管中間有沒有別人覆核過，都回傳原本那一筆，不會再新增、也不會蓋掉別人後來的判斷（docs/06 第 5.1 節）。
    同一個 key 換了內容回 409 IDEMPOTENCY_KEY_REUSED。
    """
    for saved in record.get("reviews") or []:
        if saved.get("reviewer_id") == reviewer_id and saved.get("idempotency_key") == idempotency_key:
            if saved.get("request_fingerprint") != fingerprint:
                raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的覆核內容上",
                               module=MODULE)
            return saved
    return None


def find_repeat(record: dict[str, Any], *, ocr_result_id: str, decision: str, corrections: dict[str, Any],
                reason: str, reviewer_id: str) -> dict[str, Any] | None:
    """
    沒帶 Idempotency-Key 時：這次的請求，是不是剛剛那一筆的重送（同一個人、同一次辨識、同樣的決定、修正值和理由）？
    是的話回傳上一筆，不再新增（docs/02 第 5.5 節：同一請求重送須具冪等性）。
    只比對「最新的一筆」：如果中間有別人改過，就不算重送。

    要在檢查內容（build_review）之前呼叫：同一個「修正」第二次送來時，目前的值已經是第一次修正後的值，
    內容檢查會以為「修正後跟目前一樣」而回 400 CORRECTIONS_UNCHANGED；先認出是重送，才能回原本的成功結果。
    corrections 要先用 validate_corrections 整理過（跟存下來的格式一樣才比得起來）。
    """
    reviews = record.get("reviews") or []
    if not reviews:
        return None
    last = reviews[-1]
    request = {"ocr_result_id": ocr_result_id, "decision": decision, "corrections": corrections,
               "reason": reason.strip(), "reviewer_id": reviewer_id}
    return last if all(last.get(key) == value for key, value in request.items()) else None


def current_review(record: dict[str, Any], ocr_result: dict[str, Any] | None) -> dict[str, Any] | None:
    """針對最新一次辨識結果的最後一次覆核；還沒覆核（或重新辨識過）就是 None。"""
    if ocr_result is None:
        return None
    matching = [r for r in record.get("reviews") or [] if r.get("ocr_result_id") == ocr_result["ocr_result_id"]]
    return matching[-1] if matching else None


def fields_to_check(ocr_data: dict[str, Any]) -> list[str]:
    """
    覆核時要逐格核對的欄位（防呆 R1、R2）：信心低於門檻的；門檻還沒決定就是全部。
    「全部」是警報碼加上畫面上固定會有的讀值（SAT、RAT、OAD），**模型沒讀到的也算**：
    沒讀到不代表畫面上沒有，要人確認「真的沒有」或補上去，不能因為模型漏讀就整格不見。
    """
    confidence = ocr_data.get("field_confidence") or {}
    read_names = [reading["name"] for reading in ocr_data.get("readings", [])]
    fields = ["alarm_code", *READING_NAMES, *[name for name in read_names if name not in READING_NAMES]]
    if REVIEW_CONFIDENCE_THRESHOLD is None:
        return fields
    return [name for name in fields if confidence.get(name, 0.0) < REVIEW_CONFIDENCE_THRESHOLD]


def _same_values(a: dict[str, Any], b: dict[str, Any]) -> bool:
    def key(result: dict[str, Any]):
        readings = sorted((r["name"], float(r["value"]), r["unit"]) for r in result.get("readings", []))
        return result.get("alarm_code"), readings
    return key(a) == key(b)


def _invalid(message: str) -> ApiError:
    return ApiError(400, "INVALID_CORRECTIONS", message, module=MODULE)

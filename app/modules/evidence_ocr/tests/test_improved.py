"""
改良版流程（improved.py）：品質擋下、信心門檻、讀不懂就不輸出、框映回原圖、版本字串，以及 API 端點改用改良版。
OCR 換成假的（固定回傳一組字），不需要裝 Tesseract；照片是測試裡現做的假面板。

    pytest app/modules/evidence_ocr/tests/test_improved.py -q
"""

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.common.schemas import SuccessEnvelope
from app.modules.evidence_ocr import dot_matrix, evidence_store, improved, ocr_engine, preprocess, quality, router, screen
from app.modules.evidence_ocr.ocr_engine import OcrOutput, OcrWord
from app.modules.evidence_ocr.tests.contract_checks import assert_ocr_data
from app.modules.evidence_ocr.tests.m2_images import panel_photo, png_bytes
from app.modules.evidence_ocr.tests.test_router import app

LOW = improved.Thresholds(alarm_code=0.0, reading=0.0, version="thr-test")
HIGH = improved.Thresholds(alarm_code=0.9, reading=0.9, version="thr-test")
PANEL_TEXT = [["RTU", "CONTROL"], ["ALARM", "E07"], ["SAT", "12.4", "C"], ["RAT", "22.0", "C"]]


def fake_ocr(lines=PANEL_TEXT, confidence=0.95, engine="tesseract-5.5.0"):
    """
    假的 OCR：不管給什麼圖，都回傳這幾行字。框放在「轉正後的圖」裡（每行高 40、從補邊後開始），
    這樣改良版映回原圖時，框會落在面板上。
    """
    calls = []

    def read(image: np.ndarray) -> OcrOutput:
        calls.append(image.shape)
        words = []
        for row, line in enumerate(lines):
            for col, text in enumerate(line):
                x, y = preprocess.PADDING + 30 + col * 120, preprocess.PADDING + 30 + row * 60
                conf = confidence(text) if callable(confidence) else confidence
                words.append(OcrWord(text=text, confidence=conf, bbox=[x, y, x + 100, y + 40], line_id=(1, 1, row)))
        return OcrOutput(words=words, raw_text="\n".join(" ".join(line) for line in lines), engine_version=engine)

    read.calls = calls
    return read


@pytest.fixture(autouse=True)
def tesseract_fields_only(monkeypatch):
    """
    這個檔案測的是「門檻、讀不懂就不輸出、品質擋下」的規則，假 OCR 的字沒有真的畫在圖上，
    所以關掉點陣重新認字（它在 test_dot_matrix.py 另外測）。
    """
    monkeypatch.setattr(improved, "reread_fields", lambda image, words: (list(words), []))


def run(photo=None, **kwargs):
    photo = panel_photo()[0] if photo is None else photo
    return improved.run_improved(photo, evidence_id="e-1", sha256="abc", **kwargs)


# ---------- 可讀的照片 ----------

def test_readable_panel_outputs_contract_fields_with_boxes_on_the_original_photo():
    result = run(ocr=fake_ocr(), thresholds=LOW)
    assert result.status == "success"
    assert_ocr_data(result.data, 1280, 960)
    data = result.data
    assert (data["quality_status"], data["alarm_code"]) == ("readable", "E07")
    assert [r["name"] for r in data["readings"]] == ["SAT", "RAT"]
    assert data["screen_region"] is not None and len(data["screen_region"]) == 4
    # 面板在原圖 (320, 240)～(960, 600)：映回原圖的框要落在面板裡
    x0, y0, x1, y1 = data["alarm_box"]
    assert 320 <= x0 < x1 <= 960 and 240 <= y0 < y1 <= 600


def test_model_version_names_every_stage():
    """這張沒有任何字被重辨識：版本照實際寫 reread-none，不能寫 dotmatrix-v4（組長 10/10 第 B 點）。"""
    result = run(ocr=fake_ocr(), thresholds=LOW)
    assert result.model_version == (f"improved+{screen.SCREEN_VERSION}+{quality.QUALITY_VERSION}+"
                                    f"{preprocess.PREPROCESS_VERSION}+tesseract-5.5.0+psm6+"
                                    f"reread-none+{improved.TEXT_VERSION}+regex-v2+{improved.GATE_VERSION}+thr-test")
    assert result.data["text_source"]["reread"] is None


# ---------- 文字欄位（組長 10/10 第 E 點、10/11 定案）----------

def fake_reread(changes):
    """
    假的點陣重辨識：changes 是 {第幾個字: (欄位, 候選字或 None, 信心)}。
    候選字是 None 代表模板認不出來：原字保留、信心變 0、記成「沒採用」（跟 reread_fields 一樣）。
    """
    def reread(image, words):
        result, log = list(words), []
        for index, (field_name, candidate, confidence) in changes.items():
            word = words[index]
            adopted = candidate is not None
            result[index] = OcrWord(text=candidate if adopted else word.text,
                                    confidence=confidence if adopted else 0.0, bbox=word.bbox, line_id=word.line_id)
            log.append({"field": field_name, "index": index, "engine_text": word.text,
                        "engine_confidence": word.confidence, "candidate_text": candidate,
                        "confidence": confidence if adopted else 0.0, "bbox": word.bbox, "adopted": adopted})
        return result, log
    return reread


MISREAD_PANEL = [["RTU", "CONTROL"], ["ALARM", "E@?"], ["SAT", "12.8", "C"], ["RAT", "22.0", "C"]]


def test_text_fields_keep_engine_text_and_record_every_reread(monkeypatch):
    """
    主引擎讀成 E@?、12.8；點陣認回 E07、12.0；22.0 那個字模板認不出來（沒採用）。
    raw_text、tesseract_text 保留引擎原文；recognized_text 只在同一個位置換字；每個重辨識的字都有紀錄。
    """
    monkeypatch.setattr(improved, "reread_fields", fake_reread({
        3: ("alarm_code", "E07", 0.93), 5: ("SAT.value", "12.0", 0.91), 8: ("RAT.value", None, 0.0)}))
    result = run(ocr=fake_ocr(MISREAD_PANEL), thresholds=LOW)
    data = result.data
    assert_ocr_data(data, 1280, 960)
    assert data["raw_text"] == "RTU CONTROL\nALARM E@?\nSAT 12.8 C\nRAT 22.0 C", "主引擎原文不改"
    assert data["tesseract_text"] == data["raw_text"]
    assert data["recognized_text"] == "RTU CONTROL\nALARM E07\nSAT 12.0 C\nRAT 22.0 C"
    assert data["normalized_text"] == "RTU CONTROL ALARM E07 SAT 12.0 C RAT 22.0 C"
    assert [block["text"] for block in data["text_blocks"]] == ["RTU CONTROL", "ALARM E07", "SAT 12.0 C", "RAT 22.0 C"]
    assert data["text_blocks"][1]["confidence"] == 0.93, "行的信心用重辨識採用的字的信心"
    assert data["alarm_code"] == "E07" and data["readings"][0]["value"] == 12.0
    assert data["text_source"] == {"engine": "tesseract-5.5.0", "engine_mode": "psm6",
                                   "preprocess": preprocess.PREPROCESS_VERSION,
                                   "reread": dot_matrix.DOT_MATRIX_VERSION, "composer": improved.TEXT_VERSION}
    rereads = data["text_rereads"]
    assert [(r["field"], r["engine_text"], r["candidate_text"], r["adopted"], r["position"]) for r in rereads] == [
        ("alarm_code", "E@?", "E07", True, {"line": 1, "word": 1}),
        ("SAT.value", "12.8", "12.0", True, {"line": 2, "word": 1}),
        ("RAT.value", "22.0", None, False, {"line": 3, "word": 1})]
    assert all(r["method"] == dot_matrix.DOT_MATRIX_VERSION for r in rereads)
    # 框映回原圖：面板在原圖 (320, 240)～(960, 600)
    for r in rereads:
        x0, y0, x1, y1 = r["bbox"]
        assert 320 <= x0 < x1 <= 960 and 240 <= y0 < y1 <= 600
    assert rereads[0]["bbox"] == data["alarm_box"]
    assert f"+psm6+{dot_matrix.DOT_MATRIX_VERSION}+{improved.TEXT_VERSION}+" in result.model_version
    assert "reread" not in result.details, "重辨識紀錄改放 data.text_rereads，不再另存一份"


# ---------- 模板認不出來（組長 10/11 第 2 點：獨立攔下，不靠信心門檻）----------
# 組長在 c44dbac 重現：模板失敗時原字保留、信心 0，但門檻 thr-v4 是 0.00，0 ≥ 0 照樣輸出成正式值、status 還是 success。

ZERO = improved.Thresholds(alarm_code=0.0, reading=0.0, version="thr-zero")


def test_failed_alarm_reread_is_withheld_even_with_zero_threshold(monkeypatch):
    """警報碼那個字模板認不出來：門檻 0 也不能輸出；原文與候選留給覆核，status = needs_review。"""
    monkeypatch.setattr(improved, "reread_fields", fake_reread({3: ("alarm_code", None, 0.0)}))
    result = run(ocr=fake_ocr(), thresholds=ZERO)
    data = result.data
    assert_ocr_data(data, 1280, 960)
    assert data["alarm_code"] is None and data["alarm_box"] is None and "alarm_code" not in data["field_confidence"]
    assert result.status == "needs_review"
    withheld = {item["field"]: item for item in result.details["withheld"]}
    assert withheld["alarm_code"]["reason"] == "reread_failed"
    assert withheld["alarm_code"]["candidate"]["value"] == "E07", "主引擎讀到的值留給覆核的人看"
    assert withheld["alarm_code"]["engine_text"] == "E07"
    assert [item["field"] for item in result.details["withheld"]].count("alarm_code") == 1, "不能再多記一筆 unparseable"
    assert any("模板" in warning for warning in result.warnings)
    assert "ALARM E07" in data["recognized_text"] and data["text_rereads"][0]["adopted"] is False, "全文和紀錄照樣保留"
    assert result.candidates["alarm_code"] is None, "被攔下的欄位不是信心門檻的候選（calibrate.py 不會拿它選門檻）"


@pytest.mark.parametrize("part", ["value", "unit"])
def test_failed_reading_reread_is_withheld_even_with_zero_threshold(monkeypatch, part):
    """SAT 的數值或單位模板認不出來：SAT 不進正式 readings，其他讀值照常；門檻 0 也一樣。"""
    index = 5 if part == "value" else 6                     # PANEL_TEXT：SAT 12.4 C 是第 4～6 個字
    monkeypatch.setattr(improved, "reread_fields", fake_reread({index: (f"SAT.{part}", None, 0.0)}))
    result = run(ocr=fake_ocr(), thresholds=ZERO)
    assert_ocr_data(result.data, 1280, 960)
    assert [r["name"] for r in result.data["readings"]] == ["RAT"]
    assert result.status == "needs_review"
    withheld = {item["field"]: item for item in result.details["withheld"]}
    assert withheld["SAT"]["reason"] == "reread_failed"
    assert (withheld["SAT"]["candidate"]["value"], withheld["SAT"]["candidate"]["unit"]) == (12.4, "C")
    assert [r["name"] for r in result.candidates["readings"]] == ["RAT"]


def test_successful_reread_with_zero_threshold_is_still_output(monkeypatch):
    """對照：模板認得出來（採用）時照常輸出，status = success。"""
    monkeypatch.setattr(improved, "reread_fields", fake_reread({3: ("alarm_code", "E07", 0.93),
                                                                5: ("SAT.value", "12.4", 0.9)}))
    result = run(ocr=fake_ocr(), thresholds=ZERO)
    assert result.status == "success" and result.data["alarm_code"] == "E07"
    assert [r["name"] for r in result.data["readings"]] == ["SAT", "RAT"]


def test_low_confidence_candidates_are_kept_for_the_review_page(monkeypatch):
    """
    第 D 點：低信心的讀值、警報碼不進正式欄位，但候選值（值、單位、信心、位置）留在追溯細節，
    覆核頁顯示成「需要人工確認」；不放進 API 的 data。
    """
    confidence = {"12.4": 0.5, "E07": 0.5}.get
    result = run(ocr=fake_ocr(confidence=lambda text: confidence(text, 0.95)),
                 thresholds=improved.Thresholds(alarm_code=0.8, reading=0.8))
    withheld = {item["field"]: item for item in result.details["withheld"]}
    assert withheld["SAT"]["candidate"] == {"name": "SAT", "value": 12.4, "unit": "C", "confidence": 0.5,
                                            "bbox": withheld["SAT"]["candidate"]["bbox"]}
    assert withheld["alarm_code"]["candidate"]["value"] == "E07"
    assert result.data["alarm_code"] is None and "SAT" not in {r["name"] for r in result.data["readings"]}


def test_text_after_reading_is_kept_when_recapture_is_needed(monkeypatch):
    """讀完字才判定要重拍（例如反光）：保留讀到的全文與重辨識紀錄，但不輸出警報碼和讀值。"""
    monkeypatch.setattr(improved, "reread_fields", fake_reread({3: ("alarm_code", "E07", 0.93)}))
    monkeypatch.setattr(quality, "final_check", lambda metrics, anchors, near_anchors=None, hard_floor=None: quality.QualityReport(
        status="needs_recapture", issues=["glare"], advice=["避開反光"], metrics=metrics))
    data = run(ocr=fake_ocr(MISREAD_PANEL), thresholds=LOW).data
    assert_ocr_data(data, 1280, 960)
    assert data["alarm_code"] is None and data["readings"] == []
    assert data["raw_text"].startswith("RTU CONTROL\nALARM E@?") and "ALARM E07" in data["recognized_text"]
    assert data["tesseract_text"] == data["raw_text"] and len(data["text_rereads"]) == 1


# ---------- 信心門檻與讀不懂的欄位：不輸出、標示人工確認 ----------

def test_low_confidence_alarm_is_withheld_and_flagged():
    result = run(ocr=fake_ocr(confidence=0.6), thresholds=HIGH)
    assert result.data["alarm_code"] is None and result.data["alarm_box"] is None
    assert "alarm_code" not in result.data["field_confidence"]
    assert result.status == "needs_review"
    assert any("低於門檻" in warning for warning in result.warnings)
    assert result.candidates["alarm_code"] == "E07", "套門檻前的候選要留著（calibrate.py 選門檻用）"


def test_unreadable_alarm_code_is_not_guessed():
    """OCR 讀成「E0?」：不能用規則改成 E07（docs/02 第 7.2 節第 3 點），alarm_code 要是 null。"""
    lines = [["ALARM", "E0?"], ["SAT", "12.4", "C"]]
    result = run(ocr=fake_ocr(lines), thresholds=LOW)
    assert result.data["alarm_code"] is None
    assert result.status == "needs_review"
    assert "ALARM E0?" in result.data["raw_text"], "原始文字照樣保留，讓人工對照"
    assert result.details["withheld"][0] == {"field": "alarm_code", "reason": "unparseable"}


def test_alarm_none_is_not_flagged():
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["SAT", "12.4", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None and result.status == "success"


def test_missing_alarm_line_is_flagged():
    result = run(ocr=fake_ocr([["SAT", "12.4", "C"], ["RAT", "22.0", "C"]]), thresholds=LOW)
    assert result.status == "needs_review"
    assert result.details["withheld"][0]["reason"] == "alarm_line_not_found"


def test_two_different_alarm_codes_are_a_conflict():
    result = run(ocr=fake_ocr([["ALARM", "E07"], ["ALARM", "E12"], ["SAT", "1", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None
    assert result.details["withheld"][0]["reason"] == "conflict"


def test_alarm_none_together_with_an_alarm_code_is_a_conflict():
    """
    組長 10/11 第 5 點（ALARM NONE 與 E 碼衝突）：畫面同時讀到「ALARM NONE」和「ALARM E07」是互相矛盾，
    不能輸出 E07、也不能當成沒有警報；警報碼不輸出、標 needs_review、交人工對照原圖（gate-v2）。
    """
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["ALARM", "E07"], ["SAT", "12.4", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None and result.data["alarm_box"] is None
    assert result.status == "needs_review"
    withheld = next(item for item in result.details["withheld"] if item["field"] == "alarm_code")
    assert withheld == {"field": "alarm_code", "reason": "conflict", "candidates": ["E07", "NONE"]}
    assert any("ALARM NONE" in warning for warning in result.warnings)


def test_alarm_none_together_with_an_unreadable_alarm_line_is_a_conflict():
    """「ALARM NONE」加上讀不懂的「ALARM E0?」：不能因為有 NONE 就當成沒有警報。"""
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["ALARM", "E0?"], ["SAT", "12.4", "C"]]), thresholds=LOW)
    assert result.data["alarm_code"] is None
    assert result.status == "needs_review"
    withheld = next(item for item in result.details["withheld"] if item["field"] == "alarm_code")
    assert withheld["reason"] == "conflict" and "NONE" in withheld["candidates"]


def test_alarm_none_conflict_is_withheld_even_with_threshold_zero():
    """門檻 0 的回歸測試：衝突跟信心無關，門檻 0.00 時也不能輸出。"""
    zero = improved.Thresholds(alarm_code=0.0, reading=0.0, version="thr-zero")
    result = run(ocr=fake_ocr([["ALARM", "NONE"], ["ALARM", "E07"], ["SAT", "12.4", "C"]]), thresholds=zero)
    assert result.data["alarm_code"] is None and result.status == "needs_review"


def test_gate_version_records_the_alarm_none_conflict_rule():
    assert improved.GATE_VERSION == "gate-v3"      # gate-v2 加上 gate-v3 的「可能模糊時信心下限」


def test_maybe_blurred_photo_withholds_low_confidence_fields(monkeypatch):
    """gate-v3：品質標 blur（可能模糊）時，信心低於 MAYBE_BLURRED_MIN_CONFIDENCE 的值不輸出，即使門檻檔是 0。"""
    monkeypatch.setattr(quality, "final_check", lambda metrics, anchors, near_anchors=None, hard_floor=None: quality.QualityReport(
        status="readable", issues=["blur"], advice=[], metrics=metrics))
    data = run(ocr=fake_ocr(confidence=improved.MAYBE_BLURRED_MIN_CONFIDENCE - 0.1), thresholds=LOW).data
    assert data["alarm_code"] is None and data["readings"] == []
    data = run(ocr=fake_ocr(confidence=improved.MAYBE_BLURRED_MIN_CONFIDENCE + 0.1), thresholds=LOW).data
    assert data["alarm_code"] == "E07" and len(data["readings"]) == 2


def two_reads(first, second):
    """第一次讀回 first、之後讀回 second 的假 OCR（測 pre-v5「平場校正再讀一次」）。"""
    calls = []

    def read(image):
        calls.append(image.shape)
        return (first if len(calls) == 1 else second)(image)

    read.calls = calls
    return read


def test_flat_field_retry_is_used_when_the_first_read_misses_equipment_words(monkeypatch):
    """pre-v5：第一次只讀到標題 → 強制平場校正再讀；第二次關鍵字比較多就用第二次，結果記 flat_field_retry。"""
    rectify_calls = []
    original = preprocess.rectify
    monkeypatch.setattr(preprocess, "rectify", lambda *args, **kwargs: rectify_calls.append(kwargs) or original(*args, **kwargs))
    ocr = two_reads(fake_ocr([["RTU", "CONTROL"]]), fake_ocr(confidence=0.95))
    result = run(ocr=ocr, thresholds=LOW)
    assert len(ocr.calls) == 2 and rectify_calls[-1] == {"force_flat_field": True}
    assert result.data["quality_status"] == "readable" and result.data["alarm_code"] == "E07"
    assert result.details["preprocess"]["flat_field_retry"] is True


def test_flat_field_retry_withholds_low_confidence_fields():
    """gate-v3：平場校正再讀的那次，信心低於 MAYBE_BLURRED_MIN_CONFIDENCE 的值不輸出（即使門檻檔是 0）。"""
    low = improved.MAYBE_BLURRED_MIN_CONFIDENCE - 0.1
    data = run(ocr=two_reads(fake_ocr([["RTU", "CONTROL"]]), fake_ocr(confidence=low)), thresholds=LOW).data
    assert data["alarm_code"] is None and data["readings"] == []


def test_first_read_is_kept_when_the_retry_reads_no_more_words():
    """再讀一次沒有比較多關鍵字 → 用第一次的結果，不記 flat_field_retry。"""
    result = run(ocr=two_reads(fake_ocr(confidence=0.95), fake_ocr([["RTU", "CONTROL"]])), thresholds=LOW)
    assert result.data["alarm_code"] == "E07" and "flat_field_retry" not in result.details["preprocess"]


def test_near_anchor_words_allow_one_wrong_letter():
    assert improved.count_near_anchor_words("ALARN EQ? SAT 12.8 QAD 5 RAT 23.5") == 4
    assert improved.count_near_anchor_words("ALAM fe? OAT 14.4 wAT 22.0".upper()) == 3   # OAT 只算一個
    assert improved.count_near_anchor_words("VVML PN AN WT PNA PV") == 0
    assert improved.count_near_anchor_words("SATURDAY") == 0


def test_low_confidence_reading_is_dropped_others_kept():
    confidence = {"12.4": 0.5}.get
    result = run(ocr=fake_ocr(confidence=lambda text: confidence(text, 0.95)),
                 thresholds=improved.Thresholds(alarm_code=0.0, reading=0.8))
    assert [r["name"] for r in result.data["readings"]] == ["RAT"]
    assert result.status == "needs_review"


# ---------- 品質不合格：照契約第 5.3 節回應 ----------

def test_blank_photo_is_rejected_without_running_ocr():
    ocr = fake_ocr()
    result = run(np.full((360, 640, 3), 15, np.uint8), ocr=ocr, thresholds=LOW)
    assert ocr.calls == [], "不能用的照片不讀字"
    data = result.data
    assert (data["quality_status"], data["quality_issues"]) == ("needs_recapture", ["blank"])
    assert data["alarm_code"] is None and data["readings"] == [] and data["field_confidence"] == {}
    assert result.status == "needs_review" and result.confidence is None
    assert result.warnings[0] == improved.NEEDS_RECAPTURE_WARNING
    assert quality.ADVICE["blank"] in result.warnings
    assert_ocr_data(data, 640, 360)
    # 讀字前被擋：文字全空、沒跑 Tesseract（docs/02 第 5.3 節）
    assert (data["raw_text"], data["recognized_text"], data["normalized_text"]) == ("", "", "")
    assert (data["tesseract_text"], data["text_source"], data["text_rereads"]) == (None, None, [])
    assert "+reread-none+" in result.model_version


def test_panel_without_equipment_words_keeps_no_text():
    """讀不到任何設備關鍵字、像字的區塊又少 → unrelated，不保留任何文字（docs/02 第 10 節）。"""
    photo = panel_photo(lines=("MEETING", "ROOM"))[0]
    result = run(photo, ocr=fake_ocr([["MEETING"], ["ROOM"]]), thresholds=LOW)
    assert result.data["quality_status"] == "unrelated"
    assert result.data["raw_text"] == "" and result.data["text_blocks"] == []
    assert result.data["recognized_text"] == "" and result.data["tesseract_text"] is None
    assert result.data["text_source"] is None and result.data["text_rereads"] == []
    assert result.warnings[0] == improved.UNRELATED_WARNING


# ---------- 門檻檔 ----------

def test_missing_threshold_file_falls_back_to_safe_default(tmp_path):
    assert improved.load_thresholds(tmp_path / "none.json") is improved.SAFE_DEFAULT_THRESHOLDS


def test_threshold_file_is_read(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"version": "thr-x", "alarm_code": 0.4, "reading": 0.7}), encoding="utf-8")
    thresholds = improved.load_thresholds(path)
    assert (thresholds.alarm_code, thresholds.reading, thresholds.version) == (0.4, 0.7, "thr-x")


def test_committed_threshold_file_was_chosen_on_validation():
    content = json.loads(improved.THRESHOLDS_FILE.read_text(encoding="utf-8"))
    assert content["selected_on"] == "validation"
    assert "holdout" not in json.dumps(content["candidates"]).lower()


# ---------- API：OCR 端點改用改良版 ----------

@pytest.fixture
def reporter(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(ocr_engine, "run_tesseract", lambda *_a, **_k: pytest.fail("空白照片不應該讀字"))
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": "reporter_a"}).status_code == 200
    return browser


def test_ocr_endpoint_asks_for_recapture_on_a_blank_photo(reporter):
    assert router.OCR_METHOD == "improved"
    case_id = "33333333-3333-4333-8333-333333333333"
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images",
                             files={"file": ("blank.png", png_bytes(), "image/png")})
    evidence_id = uploaded.json()["data"]["evidence_id"]
    response = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr")
    assert response.status_code == 200, response.text
    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.status == "needs_review" and envelope.needs_human_review is True
    assert envelope.data["quality_status"] == "needs_recapture"
    assert envelope.data["alarm_code"] is None and envelope.data["readings"] == []
    assert envelope.warnings and envelope.model_version.startswith("improved+")
    # 查詢（GET）回傳同一個 status；追溯細節（details）只存在紀錄裡、不放進回應
    got = reporter.get(f"/api/v1/evidence/{evidence_id}").json()
    assert got["status"] == "needs_review" and "details" not in got["data"]
    assert evidence_store.load_record(evidence_id)["ocr_results"][-1]["details"]["quality_metrics"]

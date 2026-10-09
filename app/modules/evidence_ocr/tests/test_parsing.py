"""
解析規則（parsing.py）：正規化、警報碼、讀值，以及「不猜、不改字」的原則。
用假的 OCR 字清單測試，不需要裝 Tesseract。

    pytest app/modules/evidence_ocr/tests/test_parsing.py -q
"""

from app.modules.evidence_ocr.ocr_engine import OcrWord
from app.modules.evidence_ocr.parsing import build_text_blocks, clip_box, normalize_text, parse_words


def words(*items: tuple[str, float]) -> list[OcrWord]:
    """做一排假的 OCR 字：每個字寬 50 px、間隔 10 px，都在同一行。"""
    result = []
    for index, (text, confidence) in enumerate(items):
        left = index * 60
        result.append(OcrWord(text=text, confidence=confidence, bbox=[left, 100, left + 50, 120], line_id=(1, 1, 1)))
    return result


def test_normalize_only_changes_case_and_spaces():
    assert normalize_text("  Alarm   e07\nSat\t12.4 c ") == "ALARM E07 SAT 12.4 C"


def test_alarm_code_and_its_confidence():
    parsed = parse_words(words(("ALARM", 0.95), ("E07", 0.80)))
    assert parsed.alarm_code == "E07"
    assert parsed.alarm_confidence == 0.80, "只看組成警報碼那個字的信心"
    assert parsed.alarm_box == [60, 100, 110, 120], "只框警報碼那個字"


def test_lower_case_is_normalized_before_matching():
    assert parse_words(words(("alarm", 0.9), ("e12", 0.9))).alarm_code == "E12"


def test_alarm_none_means_no_alarm_code():
    parsed = parse_words(words(("ALARM", 0.9), ("NONE", 0.9)))
    assert parsed.alarm_code is None and parsed.alarm_confidence is None and parsed.alarm_box is None


def test_uncertain_characters_are_never_guessed():
    """docs/02 第 7.2 節：不得把不確定字元硬改成特定代碼。字母 O、問號都不能被當成數字。"""
    for code in ("EO7", "E0?", "E7", "E077X"):
        assert parse_words(words(("ALARM", 0.9), (code, 0.9))).alarm_code is None, code


def test_readings_with_value_unit_confidence_and_box():
    parsed = parse_words(words(("SAT", 0.9), ("12.4", 0.6), ("C", 0.8), ("OAD", 0.9), ("35", 0.9), ("%", 0.7)))
    sat, oad = parsed.readings
    assert (sat.name, sat.value, sat.unit) == ("SAT", 12.4, "C")
    assert sat.confidence == 0.6, "三個字裡最低的信心"
    assert sat.bbox == [0, 100, 170, 120], "三個字的外框"
    assert (oad.name, oad.value, oad.unit) == ("OAD", 35, "%")
    assert isinstance(oad.value, int) and isinstance(sat.value, float), "跟標註資料一樣：小數是 float、整數是 int"


def test_value_and_unit_stuck_together_still_parses():
    parsed = parse_words(words(("RAT", 0.9), ("22.0C", 0.9)))
    assert [(r.name, r.value, r.unit) for r in parsed.readings] == [("RAT", 22.0, "C")]


def test_unit_must_end_the_word():
    """「SAT 12 CONTROL」的 C 是別的字的開頭，不是單位。"""
    assert parse_words(words(("SAT", 0.9), ("12", 0.9), ("CONTROL", 0.9))).readings == []


def test_same_reading_twice_keeps_the_first():
    parsed = parse_words(words(("SAT", 0.9), ("12.4", 0.9), ("C", 0.9), ("SAT", 0.9), ("99.9", 0.9), ("C", 0.9)))
    assert [r.value for r in parsed.readings] == [12.4]


def test_normalized_text_joins_all_words():
    parsed = parse_words(words(("Unit", 0.9), ("RTU-01", 0.9), ("ALARM", 0.9), ("E23", 0.9)))
    assert parsed.normalized_text == "UNIT RTU-01 ALARM E23"


def test_nothing_readable():
    parsed = parse_words([])
    assert (parsed.normalized_text, parsed.alarm_code, parsed.readings, parsed.text_blocks) == ("", None, [], [])


def test_text_blocks_keep_reading_order_and_original_case():
    """文字區塊照 OCR 給字的順序；保留讀到的大小寫（正規化只用在 normalized_text）。"""
    line_one = words(("Rtu", 0.9), ("Control", 0.7))
    line_two = [OcrWord("ALARM", 0.95, [0, 200, 50, 220], (1, 1, 2)),
                OcrWord("E07", 0.85, [60, 200, 110, 220], (1, 1, 2))]
    blocks = build_text_blocks(line_one + line_two)
    assert [(b.text, b.confidence, b.bbox) for b in blocks] == [
        ("Rtu Control", 0.7, [0, 100, 110, 120]),
        ("ALARM E07", 0.85, [0, 200, 110, 220]),
    ]


def test_blank_words_do_not_make_blocks():
    assert build_text_blocks(words((" ", 0.9))) == []


def test_clip_box_keeps_boxes_inside_the_image():
    assert clip_box([-5, -1, 700, 400], 640, 360) == [0, 0, 640, 360]
    assert clip_box([10, 20, 30, 40], 640, 360) == [10, 20, 30, 40]

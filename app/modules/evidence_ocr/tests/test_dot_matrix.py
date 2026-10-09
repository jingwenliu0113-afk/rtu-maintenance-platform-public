"""
點陣模板比對（dot_matrix.py）：Ø 和 8、3 和 S 這些 Tesseract 會認錯的字，以及重新認字接進改良版（improved.reread_fields）。
字是測試裡用同一套 5×7 點陣畫出來的，不讀資料集、不需要 Tesseract。

    pytest app/modules/evidence_ocr/tests/test_dot_matrix.py -q
"""

import cv2
import numpy as np
import pytest

from app.modules.evidence_ocr import dot_matrix, improved
from app.modules.evidence_ocr.ocr_engine import OcrWord
from data_factory.generators.generate_m2 import FONT as GENERATOR_FONT

CELL = 6        # 每一格點陣畫成 6×6 像素（字高 42 像素，跟改良版轉正後的字高接近）


def render(text: str, cell: int = CELL, margin: int = 8) -> np.ndarray:
    """
    用 5×7 點陣畫出一串字：深色底、亮色字（跟面板一樣），每個字占 6 格寬。
    字形用產生器原本的定義（generate_m2.FONT），不用 dot_matrix 裡抄的那份，測試才是獨立的對照。
    """
    image = np.full((7 * cell + 2 * margin, 6 * cell * len(text) + 2 * margin), 30, np.uint8)
    for index, char in enumerate(text):
        rows = GENERATOR_FONT[char]
        for y, line in enumerate(rows):
            for x, bit in enumerate(line):
                if bit == "1":
                    left, top = margin + (index * 6 + x) * cell, margin + y * cell
                    image[top:top + cell, left:left + cell] = 220
    return image


@pytest.mark.parametrize("text", ["12.0", "22.8", "35", "-3.5", "90.6", "7"])
def test_values_are_read_exactly(text):
    reading = dot_matrix.read_value(render(text))
    assert reading.text == text
    assert reading.confidence > 0.8


def test_slashed_zero_is_not_read_as_eight():
    """Tesseract 把面板的 Ø 讀成 8（12.0 → 12.8）；模板比對要分得出來。"""
    assert dot_matrix.read_value(render("0")).text == "0"
    assert dot_matrix.read_value(render("8")).text == "8"


@pytest.mark.parametrize("text", ["E07", "E12", "E23", "E99", "NONE"])
def test_alarm_codes_are_read_in_their_fixed_formats(text):
    reading = dot_matrix.read_alarm(render(text))
    assert reading.text == text and reading.confidence > 0.8


def test_alarm_with_wrong_number_of_characters_is_not_guessed():
    """兩個字元、五個字元都不符合格式：不猜，回 None、信心 0。"""
    assert dot_matrix.read_alarm(render("E7")).text is None
    assert dot_matrix.read_alarm(render("E0712")).text is None


def test_alarm_must_start_with_e():
    """第一個字元比 E 和數字，數字贏就不是警報碼（不會把 307 硬當成 E07）。"""
    assert dot_matrix.read_alarm(render("307")).text is None


@pytest.mark.parametrize("unit", ["C", "%"])
def test_units(unit):
    assert dot_matrix.read_unit(render(unit)).text == unit


def test_slightly_blurred_and_tilted_digits_still_match():
    """手機拍的字會有一點糊、一點斜（轉正後仍殘留）：還是要認得出來。"""
    image = render("23.0")
    height, width = image.shape
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), 2.0, 1.0)
    tilted = cv2.warpAffine(image, matrix, (width, height), borderValue=30)
    reading = dot_matrix.read_value(cv2.GaussianBlur(tilted, (0, 0), 1.2))
    assert reading.text == "23.0"


def test_noise_has_no_confident_reading():
    noise = np.random.default_rng(1).integers(0, 255, (50, 120)).astype(np.uint8)
    reading = dot_matrix.read_value(noise)
    assert reading.text is None or reading.confidence < 0.5


def test_only_long_flat_strokes_do_not_crash():
    """只有一條橫線（每一塊都太扁）時，切字回傳空清單，不會出錯（10/9 測試抓到的錯誤）。"""
    image = np.zeros((40, 200), np.uint8)
    image[18:22, 5:195] = 255
    assert dot_matrix.segment(image) == []
    assert dot_matrix.read_value(image).text is None


# ---------- 接進改良版：Tesseract 找位置，模板比對認字 ----------

def test_reread_fields_replaces_misread_tokens_and_keeps_a_log():
    """Tesseract 讀成 E@?、12.8：照它給的位置裁出來，用模板重新認成 E07、12.0；原本讀到什麼記在紀錄裡。"""
    parts = [render("E07"), render("12.0"), render("C")]
    line = np.hstack(parts)
    edges = np.cumsum([0] + [part.shape[1] for part in parts])
    height = line.shape[0]
    words = [OcrWord("ALARM", 0.9, [0, 0, 1, 1], (1, 1, 1)),
             OcrWord("E@?", 0.7, [int(edges[0]) + 4, 4, int(edges[1]) - 4, height - 4], (1, 1, 1)),
             OcrWord("SAT", 0.9, [0, 0, 1, 1], (1, 1, 1)),
             OcrWord("12.8", 0.8, [int(edges[1]) + 4, 4, int(edges[2]) - 4, height - 4], (1, 1, 1)),
             OcrWord("C", 0.9, [int(edges[2]) + 4, 4, int(edges[3]) - 4, height - 4], (1, 1, 1))]
    reread, log = improved.reread_fields(line, words)
    assert [w.text for w in reread] == ["ALARM", "E07", "SAT", "12.0", "C"]
    assert words[1].text == "E@?", "原本的清單不會被改"
    assert [(item["field"], item["tesseract"], item["dot_matrix"]) for item in log] == [
        ("alarm_code", "E@?", "E07"), ("SAT.value", "12.8", "12.0"), ("SAT.unit", "C", "C")]


def test_token_that_cannot_be_read_keeps_text_but_loses_confidence():
    """模板認不出來時，文字留 Tesseract 的，但信心設 0，交給門檻擋下、請人工確認。"""
    blank = np.full((60, 200), 30, np.uint8)
    words = [OcrWord("ALARM", 0.9, [0, 0, 80, 50], (1, 1, 1)), OcrWord("E07", 0.95, [100, 0, 190, 50], (1, 1, 1))]
    reread, log = improved.reread_fields(blank, words)
    assert reread[1].text == "E07" and reread[1].confidence == 0.0
    assert log[0]["dot_matrix"] is None


def test_next_keyword_is_not_treated_as_a_unit():
    """單位被漏讀時（SAT 12.0 OAD），後面的 OAD 不能被當成單位重認。"""
    image = np.full((60, 400), 30, np.uint8)
    words = [OcrWord("SAT", 0.9, [0, 0, 50, 40], (1, 1, 1)), OcrWord("12.0", 0.9, [60, 0, 150, 40], (1, 1, 1)),
             OcrWord("OAD", 0.9, [200, 0, 260, 40], (1, 1, 1))]
    _, log = improved.reread_fields(image, words)
    assert [item["field"] for item in log] == ["SAT.value"]


# ---------- 修正 1（10/9）：名稱也用模板比對 ----------
# development 有 19 筆讀值沒輸出，是因為 Tesseract 把名稱讀錯（OAD 12、SAT 4、RAT 3），程式找不到名稱，後面的數值就沒被重認。

@pytest.mark.parametrize("name", ["SAT", "RAT", "OAD"])
def test_reading_names_are_recognised_from_pixels(name):
    reading = dot_matrix.read_name(render(name))
    assert reading.text == name and reading.confidence > 0.8


def test_letter_o_is_not_digit_zero_in_oad():
    """OAD 的 O 是 O（沒有斜線），不能因為像 0 就不認；反過來 0AD（真的是零）不能被認成 OAD。"""
    assert dot_matrix.read_name(render("OAD")).text == "OAD"
    assert dot_matrix.read_name(render("0AD")).text is None


@pytest.mark.parametrize("other", ["RTU", "UNIT", "ALARM", "E07", "S", "SA"])
def test_other_words_are_not_turned_into_names(other):
    assert dot_matrix.read_name(render(other)).text is None


def test_misread_name_is_recognised_and_its_value_is_reread():
    """Tesseract 把 OAD 讀成 0AD：名稱用模板認回 OAD，後面的數值、單位也跟著重認，紀錄裡寫明原本讀到什麼。"""
    parts = [render("OAD"), render("35"), render("%")]
    line = np.hstack(parts)
    edges = np.cumsum([0] + [part.shape[1] for part in parts])
    height = line.shape[0]

    def box(index: int) -> list[int]:
        return [int(edges[index]) + 4, 4, int(edges[index + 1]) - 4, height - 4]

    words = [OcrWord("0AD", 0.6, box(0), (1, 1, 1)), OcrWord("3S", 0.5, box(1), (1, 1, 1)),
             OcrWord("¥", 0.4, box(2), (1, 1, 1))]
    reread, log = improved.reread_fields(line, words)
    assert [w.text for w in reread] == ["OAD", "35", "%"]
    assert log[0]["field"] == "name" and (log[0]["tesseract"], log[0]["dot_matrix"]) == ("0AD", "OAD")


def test_word_without_anything_after_it_is_not_checked_as_a_name():
    """名稱後面一定接數值；後面沒有字的短字（例如畫面角落的雜字）不拿去比名稱。"""
    line = render("SAT")
    words = [OcrWord("5AT", 0.6, [4, 4, line.shape[1] - 4, line.shape[0] - 4], (1, 1, 1))]
    reread, log = improved.reread_fields(line, words)
    assert reread[0].text == "5AT" and log == []


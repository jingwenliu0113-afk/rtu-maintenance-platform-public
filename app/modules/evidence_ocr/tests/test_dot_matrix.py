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
from app.modules.evidence_ocr.parsing import parse_words
from data_factory.generators.generate_m2 import FONT as GENERATOR_FONT

CELL = 6        # 每一格點陣畫成 6×6 像素（字高 42 像素，跟改良版轉正後的字高接近）


def render(text: str, cell: int = CELL, margin: int = 8, pitch: int = 6) -> np.ndarray:
    """
    用 5×7 點陣畫出一串字：深色底、亮色字（跟面板一樣），每個字占 pitch 格寬（面板是 6：5 格字＋1 格空隙）。
    pitch=5 時字跟字之間沒有空隙，用來模擬手機照片糊掉、相鄰的字黏成一塊。
    字形用產生器原本的定義（generate_m2.FONT），不用 dot_matrix 裡抄的那份，測試才是獨立的對照。
    """
    image = np.full((7 * cell + 2 * margin, pitch * cell * len(text) + 2 * margin), 30, np.uint8)
    for index, char in enumerate(text):
        rows = GENERATOR_FONT[char]
        for y, line in enumerate(rows):
            for x, bit in enumerate(line):
                if bit == "1":
                    left, top = margin + (index * pitch + x) * cell, margin + y * cell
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
    # 紀錄（組長 10/11）：第幾個字、原字、候選字、是否採用、位置（這裡傳進去的圖就是座標系，改良版再映回原圖）
    assert [(item["field"], item["index"], item["engine_text"], item["candidate_text"], item["adopted"])
            for item in log] == [("alarm_code", 1, "E@?", "E07", True), ("SAT.value", 3, "12.8", "12.0", True),
                                 ("SAT.unit", 4, "C", "C", True)]
    assert log[0]["bbox"] == words[1].bbox and log[0]["engine_confidence"] == 0.7


def test_token_that_cannot_be_read_keeps_text_but_loses_confidence():
    """模板認不出來時，文字留 Tesseract 的，但信心設 0，交給門檻擋下、請人工確認。"""
    blank = np.full((60, 200), 30, np.uint8)
    words = [OcrWord("ALARM", 0.9, [0, 0, 80, 50], (1, 1, 1)), OcrWord("E07", 0.95, [100, 0, 190, 50], (1, 1, 1))]
    reread, log = improved.reread_fields(blank, words)
    assert reread[1].text == "E07" and reread[1].confidence == 0.0
    assert (log[0]["candidate_text"], log[0]["adopted"], log[0]["confidence"]) == (None, False, 0.0)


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
    assert log[0]["field"] == "OAD.name" and (log[0]["engine_text"], log[0]["candidate_text"]) == ("0AD", "OAD")


def test_word_without_anything_after_it_is_not_checked_as_a_name():
    """名稱後面一定接數值；後面沒有字的短字（例如畫面角落的雜字）不拿去比名稱。"""
    line = render("SAT")
    words = [OcrWord("5AT", 0.6, [4, 4, line.shape[1] - 4, line.shape[0] - 4], (1, 1, 1))]
    reread, log = improved.reread_fields(line, words)
    assert reread[0].text == "5AT" and log == []


# ---------- 修正 2（10/9）：等寬切字 ----------
# development 的手機照片有相鄰的字黏成一塊（PHONE-006 的 22.0 認成 2.0、PHONE-009 的 23.5 認成 9.5），
# 以及整行是斜的、小數點比最左邊的字高，被當成雜點丟掉（PHONE-012 的 25.0 認成 250）。

def touching(text: str) -> np.ndarray:
    """字跟字之間沒有空隙（黏在一起），再稍微糊一點，像手機照片。"""
    return cv2.GaussianBlur(render(text, pitch=5), (0, 0), 0.8)


@pytest.mark.parametrize("text", ["22.0", "23.5", "24.0", "123", "15.2"])
def test_touching_digits_are_split_by_the_fixed_pitch(text):
    assert dot_matrix.read_value(touching(text)).text == text


def test_separate_digits_are_not_split():
    """本來就分開的字不能被切錯：窄的 1、寬的 0、8、% 都維持一個字元。"""
    for text in ["11.1", "10.8", "88"]:
        assert dot_matrix.read_value(render(text)).text == text
    assert dot_matrix.read_unit(render("%")).text == "%"


def test_decimal_point_on_a_tilted_line_is_kept():
    """整行斜斜往右上（左邊比較低）：小數點要跟旁邊的字比高度，不能跟整排最低的字比。"""
    image = render("25.0")
    height, width = image.shape
    # 斜率 0.15：每往右 1 像素往上 0.15 像素（0.12 時還不會出錯，0.15 起現在的程式會把小數點丟掉）
    shear = np.float32([[1, 0, 0], [-0.15, 1, 0.15 * width]])
    tilted = cv2.warpAffine(image, shear, (width, height + int(0.15 * width)), borderValue=30)
    assert dot_matrix.read_value(tilted).text == "25.0"


def stretched_line(parts: list[str], stretch: float) -> tuple[np.ndarray, list[OcrWord]]:
    """畫一行字（每個詞之間空一格），整行橫向拉寬 stretch 倍，回傳 (圖, 每個詞的框)。"""
    images = [render(text) for text in parts]
    line = np.hstack(images)
    line = cv2.resize(line, (int(line.shape[1] * stretch), line.shape[0]), interpolation=cv2.INTER_LINEAR)
    edges = np.cumsum([0] + [image.shape[1] for image in images]) * stretch
    height = line.shape[0]
    words = [OcrWord(text, 0.9, [int(edges[i]) + 6, 6, int(edges[i + 1]) - 6, height - 6], (1, 1, 1))
             for i, text in enumerate(parts)]
    return line, words


def test_horizontally_stretched_line_is_not_cut_into_too_many_characters():
    """
    畫面被橫向拉寬時（development PHONE-010：曲面螢幕，轉正後每個字 7.4～7.7 格寬），
    不能把單一個字誤當成兩個字黏在一起而切開。字距改用同一行名稱（字數已知）的寬度來量。
    """
    line, words = stretched_line(["ALARM", "E07"], 1.6)
    words[1] = OcrWord("Eee", 0.5, words[1].bbox, words[1].line_id)
    reread, _ = improved.reread_fields(line, words)
    assert reread[1].text == "E07"

    line, words = stretched_line(["OAD", "5", "%"], 1.6)
    reread, _ = improved.reread_fields(line, words)
    assert [w.text for w in reread] == ["OAD", "5", "%"]


def test_touching_digits_on_a_stretched_line_are_still_split():
    """拉寬的畫面上，真的黏在一起的兩個字（寬度約兩個字距）還是要切開。"""
    value = cv2.GaussianBlur(render("22.0", pitch=5), (0, 0), 0.8)
    name = render("RAT")
    line = np.hstack([name, value])
    line = cv2.resize(line, (int(line.shape[1] * 1.6), line.shape[0]), interpolation=cv2.INTER_LINEAR)
    split = int(name.shape[1] * 1.6)
    height = line.shape[0]
    words = [OcrWord("RAT", 0.9, [6, 6, split - 6, height - 6], (1, 1, 1)),
             OcrWord("2.0", 0.6, [split + 6, 6, line.shape[1] - 6, height - 6], (1, 1, 1))]
    reread, _ = improved.reread_fields(line, words)
    assert reread[1].text == "22.0"


# ---------- 修正 3（10/9）：分出黏在數值上的單位 ----------
# development：Tesseract 把「22.5 C」讀成一個字，模板把 C 當成數字（22.52、12.46、22.06），整筆沒輸出；
# 單位那個字被讀成 3 個字元（PHONE-012 的「(fe」）時，原本只重認 2 個字元以內，被跳過。

@pytest.mark.parametrize("text", ["24.0C", "22.5C", "12.4C", "35%", "5%"])
def test_unit_stuck_to_the_value_is_separated(text):
    assert dot_matrix.read_value(render(text)).text == text


@pytest.mark.parametrize("text", ["12.4", "100", "90", "8"])
def test_values_without_unit_are_unchanged(text):
    """沒有單位時不能把最後一個數字當成單位（例如 0 不能變成 C）。"""
    assert dot_matrix.read_value(render(text)).text == text


def line_of(parts: list[str], texts: list[str]) -> tuple[np.ndarray, list[OcrWord]]:
    """把幾段字並排畫成一行；texts 是 Tesseract「讀到」的字（可以跟畫的不一樣）。"""
    images = [render(part) for part in parts]
    line = np.hstack(images)
    edges = np.cumsum([0] + [image.shape[1] for image in images])
    height = line.shape[0]
    return line, [OcrWord(text, 0.6, [int(edges[i]) + 4, 4, int(edges[i + 1]) - 4, height - 4], (1, 1, 1))
                  for i, text in enumerate(texts)]


def test_value_with_stuck_unit_becomes_a_reading():
    """Tesseract 讀成「RAT 24.0€」（單位黏在數值上，後面沒有單位的字）：要變成讀值 RAT 24.0 C。"""
    line, words = line_of(["RAT", "24.0C"], ["RAT", "24.0€"])
    reread, _ = improved.reread_fields(line, words)
    readings = parse_words(reread).readings
    assert [(r.name, r.value, r.unit) for r in readings] == [("RAT", 24.0, "C")]


def test_unit_read_as_three_characters_is_still_reread():
    """單位被 Tesseract 讀成 3 個字元（例如「(fe」），也要用模板重認。"""
    line, words = line_of(["RAT", "25.0", "C"], ["RAT", "25.9", "(fe"])
    reread, _ = improved.reread_fields(line, words)
    assert [w.text for w in reread] == ["RAT", "25.0", "C"]


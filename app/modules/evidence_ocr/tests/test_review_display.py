"""
覆核頁的顯示細節（第 6 步實測 PHONE-007 時發現）：

    1. 模型沒讀出值的格子，位置是從「讀到的文字行」推測的。Tesseract 常把左右兩欄讀成同一行
       （例如「RAT 22.5 STATUS FAULT」），以前整行都當成那一格的位置，框和裁切片段會橫跨兩欄。
       現在只取那一段（名稱加後面的值、單位），照字元位置按比例切出大概的範圍。
    2. 警報碼讀不到時，來源要寫「模型沒讀到」（跟讀值一樣）；畫面明確寫 ALARM NONE 才是「模型」。

    pytest app/modules/evidence_ocr/tests/test_review_display.py -q
"""

from app.modules.evidence_ocr import views


def line(text: str, bbox: list[int]) -> dict:
    return {"text": text, "confidence": 0.5, "bbox": bbox}


def test_hint_box_covers_only_the_part_of_a_merged_line():
    """「RAT 22.5 STATUS FAULT」共 21 個字元，RAT 那一段「RAT 22.5」是前 8 個 → 框只到 8/21 的位置。"""
    data = {"text_blocks": [line("RAT 22.5 STATUS FAULT", [100, 50, 310, 70])]}
    assert views._line_hint(data, "RAT") == [100, 50, 180, 70]


def test_hint_box_for_a_field_in_the_right_column():
    """「SAT 14.8 C OAD 48 %」：OAD 從第 11 個字元開始到結尾 → 框在後半段；SAT 那一段在前半段。"""
    data = {"text_blocks": [line("SAT 14.8 C OAD 48 %", [0, 0, 190, 20])]}
    assert views._line_hint(data, "OAD") == [110, 0, 190, 20]
    assert views._line_hint(data, "SAT") == [0, 0, 100, 20]


def test_hint_box_stops_at_the_next_label_even_if_values_are_missing():
    """名稱後面直接接另一個名稱（值沒讀到）：只框名稱本身，不吃到下一格。"""
    data = {"text_blocks": [line("SAT RAT 22.5 C", [0, 0, 140, 10])]}
    assert views._line_hint(data, "SAT") == [0, 0, 30, 10]


def test_hint_box_on_a_line_with_only_that_field_is_the_whole_line():
    data = {"text_blocks": [line("ALARM E0?", [10, 10, 100, 30])]}
    assert views._line_hint(data, "ALARM") == [10, 10, 100, 30]


def test_hint_box_uses_word_positions_when_they_were_saved():
    """
    改良版有存每個字在原圖上的位置（details.word_boxes）時，直接把那一段的字框合起來：
    斜拍時整行的框會被斜度撐得很高，每個字的框不會（第 6 步實測 PHONE-007 發現）。
    """
    data = {"text_blocks": [line("RAT 22.5 STATUS FAULT", [100, 50, 600, 300])]}
    words = [{"text": "RAT", "bbox": [100, 50, 150, 80], "line": 0},
             {"text": "22.5", "bbox": [160, 60, 230, 92], "line": 0},
             {"text": "STATUS", "bbox": [400, 200, 500, 240], "line": 0},
             {"text": "FAULT", "bbox": [510, 260, 600, 300], "line": 0}]
    assert views._line_hint(data, "RAT", words) == [100, 50, 230, 92]


def test_hint_box_skips_garbage_after_the_value():
    """
    名稱後面只帶「像數值或單位」的字（有數字，或是 C、%）。PHONE-007 的「C」被讀成「©」，框又高又偏，
    帶進來會把框撐高；遇到這種亂碼就停。
    """
    data = {"text_blocks": [line("SAT 14.80 © ORD 48 8", [0, 0, 100, 10])]}
    words = [{"text": "SAT", "bbox": [795, 1446, 911, 1557], "line": 0},
             {"text": "14.80", "bbox": [953, 1464, 1215, 1612], "line": 0},
             {"text": "©", "bbox": [1377, 1514, 1446, 1699], "line": 0},
             {"text": "ORD", "bbox": [1511, 1545, 1694, 1690], "line": 0}]
    assert views._line_hint(data, "SAT", words) == [795, 1446, 1215, 1612]


def test_improved_saves_word_positions_for_each_text_line():
    """改良版把每個字的位置存進追溯細節，line 對到 text_blocks 的第幾行（不放進 API 回應）。"""
    from app.modules.evidence_ocr.tests.test_improved import LOW, fake_ocr, run
    result = run(ocr=fake_ocr(), thresholds=LOW)
    words = result.details["word_boxes"]
    blocks = result.data["text_blocks"]
    for index, block in enumerate(blocks):
        assert " ".join(w["text"] for w in words if w["line"] == index) == block["text"]
    assert all(len(w["bbox"]) == 4 for w in words)


def test_hint_box_is_none_when_the_label_was_not_read():
    assert views._line_hint({"text_blocks": [line("STATUS FAULT", [0, 0, 10, 10])]}, "SAT") is None


def unread_alarm_data(text: str) -> dict:
    return {"alarm_code": None, "alarm_box": None, "readings": [], "field_confidence": {},
            "normalized_text": text, "text_blocks": [line(text, [0, 0, 100, 10])]}


def test_unread_alarm_source_says_the_model_did_not_read_it():
    alarm = views._fields(unread_alarm_data("ALARM £12"), None, None)[0]
    assert alarm["source"] == "模型沒讀到"


def test_alarm_none_on_screen_is_a_model_answer():
    """畫面明確寫 ALARM NONE：模型讀到「沒有警報」，來源是模型。"""
    alarm = views._fields(unread_alarm_data("ALARM NONE"), None, None)[0]
    assert alarm["source"] == "模型"

# ---------- 斜四邊形（照標註頁的畫法：跟著螢幕斜度，不是直立長方形）----------

def test_box_corners_are_mapped_back_one_by_one():
    """轉正圖上的框，四個角各自用反矩陣映回原圖；沒有斜度（單位矩陣）時就是原本的四個角。"""
    import numpy as np
    from app.modules.evidence_ocr import screen
    quad = screen.map_quad_to_original([10, 20, 50, 40], np.eye(3), 100, 100)
    assert quad == [[10, 20], [50, 20], [50, 40], [10, 40]]


def test_improved_saves_a_slanted_quad_for_each_word():
    from app.modules.evidence_ocr.tests.test_improved import LOW, fake_ocr, run
    result = run(ocr=fake_ocr(), thresholds=LOW)
    for word in result.details["word_boxes"]:
        assert len(word["quad"]) == 4 and all(len(point) == 2 for point in word["quad"])


def test_field_gets_a_slanted_outline_from_its_words():
    """
    一格的斜框：第一個字的左邊 → 最後一個字的右邊（左上、右上、右下、左下）。
    讀到的格子和推測位置的格子都一樣畫（畫面上畫這個，不畫直立長方形）。
    """
    words = [{"text": "RAT", "bbox": [100, 50, 150, 90], "quad": [[100, 60], [150, 50], [150, 80], [100, 90]], "line": 0},
             {"text": "22.5", "bbox": [160, 40, 230, 78], "quad": [[160, 48], [230, 40], [230, 70], [160, 78]], "line": 0},
             {"text": "STATUS", "bbox": [400, 0, 500, 40], "quad": [[400, 10], [500, 0], [500, 30], [400, 40]], "line": 0}]
    assert views._line_outline(words, "RAT") == [[100, 60], [230, 40], [230, 70], [100, 90]]
    assert views._line_outline(words, "SAT") is None
    assert views._line_outline(None, "RAT") is None, "舊紀錄沒有每個字的位置：不畫斜框，照舊畫長方形"


def test_detail_config_carries_the_outline_for_the_page_script(monkeypatch):
    from app.modules.evidence_ocr.tests.test_fallbacks import isolated, upload_and_ocr, use_ocr  # noqa: F401
    from app.modules.evidence_ocr.tests.m2_images import panel_photo
    from app.modules.evidence_ocr.tests.test_improved import fake_ocr
    from app.modules.evidence_ocr.tests.test_pages import login
    use_ocr(monkeypatch, fake_ocr())
    browser = login("supervisor_a")
    evidence_id, _ = upload_and_ocr(browser, panel_photo()[0])
    page = browser.get(f"/demo/evidence/{evidence_id}").text
    assert '"outline": [[' in page

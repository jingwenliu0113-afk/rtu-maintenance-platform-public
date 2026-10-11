"""
M2 辨識結果的格式檢查（docs/02 第 4.2 節＋組長 10/5 確認的規則），給各個測試共用。

baseline、改良版、Golden Case 假資料都要通過同一套檢查（組長：baseline 與改良版使用相同格式）：
  1. 所有框都是原圖像素座標 [x0, y0, x1, y1]，左上到右下，不能超出圖片
  2. alarm_code 是 None 時，alarm_box 也要是 None；有警報碼就一定有 alarm_box
  3. 信心都在 0～1；field_confidence 有警報碼與每個讀值的信心
  4. text_blocks 每一筆都有 text、confidence、bbox；沒有文字時是 []
  5. screen_region 是 None，或 4 個 [x, y] 整數點，每個點都在圖片裡（TODO.md 第 5 步）
"""

from typing import Any

# 契約第 4.2 節加上 10/5 新增的 alarm_box、text_blocks，以及第 6 步（組長 10/10）新增的 screen_source
OCR_FIELDS = {"evidence_id", "sha256", "quality_status", "quality_issues", "screen_region", "screen_source", "raw_text",
              "normalized_text", "alarm_code", "alarm_box", "readings", "text_blocks", "field_confidence",
              "review_status"}


def assert_box(box: Any, width: int, height: int, label: str) -> None:
    """一個框：4 個整數、左上在右下的左上方、整個在圖片裡。"""
    assert isinstance(box, list) and len(box) == 4 and all(isinstance(v, int) for v in box), f"{label} 格式不對：{box}"
    x0, y0, x1, y1 = box
    assert 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height, f"{label} 超出圖片或左上右下顛倒：{box}"


def assert_confidence(value: Any, label: str) -> None:
    assert isinstance(value, (int, float)) and 0 <= value <= 1, f"{label} 的信心要在 0～1：{value}"


def assert_ocr_data(data: dict[str, Any], width: int, height: int) -> None:
    """檢查一筆辨識結果（SuccessEnvelope 的 data）符合上面 4 條規則。"""
    assert OCR_FIELDS <= data.keys(), f"少了欄位：{OCR_FIELDS - data.keys()}"

    # 規則 2：警報碼和它的框一起有、一起沒有
    if data["alarm_code"] is None:
        assert data["alarm_box"] is None, "沒有警報碼時，alarm_box 要是 None"
        assert "alarm_code" not in data["field_confidence"]
    else:
        assert_box(data["alarm_box"], width, height, "alarm_box")
        assert_confidence(data["field_confidence"]["alarm_code"], "alarm_code")

    # 規則 1、3：每個讀值都有信心和框，field_confidence 也有它
    for reading in data["readings"]:
        assert {"name", "value", "unit", "confidence", "bbox"} <= reading.keys()
        assert_box(reading["bbox"], width, height, f"讀值 {reading['name']}")
        assert_confidence(reading["confidence"], reading["name"])
        assert data["field_confidence"][reading["name"]] == reading["confidence"]

    # 規則 5：螢幕範圍
    if data["screen_region"] is not None:
        region = data["screen_region"]
        assert isinstance(region, list) and len(region) == 4, f"screen_region 要 4 個點：{region}"
        for x, y in region:
            assert isinstance(x, int) and isinstance(y, int) and 0 <= x <= width and 0 <= y <= height,                 f"screen_region 的點超出圖片：{region}"

    # 規則 6：螢幕範圍從哪來（auto 自動找、manual 人工框選；baseline 不找螢幕是 None）
    assert data["screen_source"] in ("auto", "manual", None), data["screen_source"]
    if data["screen_source"] is None:
        assert data["screen_region"] is None, "沒有找螢幕，就不能有螢幕範圍"

    # 規則 4：文字區塊
    assert isinstance(data["text_blocks"], list)
    for block in data["text_blocks"]:
        assert set(block) == {"text", "confidence", "bbox"}, block
        assert block["text"].strip(), "文字區塊不能是空白"
        assert_box(block["bbox"], width, height, f"文字區塊「{block['text']}」")
        assert_confidence(block["confidence"], block["text"])

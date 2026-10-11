"""
M2 辨識結果的格式檢查（docs/02 第 4.2 節＋組長 10/5 確認的規則），給各個測試共用。

baseline、改良版、Golden Case 假資料都要通過同一套檢查（組長：baseline 與改良版使用相同格式）：
  1. 所有框都是原圖像素座標 [x0, y0, x1, y1]，左上到右下，不能超出圖片
  2. alarm_code 是 None 時，alarm_box 也要是 None；有警報碼就一定有 alarm_box
  3. 信心都在 0～1；field_confidence 有警報碼與每個讀值的信心
  4. text_blocks 每一筆都有 text、confidence、bbox；沒有文字時是 []
  5. screen_region 是 None，或 4 個 [x, y] 整數點，每個點都在圖片裡（TODO.md 第 5 步）
  6. 文字欄位（組長 10/10 第 E 點、10/11 定案）：
     - normalized_text 只是 recognized_text 轉大寫、空白合併
     - text_blocks 跟 recognized_text 一致：每一行的 text 用換行接起來就是 recognized_text
     - tesseract_text 是字串或 None；text_source 是 None 或固定 5 個 key 的物件；沒有文字時 text_source 是 None
     - text_rereads 每筆欄位齊全、框在圖片裡；adopted 的字在 recognized_text 同一個位置就是候選字，
       沒採用的字就是主引擎原字（不能被偷改）
"""

from typing import Any

from app.modules.evidence_ocr.parsing import normalize_text

# 契約第 4.2 節加上 10/5 新增的 alarm_box、text_blocks，10/11 新增的 recognized_text、tesseract_text、
# text_source、text_rereads，以及第 6 步（組長 10/10）新增的 screen_source
OCR_FIELDS = {"evidence_id", "sha256", "quality_status", "quality_issues", "screen_region", "screen_source", "raw_text",
              "recognized_text", "normalized_text", "tesseract_text", "text_source", "text_rereads",
              "alarm_code", "alarm_box", "readings", "text_blocks", "field_confidence", "review_status"}
# text_source 的 key（docs/02 第 4.2 節）
TEXT_SOURCE_KEYS = {"engine", "engine_mode", "preprocess", "reread", "composer"}
# text_rereads 每一筆的 key（組長 10/11：原字、候選字、信心、原圖 bbox、方法與版本、對應文字位置、是否採用）
TEXT_REREAD_KEYS = {"field", "engine_text", "engine_confidence", "candidate_text", "confidence", "bbox", "method",
                    "position", "adopted"}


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

    # 規則 6：文字欄位
    assert_text_fields(data, width, height)


def assert_text_fields(data: dict[str, Any], width: int, height: int) -> None:
    """規則 6：raw_text、recognized_text、normalized_text、text_blocks、tesseract_text、text_source、text_rereads 互相一致。"""
    for key in ("raw_text", "recognized_text", "normalized_text"):
        assert isinstance(data[key], str), f"{key} 要是字串：{data[key]!r}"
    assert data["normalized_text"] == normalize_text(data["recognized_text"]), "normalized_text 只能是 recognized_text 正規化"
    lines = [block["text"] for block in data["text_blocks"]]
    assert "\n".join(lines) == data["recognized_text"], "text_blocks 要跟 recognized_text 一致（同樣的行、同樣的字）"
    assert data["tesseract_text"] is None or isinstance(data["tesseract_text"], str)

    source = data["text_source"]
    if source is None:
        assert data["recognized_text"] == "" and data["text_rereads"] == [], "沒有 text_source 就不能有文字"
    else:
        assert isinstance(source, dict) and set(source) == TEXT_SOURCE_KEYS, f"text_source 的 key 不對：{source}"
        assert isinstance(source["engine"], str) and source["engine"], "text_source.engine 要寫引擎版本"
        assert (source["reread"] is None) == (data["text_rereads"] == []), "有重辨識紀錄才寫重辨識方法"

    assert isinstance(data["text_rereads"], list)
    words = [line.split(" ") for line in lines]
    for item in data["text_rereads"]:
        assert set(item) == TEXT_REREAD_KEYS, f"text_rereads 的 key 不對：{item}"
        assert_box(item["bbox"], width, height, f"重辨識的字「{item['engine_text']}」")
        assert_confidence(item["confidence"], f"重辨識 {item['field']}")
        assert_confidence(item["engine_confidence"], f"主引擎 {item['field']}")
        assert item["method"] == source["reread"], "每筆的方法要跟 text_source.reread 一樣"
        assert isinstance(item["adopted"], bool)
        line, word = item["position"]["line"], item["position"]["word"]
        shown = words[line][word]
        if item["adopted"]:
            assert item["candidate_text"] is not None and shown == item["candidate_text"], (
                f"採用的候選字要出現在 recognized_text 同一個位置：{item}")
        else:
            assert shown == item["engine_text"], f"沒採用的字要保留主引擎原字：{item}"

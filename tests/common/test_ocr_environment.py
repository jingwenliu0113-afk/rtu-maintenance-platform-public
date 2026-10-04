"""確認 OCR 環境真的能讀 JPEG、PNG、WebP 並呼叫本機 Tesseract。

只測安裝是否完整，不代表 M2 pipeline 完成或通過正式資料集評分。
GitHub CI 設 REQUIRE_TESSERACT=1：引擎缺失不能跳過；其他組員尚未裝引擎時可跳過。
"""

import os
import shutil

import cv2
import numpy as np
import pytest
import pytesseract


@pytest.fixture(scope="module")
def ocr_engine():
    if not shutil.which("tesseract"):
        message = "找不到 Tesseract：照 README 安裝 5.x 引擎，加入 PATH，並重新開啟終端機。"
        if os.environ.get("REQUIRE_TESSERACT") == "1":
            pytest.fail(message)
        pytest.skip(message)
    version = pytesseract.get_tesseract_version()
    assert version.major == 5, f"本專案使用 Tesseract 5.x，實際版本是 {version}"
    assert "eng" in pytesseract.get_languages(), "缺英文 eng 語言檔：照 README 補裝。"
    return pytesseract


@pytest.mark.parametrize("extension", [".png", ".jpg", ".webp"])
def test_required_image_formats_can_reach_local_ocr(extension, ocr_engine, tmp_path):
    # 自製可讀樣本；不讀取 holdout，不涉及調整 M2 的規則或門檻。
    sample = np.full((140, 940, 3), 255, dtype=np.uint8)
    cv2.putText(sample, "ALARM E23 SAT 18.4 C", (25, 95),
                cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 3, cv2.LINE_AA)
    encoded_ok, encoded = cv2.imencode(extension, sample)
    assert encoded_ok, f"OpenCV 無法產生 {extension}"
    path = tmp_path / f"設備畫面{extension}"
    path.write_bytes(encoded.tobytes())
    # 從 bytes 解碼，避免 Windows 上 OpenCV 對中文檔案路徑的相容問題。
    decoded = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape == sample.shape
    rgb = cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)
    result = ocr_engine.image_to_data(rgb, lang="eng", config="--psm 6", timeout=10,
                                     output_type=ocr_engine.Output.DICT)
    matches = [float(confidence) for text, confidence in zip(result["text"], result["conf"])
               if text.strip() == "E23"]
    assert matches and max(matches) > 0, f"{extension} 的本機 OCR 沒讀出 E23：{result['text']}"

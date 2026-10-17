"""
Paddle 讀字器啟動暖機（組長 10/16：辨識用、整張照片找框用的兩個讀字器都要真的暖機，分開記冷啟動和暖機後速度）。
10/15 Mac 實測用空白圖暖機，被品質檢查先擋下、沒跑到 Paddle，第一張真照片因此 37.6 秒；
所以暖機直接呼叫兩個讀字器（不經過品質檢查），而且要確認真的讀到字，才算暖機成功。
不需要裝 Paddle：Paddle 換成假的；真的 Paddle 那一項只在裝了 Paddle 的伺服器環境、設 RTU_PADDLE_LIVE_TEST=1 才跑。

    pytest app/modules/evidence_ocr/tests/test_paddle_warmup.py -q
"""

import os
import sys
import types

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.modules.evidence_ocr import improved, paddle_engine


class WarmFakePaddle:
    """假的 PaddleOCR：記下被讀了幾次；texts 決定讀到什麼字（空的＝什麼都沒讀到）。"""
    created: list["WarmFakePaddle"] = []
    texts = ["SAT 12.4 C"]

    def __init__(self, **settings):
        WarmFakePaddle.created.append(self)
        self.calls = 0

    def predict(self, image, return_word_box=False):
        self.calls += 1
        texts = WarmFakePaddle.texts
        result = {"rec_texts": texts, "rec_scores": [0.95] * len(texts),
                  "rec_boxes": np.array([[10, 10, 200, 50]] * len(texts)).reshape(-1, 4)}
        if return_word_box:
            result["text_word"] = [["SAT", " ", "12.4", " ", "C"]] * len(texts)
            result["text_word_boxes"] = [np.array([[10, 10, 60, 50], [60, 10, 70, 50], [70, 10, 150, 50],
                                                   [150, 10, 160, 50], [160, 10, 200, 50]])] * len(texts)
        return [result]


@pytest.fixture
def fresh_readers(monkeypatch):
    """每個測試都從「兩個讀字器都還沒建立、還沒暖機」開始。"""
    monkeypatch.setattr(paddle_engine, "_READERS", {})
    monkeypatch.setattr(paddle_engine, "_WARMUP", None)
    WarmFakePaddle.created = []
    WarmFakePaddle.texts = ["SAT 12.4 C"]
    monkeypatch.setattr(paddle_engine, "_create_paddle", lambda **settings: WarmFakePaddle(**settings))


def test_warm_up_runs_both_readers_cold_then_warm(fresh_readers):
    """兩個讀字器各讀兩次：第一次（冷啟動，含載入模型）和第二次（暖機後）的秒數分開記。"""
    status = paddle_engine.warm_up()
    assert status["status"] == "ok"
    assert set(status["readers"]) == {"default", "whole"}
    for name in ("default", "whole"):
        reader = status["readers"][name]
        assert reader["cold_seconds"] >= 0 and reader["warm_seconds"] >= 0
        assert reader["words"] > 0
    assert status["engine_version"] == paddle_engine.configured_version()
    # 暖機的就是改良版之後辨識會用的那兩個讀字器：模型已經載入，之後不會再建一次
    assert len(WarmFakePaddle.created) == 2
    assert [paddle.calls for paddle in WarmFakePaddle.created] == [2, 2]
    assert paddle_engine.default_reader().paddle is WarmFakePaddle.created[0]
    assert paddle_engine.whole_photo_reader().paddle is WarmFakePaddle.created[1]
    assert paddle_engine.warmup_status() == status


def test_warm_up_that_reads_nothing_is_not_counted_as_warm(fresh_readers):
    """讀不到任何字：模型可能只跑了找字、沒跑到認字，不能算暖機成功。"""
    WarmFakePaddle.texts = []
    status = paddle_engine.warm_up()
    assert status["status"] == "no_text"
    assert status["readers"]["default"]["words"] == 0


def test_warm_up_failure_is_reported_not_raised(monkeypatch, fresh_readers):
    """Paddle 建不起來（沒裝、模型壞了）：伺服器照樣啟動，狀態寫 failed 和錯誤；之後的照片由改良版退回 Tesseract。"""
    def broken(**settings):
        raise RuntimeError("model files missing")

    monkeypatch.setattr(paddle_engine, "_create_paddle", broken)
    status = paddle_engine.warm_up()
    assert status["status"] == "failed"
    assert "model files missing" in status["error"]
    assert paddle_engine.warmup_status() == status


def test_server_start_warms_up_by_default_not_in_tesseract_mode(monkeypatch, fresh_readers):
    """預設（沒設 RTU_OCR_ENGINE）是 Paddle：伺服器啟動時暖機一次，健康檢查看得到引擎和暖機結果；明確設 tesseract 不暖機。"""
    from app.main import app

    calls = []
    real_warm_up = paddle_engine.warm_up
    monkeypatch.setattr(paddle_engine, "warm_up", lambda: calls.append(1) or real_warm_up())

    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "tesseract")
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json()["data"]["ocr"] == {"engine": "tesseract"}
    assert calls == []

    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    with TestClient(app) as client:
        ocr = client.get("/api/v1/health").json()["data"]["ocr"]
    assert calls == [1]
    assert ocr["engine"] == "paddle"
    assert ocr["warmup"]["status"] == "ok"
    assert set(ocr["warmup"]["readers"]) == {"default", "whole"}


# ---------- 組長 #104 複查：版本偵測、暖機準備出錯也不能讓網站起不來 ----------

class BrokenPaddleModule(types.ModuleType):
    """裝壞的 paddleocr：import 拿得到，但讀任何屬性（例如 __version__）就丟錯（不是 ImportError）。"""

    def __getattr__(self, name):
        raise RuntimeError("paddleocr 依賴壞了")


def test_version_detection_error_is_a_failed_warm_up_not_a_crash(monkeypatch, fresh_readers):
    """configured_version() 丟錯：暖機記 failed 和原因，不往外丟。"""
    def broken():
        raise RuntimeError("版本偵測壞了")

    monkeypatch.setattr(paddle_engine, "configured_version", broken)
    status = paddle_engine.warm_up()
    assert status["status"] == "failed"
    assert "版本偵測壞了" in status["error"]
    assert paddle_engine.warmup_status() == status


def test_warm_up_preparation_error_is_a_failed_warm_up(monkeypatch, fresh_readers):
    """暖機圖產生失敗（暖機準備出錯）也一樣記 failed。"""
    def broken():
        raise MemoryError("沒有記憶體")

    monkeypatch.setattr(paddle_engine, "_warmup_image", broken)
    status = paddle_engine.warm_up()
    assert status["status"] == "failed" and "MemoryError" in status["error"]


def test_paddleocr_that_breaks_on_import_gives_an_unknown_version(monkeypatch):
    """paddleocr 裝壞了（讀版本就丟非 ImportError 的錯）：版本寫 paddleocr-unknown，不丟錯。"""
    monkeypatch.setitem(sys.modules, "paddleocr", BrokenPaddleModule("paddleocr"))
    assert paddle_engine.paddle_version() == "paddleocr-unknown"
    assert paddle_engine.configured_version().startswith("paddleocr-unknown+")


def test_server_starts_and_reports_failed_when_paddle_is_broken(monkeypatch, fresh_readers):
    """RTU_OCR_ENGINE=paddle、paddleocr 裝壞了：網站照樣啟動，健康檢查看得到暖機 failed。"""
    from app.main import app

    monkeypatch.setitem(sys.modules, "paddleocr", BrokenPaddleModule("paddleocr"))

    def broken_create(**settings):
        import paddleocr
        return paddleocr.PaddleOCR(**settings)

    monkeypatch.setattr(paddle_engine, "_create_paddle", broken_create)
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "paddle")
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["data"]["ocr"]["warmup"]["status"] == "failed"


def test_photo_still_falls_back_to_tesseract_when_paddle_is_broken(monkeypatch, fresh_readers):
    """同樣裝壞的 paddleocr：照片辨識整張改走 Tesseract（+fallback），退回原因裡的版本是 paddleocr-unknown。"""
    from app.modules.evidence_ocr.tests.m2_images import panel_photo
    from app.modules.evidence_ocr.tests.test_improved import fake_ocr

    monkeypatch.setitem(sys.modules, "paddleocr", BrokenPaddleModule("paddleocr"))

    def broken_create(**settings):
        import paddleocr
        return paddleocr.PaddleOCR(**settings)

    monkeypatch.setattr(paddle_engine, "_create_paddle", broken_create)
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "paddle")
    tesseract = fake_ocr()
    monkeypatch.setattr(improved, "_default_ocr", tesseract)
    result = improved.run_improved(panel_photo()[0], evidence_id="e-1", sha256="abc")
    assert tesseract.calls
    assert "+fallback+" in result.model_version
    assert result.details["engine_fallback"]["from"].startswith("paddleocr-unknown+")
    assert "依賴壞了" in result.details["engine_fallback"]["error"]


def broken_paddle(monkeypatch):
    """裝壞的 paddleocr（讀任何屬性都丟錯）＋建讀字器時真的去用它。"""
    monkeypatch.setitem(sys.modules, "paddleocr", BrokenPaddleModule("paddleocr"))

    def broken_create(**settings):
        import paddleocr
        return paddleocr.PaddleOCR(**settings)

    monkeypatch.setattr(paddle_engine, "_create_paddle", broken_create)


def test_default_engine_degrades_to_tesseract_when_paddle_is_broken(monkeypatch, fresh_readers):
    """
    預設 Paddle、Paddle 裝壞了（組長 10/17：Tesseract 保留作故障備援）：網站照樣啟動，健康檢查寫 engine=paddle、暖機 failed 和原因；
    照片整張改走 Tesseract，版本加 +fallback，engine_fallback 記原本要用的 Paddle 版本和錯誤。
    """
    from app.main import app
    from app.modules.evidence_ocr.tests.m2_images import panel_photo
    from app.modules.evidence_ocr.tests.test_improved import fake_ocr

    broken_paddle(monkeypatch)
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)
    with TestClient(app) as client:
        ocr = client.get("/api/v1/health").json()["data"]["ocr"]
    assert ocr["engine"] == "paddle" and ocr["warmup"]["status"] == "failed" and "依賴壞了" in ocr["warmup"]["error"]
    tesseract = fake_ocr()
    monkeypatch.setattr(improved, "_default_ocr", tesseract)
    result = improved.run_improved(panel_photo()[0], evidence_id="e-1", sha256="abc")
    assert tesseract.calls and "+fallback+" in result.model_version and "+thr-v5" in result.model_version
    assert result.details["engine_fallback"]["from"].startswith("paddleocr-unknown+")
    assert "依賴壞了" in result.details["engine_fallback"]["error"]


def test_explicit_tesseract_never_touches_paddle(monkeypatch, fresh_readers):
    """明確設 tesseract：不暖機、不建 Paddle 讀字器，就算 Paddle 裝壞了也一樣；版本沒有 +fallback、沒有 engine_fallback。"""
    from app.main import app
    from app.modules.evidence_ocr.tests.m2_images import panel_photo
    from app.modules.evidence_ocr.tests.test_improved import fake_ocr

    broken_paddle(monkeypatch)
    monkeypatch.setattr(paddle_engine, "default_reader", lambda: pytest.fail("Tesseract 模式不應該用到 Paddle"))
    monkeypatch.setenv(improved.OCR_ENGINE_ENV, "tesseract")
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json()["data"]["ocr"] == {"engine": "tesseract"}
    tesseract = fake_ocr()
    monkeypatch.setattr(improved, "_default_ocr", tesseract)
    result = improved.run_improved(panel_photo()[0], evidence_id="e-1", sha256="abc")
    assert tesseract.calls and "+fallback" not in result.model_version and "engine_fallback" not in result.details
    assert "tesseract" in result.model_version and result.model_version.endswith("+thr-v5")


@pytest.mark.skipif(not os.environ.get("RTU_PADDLE_LIVE_TEST"),
                    reason="要用真的 Paddle：在 Paddle 伺服器環境設 RTU_PADDLE_LIVE_TEST=1")
def test_live_warm_up_really_reads_text(monkeypatch):
    """真的 Paddle：暖機圖兩個讀字器都要讀到字（證明找字＋認字兩個模型都跑過），暖機後比冷啟動快。"""
    monkeypatch.setattr(paddle_engine, "_READERS", {})
    status = paddle_engine.warm_up()
    assert status["status"] == "ok", status
    for reader in status["readers"].values():
        assert reader["words"] >= 3
        assert reader["warm_seconds"] < reader["cold_seconds"]


def test_reader_reads_one_image_at_a_time(monkeypatch, fresh_readers):
    """
    網站同時收到好幾張照片（FastAPI 多個執行緒）：同一個讀字器不能讓 Paddle 同時讀兩張圖。
    10/16 實測真的 Paddle 共用時會丟 IndexError、或悄悄讀出不一樣的字；這裡用假的 Paddle 記錄有沒有重疊。
    """
    import threading
    import time as clock
    from concurrent.futures import ThreadPoolExecutor

    state = {"inside": 0, "overlap": False}
    guard = threading.Lock()
    original_predict = WarmFakePaddle.predict

    def slow_predict(self, image, return_word_box=False):
        with guard:
            state["inside"] += 1
            state["overlap"] |= state["inside"] > 1
        clock.sleep(0.01)
        try:
            return original_predict(self, image, return_word_box)
        finally:
            with guard:
                state["inside"] -= 1

    monkeypatch.setattr(WarmFakePaddle, "predict", slow_predict)
    reader = paddle_engine.default_reader()
    image = np.zeros((40, 100, 3), np.uint8)
    with ThreadPoolExecutor(4) as pool:
        outputs = list(pool.map(lambda _: reader(image), range(12)))
    assert not state["overlap"]
    assert len(WarmFakePaddle.created) == 1                  # 同時進來也只建立一份 PaddleOCR
    assert all(output.raw_text == outputs[0].raw_text for output in outputs)

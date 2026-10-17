"""
M2 PaddleOCR 產品流程實測（組長 10/16：以 Paddle 為目標；10/17 定案預設 Paddle、Tesseract 保留作故障備援）

真的 PaddleOCR、真的 API（M1 報修 → M2 照片 → M5 建議／草稿／核准）、測試資料庫；只用開發／展示素材：
development 手機照與模糊負例、補拍的輕微晃動照（data_factory/regression/m2_false_reject），不碰 validation、holdout。

- 不設 RTU_OCR_ENGINE（走預設）：伺服器啟動時 Paddle 兩個讀字器暖機成功，健康檢查寫 engine=paddle
- Golden Case 面板圖（固定素材）：預設 Paddle 辨識 → 對照 Golden 預期覆核 → M5 草稿 → 核准
- 正常手機照：自動辨識（Paddle）→ 主管對照原圖覆核（跟標註一樣就確認，不一樣就修正）→ M5 引用覆核後的值 → 草稿 → 核准
- 輕微晃動（補拍）：照樣判可讀
- 模糊：要求重拍，不輸出警報碼和讀值
- 人工框選：自動辨識後，用標註的螢幕四個角重新辨識（screen-manual），兩次都留紀錄
- 故障退回：Paddle 建不起來（辨識模型資料夾不存在）時，整張照片改走 Tesseract（引擎版本加 +fallback），流程照樣走到 M5

這是「流程能不能走通」的實測，不是準確率評分（準確率看 M2 的評估；正式成績另外用新的獨立照片驗收）。
每張照片的結果、秒數寫進 RTU_PADDLE_FLOW_EVIDENCE 指定的檔案（有設才寫），當作證據保存。

只在裝了 Paddle 的伺服器環境（requirements-paddle-server.txt）、設 RTU_PADDLE_LIVE_TEST=1 才跑；需要資料庫在跑（_test）。
    RTU_PADDLE_LIVE_TEST=1 ../paddle-server-env/bin/python -m pytest tests/e2e/test_paddle_product_flow.py -q
"""

import json
import os
import time
from pathlib import Path

import pytest

from app.common import audit, db
from app.modules.evidence_ocr import evidence_store, improved, paddle_engine
from tests.e2e.test_golden_case_flow import draft_from, golden_intake, key, login, new_suggestion, act, versions

pytestmark = pytest.mark.skipif(not os.environ.get("RTU_PADDLE_LIVE_TEST"),
                                reason="要用真的 Paddle：在 Paddle 伺服器環境設 RTU_PADDLE_LIVE_TEST=1")

ROOT = Path(__file__).resolve().parents[2]
RELEASE = ROOT / "data_factory/releases/draft-v001/m2"
REGRESSION = ROOT / "data_factory/regression/m2_false_reject"
UNITS = {"SAT": "C", "RAT": "C", "OAD": "%"}
EVIDENCE: list[dict] = []


def label(image_id):
    """development 或補拍照片的標註（只讀 development 和補拍，validation、holdout 一律不讀）。"""
    for folder in (RELEASE, REGRESSION):
        for line in (folder / "labels.jsonl").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["image_id"] == image_id:
                assert row.get("split", "development") == "development", image_id
                return folder, row
    raise KeyError(image_id)


def truth(row):
    """標註的警報碼和讀值，兩種標註檔格式都轉成 (警報碼, [(名稱, 數值)])。"""
    answer = row.get("ground_truth") or row
    return answer.get("alarm_code"), sorted((item["name"], item["value"]) for item in answer.get("readings") or [])


@pytest.fixture(autouse=True)
def paddle_mode(use_test_database, monkeypatch, tmp_path):
    db.seed(use_test_database)
    monkeypatch.setattr(evidence_store, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.delenv(improved.OCR_ENGINE_ENV, raising=False)       # 走預設（10/17 定案：Paddle）


@pytest.fixture(scope="module", autouse=True)
def save_evidence():
    yield
    target = os.environ.get("RTU_PADDLE_FLOW_EVIDENCE")
    if target:
        Path(target).write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=1), encoding="utf-8")


def upload_and_read(reporter, case_id, image_id, **body):
    folder, row = label(image_id)
    image = folder / (row["file_path"])
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images", headers=key(),
                             files={"file": (image.name, image.read_bytes(), "image/jpeg")})
    assert uploaded.status_code == 201, uploaded.text
    evidence_id = uploaded.json()["data"]["evidence_id"]
    started = time.perf_counter()
    result = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key(), **({"json": body} if body else {}))
    seconds = round(time.perf_counter() - started, 3)
    assert result.status_code == 200, result.text
    return evidence_id, row, result.json(), seconds


def record(scenario, image_id, envelope, seconds, row, **extra):
    data = envelope["data"]
    EVIDENCE.append({
        "scenario": scenario, "image_id": image_id, "seconds": seconds, "model_version": envelope["model_version"],
        "quality_status": data["quality_status"], "quality_issues": data["quality_issues"],
        "screen_source": data.get("screen_source"), "alarm_code": data["alarm_code"],
        "readings": sorted((item["name"], item["value"]) for item in data["readings"]),
        "needs_human_review": envelope["needs_human_review"], "engine_fallback": (data.get("details") or {}).get("engine_fallback"),
        "label": {"quality_status": row.get("quality_status"), "alarm_code": truth(row)[0], "readings": truth(row)[1]}, **extra})


def review_against_label(supervisor, evidence_id, data, row):
    """主管對照原圖覆核：讀到的跟標註一樣就確認，不一樣就照標註修正。回傳 decision。"""
    alarm, readings = truth(row)
    got = (data["alarm_code"], sorted((item["name"], item["value"]) for item in data["readings"]))
    review = {"reviewer_id": "supervisor_a", "reason": "對照原圖確認", "decision": "confirm"}
    if got != (alarm, readings):
        review = {"reviewer_id": "supervisor_a", "reason": "對照原圖修正", "decision": "correct",
                  "corrections": {"alarm_code": alarm,
                                  "readings": [{"name": name, "value": value, "unit": UNITS[name]} for name, value in readings]}}
    reviewed = supervisor.patch(f"/api/v1/evidence/{evidence_id}/review", headers=key(), json=review)
    assert reviewed.status_code == 200, reviewed.text
    return review["decision"]


def through_m5(supervisor, case_id, intake_id, evidence_id, alarm):
    """M5 用覆核後的照片產生建議（規則版）→ 照建議建草稿 → 核准。"""
    from app.modules.work_order import upstream
    from app.modules.work_order.tests.conftest import m3_analysis, m4_answer

    photo = upstream.get("evidence", evidence_id, case_id)
    assert (photo["data"]["value_source"], photo["data"]["needs_human_review"]) == ("human_review", False)
    suggestion = new_suggestion(supervisor, case_id, {"intake_id": intake_id, "evidence_ids": [evidence_id],
                                                      "fault_analysis_id": m3_analysis(case_id),
                                                      "knowledge_answer_id": m4_answer(case_id)})
    if alarm:
        assert f"照片辨識：警報 {alarm}" in suggestion.json()["data"]["description"]
    assert versions(suggestion.json()["evidence"], "evidence") == [photo["version"]]
    draft = draft_from(supervisor, case_id, suggestion)
    assert draft.status_code == 201, draft.text
    approved = act(supervisor, draft.json()["data"], "approve", note="Paddle 流程實測：照片已主管覆核")
    assert approved.status_code == 200 and approved.json()["data"]["case_state"] == "APPROVED", approved.text
    events = audit.list_with_module(case_id)
    assert audit.verify_chain([event for _, event in events])
    return approved.json()["data"]["case_state"]


def test_default_server_start_warms_up_paddle():
    """不設引擎：伺服器啟動時暖機（真的 Paddle），健康檢查寫 engine=paddle、暖機 ok、兩個讀字器都讀到字。"""
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch_readers = dict(paddle_engine._READERS)
    try:
        paddle_engine._READERS.clear()
        started = time.perf_counter()
        with TestClient(app) as client:
            ocr = client.get("/api/v1/health").json()["data"]["ocr"]
        seconds = round(time.perf_counter() - started, 3)
    finally:
        paddle_engine._READERS.update(monkeypatch_readers)
    assert ocr["engine"] == "paddle" and ocr["warmup"]["status"] == "ok", ocr
    assert set(ocr["warmup"]["readers"]) == {"default", "whole"}
    EVIDENCE.append({"scenario": "預設引擎：伺服器啟動暖機與健康檢查", "seconds": seconds, "ocr": ocr})


def test_golden_panel_with_default_paddle_reaches_m5():
    """Golden Case 面板圖（固定素材）走預設 Paddle：警報、讀數連單位對照 Golden 預期覆核 → M5 → 核准。"""
    golden = json.loads((ROOT / "fixtures/golden_case_001/golden_case.json").read_text(encoding="utf-8"))
    expected = next(step for step in golden["steps"] if step["step"] == 3)["expected"]
    image = ROOT / "fixtures/golden_case_001" / next(step for step in golden["steps"] if step["step"] == 3)["input"]["image"]
    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id, intake_id = golden_intake(reporter)
    uploaded = reporter.post(f"/api/v1/cases/{case_id}/evidence/images", headers=key(),
                             files={"file": (image.name, image.read_bytes(), "image/png")}, data={"asset_id": expected["asset_id"]})
    assert uploaded.status_code == 201, uploaded.text
    evidence_id = uploaded.json()["data"]["evidence_id"]
    started = time.perf_counter()
    envelope = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key()).json()
    seconds = round(time.perf_counter() - started, 3)
    data = envelope["data"]
    assert "paddleocr" in envelope["model_version"] and "+fallback" not in envelope["model_version"]
    units = expected["reading_units"]
    want = (expected["alarm_code"], sorted((name, value, units[name]) for name, value in expected["readings"].items()))
    got = (data["alarm_code"], sorted((item["name"], item["value"], item.get("unit")) for item in data["readings"]))
    review = {"reviewer_id": "supervisor_a", "reason": "對照原圖確認", "decision": "confirm"} if got == want else {
        "reviewer_id": "supervisor_a", "reason": "對照原圖修正", "decision": "correct",
        "corrections": {"alarm_code": expected["alarm_code"],
                        "readings": [{"name": n, "value": v, "unit": units[n]} for n, v in expected["readings"].items()]}}
    reviewed = supervisor.patch(f"/api/v1/evidence/{evidence_id}/review", headers=key(), json=review)
    assert reviewed.status_code == 200, reviewed.text
    state = through_m5(supervisor, case_id, intake_id, evidence_id, expected["alarm_code"])
    EVIDENCE.append({"scenario": "Golden 面板圖（預設 Paddle）→ 覆核 → M5", "image": image.name, "seconds": seconds,
                     "model_version": envelope["model_version"], "processing_status": envelope["status"],
                     "quality_status": data["quality_status"], "alarm_code": data["alarm_code"], "readings": got[1],
                     "golden_expected": {"alarm_code": want[0], "readings": want[1]}, "review": review["decision"],
                     "case_state": state})


@pytest.mark.parametrize("image_id", ["M2-PHONE-006", "M2-PHONE-002"])
def test_normal_phone_photo_reaches_m5(image_id):
    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id, intake_id = golden_intake(reporter)
    evidence_id, row, envelope, seconds = upload_and_read(reporter, case_id, image_id)
    data = envelope["data"]
    assert "paddleocr" in envelope["model_version"] and "+fallback" not in envelope["model_version"]
    assert data["quality_status"] == "readable"
    decision = review_against_label(supervisor, evidence_id, data, row)
    state = through_m5(supervisor, case_id, intake_id, evidence_id, truth(row)[0])
    record("正常手機照 → 覆核 → M5", image_id, envelope, seconds, row, review=decision, case_state=state)


def test_mild_shake_photo_is_still_readable():
    reporter = login("reporter_a")
    case_id, _ = golden_intake(reporter)
    _, row, envelope, seconds = upload_and_read(reporter, case_id, "M2-REG-001")
    assert "paddleocr" in envelope["model_version"]
    assert envelope["data"]["quality_status"] == "readable"
    record("輕微晃動（補拍）", "M2-REG-001", envelope, seconds, row)


@pytest.mark.parametrize("image_id", ["M2-NEG-001", "M2-NEG-006", "M2-REG-009"])
def test_blurred_photo_asks_for_recapture(image_id):
    reporter = login("reporter_a")
    case_id, _ = golden_intake(reporter)
    _, row, envelope, seconds = upload_and_read(reporter, case_id, image_id)
    data = envelope["data"]
    assert data["quality_status"] == "needs_recapture"
    assert data["alarm_code"] is None and data["readings"] == []
    record("模糊 → 要求重拍", image_id, envelope, seconds, row)


def test_manual_screen_reread_then_review_reaches_m5():
    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id, intake_id = golden_intake(reporter)
    evidence_id, row, automatic, auto_seconds = upload_and_read(reporter, case_id, "M2-PHONE-004")
    record("人工框選前：自動辨識", "M2-PHONE-004", automatic, auto_seconds, row)
    corners = row["ground_truth"]["screen_region"]
    started = time.perf_counter()
    framed = reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=key(), json={"screen_region": corners})
    seconds = round(time.perf_counter() - started, 3)
    assert framed.status_code == 200, framed.text
    data = framed.json()["data"]
    assert data["screen_source"] == "manual" and "screen-manual" in framed.json()["model_version"]
    assert "paddleocr" in framed.json()["model_version"]
    with db.connect() as conn:   # 自動辨識那一次照樣留著
        assert conn.execute("SELECT count(*) FROM ocr_results WHERE evidence_id = %s", (evidence_id,)).fetchone()[0] == 2
    decision = review_against_label(supervisor, evidence_id, data, row)
    state = through_m5(supervisor, case_id, intake_id, evidence_id, truth(row)[0])
    record("人工框選 → 覆核 → M5", "M2-PHONE-004", framed.json(), seconds, row, review=decision, case_state=state)


def test_paddle_failure_falls_back_to_tesseract_and_reaches_m5(monkeypatch, tmp_path):
    """Paddle 建不起來（辨識模型資料夾不存在，真的 Paddle 錯誤）：整張改走 Tesseract，紀錄寫原因，流程照樣走完。"""
    monkeypatch.setattr(paddle_engine, "_READERS", {})
    monkeypatch.setenv(paddle_engine.REC_MODEL_DIR_ENV, str(tmp_path / "no-such-model"))
    reporter, supervisor = login("reporter_a"), login("supervisor_a")
    case_id, intake_id = golden_intake(reporter)
    evidence_id, row, envelope, seconds = upload_and_read(reporter, case_id, "M2-PHONE-006")
    data = envelope["data"]
    assert "+fallback" in envelope["model_version"] and "tesseract" in envelope["model_version"]
    with db.connect() as conn:   # 退回原因只存在辨識紀錄裡（不放進 API 回應）
        fallback = conn.execute("SELECT data->'run'->'details'->'engine_fallback' FROM ocr_results WHERE evidence_id = %s",
                                (evidence_id,)).fetchone()[0]
    assert fallback["from"].startswith("paddleocr") and fallback["error"]
    decision = review_against_label(supervisor, evidence_id, data, row)
    state = through_m5(supervisor, case_id, intake_id, evidence_id, truth(row)[0])
    record("Paddle 故障 → 退回 Tesseract → 覆核 → M5", "M2-PHONE-006", envelope, seconds, row, review=decision,
           case_state=state, engine_fallback_saved=fallback)

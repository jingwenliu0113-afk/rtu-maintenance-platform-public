"""
展示頁 /demo/fault-analysis（docs/03 第 7 節；共用版型與權限照 app/web/README.md）。

要登入、要讀資料庫的測試用主程式和真的 Demo 登入；本機沒啟動資料庫時會跳過。
"""

import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.common import db
from app.main import app
from app.modules.fault_analysis import service
from app.modules.fault_analysis.domain import KNOWN_LABELS
from app.modules.fault_analysis.model import MODEL_PATH

from .conftest import analysis_request, make_window, needs_model, new_case

SAMPLES_PATH = Path(__file__).resolve().parents[1] / "samples" / "demo_windows.json"
GOLDEN_DIR = Path(__file__).resolve().parents[4] / "fixtures" / "golden_case_001"


@pytest.fixture
def browser(use_test_database) -> TestClient:
    return TestClient(app)


def log_in(browser: TestClient, account_id: str) -> None:
    assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200


# ---------- 不需要資料庫 ----------

def test_page_is_not_in_openapi():
    assert not any(path.startswith("/demo") for path in app.openapi()["paths"])


def test_static_route_only_serves_listed_files():
    client = TestClient(app)
    assert client.get("/demo/fault-analysis/static/chart.umd.min.js").status_code == 200
    for name in ("../router.py", "router.py", "secret.txt", "bootstrap.min.css"):
        assert client.get(f"/demo/fault-analysis/static/{name}").status_code == 404
    assert client.get("/static/vendor/bootstrap/bootstrap.min.css").status_code == 200, "Bootstrap 用共用的那份"


def analyze_fixture(relative: str) -> dict:
    request = json.loads((GOLDEN_DIR / relative).read_text(encoding="utf-8"))
    return service.analyze("22222222-2222-4222-8222-222222222222", request["telemetry_dataset_id"],
                           request["telemetry_window_id"], request["observations"], request["source_evidence_ids"])


@pytest.mark.skipif(not MODEL_PATH.exists(), reason="沒有模型檔：凍結的 artifacts/rf_model.pkl 在 repo 裡（git pull 取得）；不要為了測試重新訓練，訓練會覆蓋凍結的模型檔")
def test_golden_case_step_4_gives_expected_label():
    """docs/06 第 9 節 Golden Case 步驟 4：固定感測片段必須輸出 oa_damper_stuck；反例必須標成低信心或 unknown。
    10/7 起正式判斷是規則版（信心 null），信心分數、判斷證據、類別比較看 AI 對照。"""
    golden = json.loads((GOLDEN_DIR / "golden_case.json").read_text(encoding="utf-8"))
    step = next(item for item in golden["steps"] if item["module"] == "M3")
    record = analyze_fixture(step["input"]["sensor_fragment"])
    assert record["label"] == step["expected"]["label"] == "oa_damper_stuck"
    assert record["method"] == "rule_based" and record["confidence"] is None
    assert record["status"] == "success" and record["low_confidence"] is False, "兩個方法都判風門卡住、AI 有把握"
    ai = record["ai_comparison"]
    assert ai["label"] == "oa_damper_stuck" and ai["confidence"] is not None          # 信心分數
    assert len([e for e in ai["evidence"] if e["type"] == "model_feature"]) >= 3       # 判斷的證據
    assert set(ai["class_probabilities"]) == set(KNOWN_LABELS) and len(ai["top2"]) == 2      # 跟其他類別的比較

    example = next(item for item in golden["counterexamples"] if item["kind"] == "unknown_or_low_confidence")
    record = analyze_fixture(example["input"]["sensor_fragment"])
    assert record["low_confidence"] is True and record["needs_human_review"] is True    # 「低信心或 unknown」
    assert record["label"] == "unknown" or any("請人工確認" in w for w in record["warnings"])


# ---------- 要登入、要資料庫 ----------

def test_page_without_permission_shows_only_the_shell():
    """沒登入也打得開（共用版型範例頁），但不讀資料庫、不顯示任何案件資料。"""
    html = TestClient(app).get("/demo/fault-analysis").text
    assert "請在上方切換成" in html
    assert "執行分析" not in html and "seriesChart" not in html and "samplesData" not in html


def test_reporter_and_technician_see_no_case_data(browser):
    for account in ("reporter_a", "technician_a"):
        log_in(browser, account)
        html = browser.get(f"/demo/fault-analysis?case_id={new_case()}").text
        assert "請在上方切換成" in html
        assert "四類機率" not in html and "recentCases" not in html


def test_supervisor_page_has_run_and_review_controls_without_cdn(browser):
    log_in(browser, "supervisor_a")
    case_id = new_case()
    created = browser.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window()))
    assert created.status_code == 201
    fault_analysis_id = created.json()["data"]["fault_analysis_id"]

    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={fault_analysis_id}").text
    for text in ("執行分析", "四類機率", "主要判斷依據", "不是故障的因果證明", "主管人工覆核", "稽核紀錄",
                 "送交 M4", "整合頁", "seriesChart", fault_analysis_id, 'class="api-form'):
        assert text in html, f"頁面缺少：{text}"
    assert "cdn." not in html and "https://" not in html, "只能載入 repo 裡的檔案（Mac 斷網展示）"
    assert "目前登入：主管 A" in html, "要套共用版型"


def test_m5_button_hands_over_case_and_fault_analysis_ids(browser):
    """docs/03 第 7 節：一鍵把 fault_analysis_id 交給模組 05（組長 10/6 審查 #35）。"""
    log_in(browser, "supervisor_a")
    case_id = new_case()
    created = browser.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window()))
    assert created.status_code == 201
    fault_analysis_id = created.json()["data"]["fault_analysis_id"]
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={fault_analysis_id}").text
    match = re.search(r'id="toM5Link"[^>]*href="([^"]+)"', html)
    assert match, "頁面缺少前往 M5 的按鈕"
    url = urlsplit(unescape(match.group(1)))
    assert url.path == "/demo/supervisor/work-orders"
    assert parse_qs(url.query) == {"case_id": [case_id], "fault_analysis_id": [fault_analysis_id]}


def test_auditor_sees_results_but_no_write_controls(browser):
    log_in(browser, "supervisor_a")
    case_id = new_case()
    fault_analysis_id = browser.post(f"/api/v1/cases/{case_id}/fault-analyses",
                                     json=analysis_request(make_window())).json()["data"]["fault_analysis_id"]
    log_in(browser, "auditor")
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={fault_analysis_id}").text
    assert "四類機率" in html
    for control in ('id="analyzeBtn"', 'class="api-form', 'id="toM4Btn"', 'id="sampleSelect"'):
        assert control not in html, f"稽核不應該看到：{control}"


def test_case_without_analysis_shows_message(browser):
    log_in(browser, "supervisor_a")
    html = browser.get(f"/demo/fault-analysis?case_id={new_case()}").text
    assert "還沒有故障分析" in html
    assert "找不到這筆故障分析" in browser.get("/demo/fault-analysis?fault_analysis_id=not-a-uuid").text


def test_sample_options_point_to_the_right_sample(browser):
    """選單每個選項的 value 必須對應到同一個範例（曾經因為用了分組內的序號而送錯資料）。"""
    if not SAMPLES_PATH.exists():
        pytest.skip("沒有範例檔")
    samples = json.loads(SAMPLES_PATH.read_text(encoding="utf-8"))
    log_in(browser, "supervisor_a")
    html = browser.get("/demo/fault-analysis").text
    options = re.findall(r'<option value="(\d+)" data-id="([^"]+)"', html)
    assert len(options) == len(samples)
    for value, sample_id in options:
        assert samples[int(value)]["sample_id"] == sample_id


@needs_model
def test_page_shows_degraded_judgement_without_cooling_data(browser):
    """整段沒有冷卻資料：頁面要講清楚 R2 未檢查、沒有 AI 對照，也不能引用不適用這條路的正式分數。"""
    log_in(browser, "supervisor_a")
    case_id = new_case()
    window = [{key: value for key, value in row.items() if key != "cooling_call"} for row in make_window()]
    created = browser.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(window))
    assert created.status_code == 201
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={created.json()['data']['fault_analysis_id']}").text
    for text in ("rule_based_degraded", "未檢查", "沒有經過正式測試", "AI 沒有跑"):
        assert text in html, f"頁面缺少：{text}"
    assert "macro-F1 0.423" not in html and "AI 前兩名" not in html


def test_page_shows_rule_judgement_and_ai_comparison(browser):
    """組長 10/7：正式判斷是規則版（信心不適用）；AI 對照照樣顯示四類機率、前兩名、判斷依據，並標明是 AI 對照。
    AI 的依據是校準前模型的特徵貢獻、AI 信心是校準後的機率（組長 10/5），在 AI 對照區寫清楚。"""
    log_in(browser, "supervisor_a")
    case_id = new_case()
    created = browser.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window()))
    assert created.status_code == 201
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={created.json()['data']['fault_analysis_id']}").text
    for text in ("正式判斷：規則版", "規則版沒有機率", "AI 對照（第二意見）", "AI 前兩名", "四類機率",
                 "正式判斷的依據（規則版）", "AI 對照的判斷依據",
                 "依據來自<strong>校準前</strong>的 Random Forest", "是<strong>校準後</strong>的機率", "貢獻加總也不等於信心"):
        assert text in html, f"頁面缺少：{text}"


@needs_model
def test_page_warns_when_the_second_opinion_disagrees_or_is_unsure(browser, monkeypatch):
    """兩個方法判斷不一樣或 AI 沒把握：頁面上方要看到「需人工確認」和原因。"""
    from app.modules.fault_analysis import model

    bundle = model.load_model()
    monkeypatch.setattr(bundle, "confidence_threshold", 1.01)          # AI 一定沒把握
    log_in(browser, "supervisor_a")
    case_id = new_case()
    created = browser.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window(damper=50.0)))
    assert created.status_code == 201
    body = created.json()
    assert body["data"]["low_confidence"] is True
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={body['data']['fault_analysis_id']}").text
    assert "需人工確認" in html or "需人工複核" in html
    for warning in body["warnings"]:
        assert warning in html, f"頁面缺少原因：{warning}"


# ---------- 用設備資料分析（組長 M3 計畫第 2、3 項） ----------

def test_only_supervisor_sees_the_telemetry_button(browser):
    log_in(browser, "supervisor_a")
    assert 'id="telemetryBtn"' in browser.get("/demo/fault-analysis").text
    log_in(browser, "auditor")
    assert 'id="telemetryBtn"' not in browser.get("/demo/fault-analysis").text


def test_analysis_page_is_unchanged_without_telemetry_source(browser):
    log_in(browser, "supervisor_a")
    created = browser.post(f"/api/v1/cases/{new_case()}/fault-analyses", json=analysis_request(make_window()))
    assert "telemetry_source" not in created.json()["data"]
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={created.json()['data']['fault_analysis_id']}").text
    assert "資料來源：匯入的設備資料" not in html


def test_page_explains_when_no_telemetry_was_found(browser):
    log_in(browser, "supervisor_a")
    created = browser.post(f"/api/v1/cases/{new_case()}/fault-analyses/from-telemetry")
    assert created.status_code == 201
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={created.json()['data']['fault_analysis_id']}").text
    assert "找不到感測資料" in html and "報修資料" in html
    assert "資料來源：匯入的設備資料" in html and "展示資料" not in html


def test_page_labels_demo_telemetry(browser):
    """展示用的模擬資料要標示清楚：結果頁一眼看得到。"""
    log_in(browser, "supervisor_a")
    case_id = new_case()
    incident = datetime(2026, 9, 21, 14, 0, tzinfo=timezone(timedelta(hours=8)))
    with db.connect() as conn:
        conn.execute("INSERT INTO sites (site_code, site_name) VALUES ('S', 'S')")
        conn.execute("INSERT INTO assets (site_code, asset_id) VALUES ('S', 'A')")
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 1, %s)",
                     (str(uuid4()), case_id, Jsonb({"site_code": "S", "asset_id": "A", "observed_at": incident.isoformat()})))
    rows = make_window()
    for index, row in enumerate(rows):
        row["timestamp"] = (incident - timedelta(minutes=120 - index)).isoformat()
    columns = list(rows[0])
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    imported = browser.post("/api/v1/telemetry-readings/import",
                            files={"file": ("r.csv", buffer.getvalue().encode(), "text/csv")},
                            data={"site_code": "S", "asset_id": "A", "telemetry_dataset_id": "demo", "is_demo": "true"})
    assert imported.status_code == 201, imported.text
    created = browser.post(f"/api/v1/cases/{case_id}/fault-analyses/from-telemetry")
    html = browser.get(f"/demo/fault-analysis?fault_analysis_id={created.json()['data']['fault_analysis_id']}").text
    assert "展示資料" in html and "不能當準確度" in html

"""
整段沒有冷卻資料時的降級判斷（組長 2026-11 計畫第 1 項）。

- 只判 R1、R3；R2 標「未檢查」；不能判正常；不跑隨機森林；不用常數補值；一律低信心、需要人工確認
- 只有「唯一的問題是 cooling_call 整段缺」才走降級；其餘品質問題照舊拒答
- 有冷卻資料（含部分缺值）時，原本的流程完全不變

這條路是看過正式測試（locked test）之後才加的，沒有經過正式測試（REPORT 第 8 節）。
"""

from pathlib import Path

import pytest

from app.modules.fault_analysis import baseline, service
from app.modules.fault_analysis.features import FEATURE_NAMES, compute_features
from app.modules.fault_analysis.model import ModelUnavailable
from app.modules.fault_analysis.quality import check_quality, degrade_for_missing_cooling
from app.modules.work_order import baseline as work_order_baseline

from .conftest import analysis_request, make_window, needs_model
from .test_failures import creation_event, post, trail

DEGRADED = "rule_based_degraded"
STUCK = "oa_damper_stuck"
ECON = "incorrect_economizer_setpoint"
BIAS = "supply_air_temperature_sensor_bias"
COOLING_FEATURES = ("cooling_ratio", "supply_minus_mixed_no_cooling_c")


def without_cooling(window: list[dict]) -> list[dict]:
    return [{k: v for k, v in row.items() if k != "cooling_call"} for row in window]


def moving_damper() -> list[dict]:
    """風門有動，R1 不成立；風門只有少數時間在最小開度，R3 也不成立。"""
    return make_window(damper=None)


def cold_window_damper_at_min() -> list[dict]:
    """外氣夠冷（低於 Economizer 切換點）但風門一直停在最小開度：R3 成立，而且看得出來。"""
    window = make_window(damper=10.0)
    for row in window:
        row["outdoor_air_temp_c"] = round(row["outdoor_air_temp_c"] - 12.0, 2)
        ra, oa = row["return_air_temp_c"], row["outdoor_air_temp_c"]
        row["mixed_air_temp_c"] = round(ra + 0.1 * (oa - ra), 2)
        row["supply_air_temp_c"] = round(row["mixed_air_temp_c"] - 6.0, 2)
    return window


def analyze(observations: list[dict]) -> dict:
    return service.analyze("case", "dataset", "window", observations, [])


@pytest.fixture
def no_forest(monkeypatch):
    """降級判斷絕對不能跑隨機森林：一呼叫就讓測試失敗。"""
    def fail(*args, **kwargs):
        raise AssertionError("降級判斷不應該載入模型")
    monkeypatch.setattr(service, "load_model", fail)


# ---------- 品質檢查 ----------

def test_only_missing_cooling_becomes_warning():
    report = degrade_for_missing_cooling(check_quality(without_cooling(make_window())))
    assert report.status == "warn" and report.passed and report.cooling_unavailable
    assert report.missing_ratio == 0.0   # 只算另外 6 欄，10% 上限照守
    assert [i["severity"] for i in report.issues if i.get("field") == "cooling_call"] == ["warn"]
    assert not any(i["code"] == "MISSING_FIELD" for i in report.issues)


def test_check_quality_itself_still_fails_on_missing_cooling():
    """check_quality 本身不改：缺欄照舊是 fail，降級是之後另外的一步。"""
    report = check_quality(without_cooling(make_window()))
    assert report.status == "fail"
    assert [i["code"] for i in report.issues if i["severity"] == "fail"] == ["MISSING_FIELD"]
    assert not report.cooling_unavailable


@pytest.mark.parametrize("window", [make_window(), make_window(damper=None)])
def test_report_with_cooling_is_returned_untouched(window):
    report = check_quality(window)
    assert degrade_for_missing_cooling(report) is report


@pytest.mark.parametrize("break_window, code", [
    (lambda w: w[:100], "WINDOW_TOO_SHORT"),
    (lambda w: w[::5], "SAMPLING_INTERVAL_TOO_LONG"),
    (lambda w: [{k: v for k, v in r.items() if k != "mixed_air_temp_c"} for r in w], "MISSING_FIELD"),
    (lambda w: [{**r, "timestamp": "2021-04-06T12:00:00"} for r in w], "INVALID_TIMESTAMP"),
])
def test_other_quality_failures_still_abstain(no_forest, break_window, code):
    record = analyze(without_cooling(break_window(make_window())))
    assert record["label"] == "unknown" and record["method"] == "none"
    assert record["data_quality"]["status"] == "fail"
    assert code in {i["code"] for i in record["data_quality"]["issues"]}


def test_other_fields_missing_over_limit_still_abstain(no_forest):
    """另外 6 欄合計缺值超過 10% 要照舊擋下，不能因為走降級就放寬（缺冷卻欄原本蓋掉這項檢查）。"""
    window = without_cooling(make_window())
    fields = ("outdoor_air_temp_c", "return_air_temp_c", "mixed_air_temp_c", "supply_air_temp_c",
              "oa_damper_command_pct")
    for index, name in enumerate(fields):
        for row in window[index * 18:(index + 1) * 18]:   # 每欄缺 15%，單欄 20% 的上限不會擋
            row[name] = None
    record = analyze(window)
    assert record["label"] == "unknown" and record["method"] == "none"
    assert "缺值比例過高" in record["abstention_reason"]


# ---------- 只判 R1、R3 ----------

def test_r1_hit_is_low_confidence_and_needs_review(no_forest):
    record = analyze(without_cooling(make_window(damper=50.0)))
    assert record["label"] == STUCK and record["method"] == DEGRADED
    assert record["baseline"]["rule"] == "R1"
    assert record["low_confidence"] is True and record["needs_human_review"] is True
    assert record["status"] == "partial" and record["confidence"] is None
    assert record["abstention_reason"] is None
    assert record["data_quality"]["status"] == "warn"


def test_r3_hit_is_low_confidence_and_warns_sensor_bias_not_excluded(no_forest):
    record = analyze(without_cooling(cold_window_damper_at_min()))
    assert record["label"] == ECON and record["method"] == DEGRADED
    assert record["baseline"]["rule"] == "R3"
    assert record["low_confidence"] is True and record["needs_human_review"] is True
    assert any("無法排除" in warning for warning in record["warnings"])


def test_r3_that_cannot_be_observed_still_abstains(no_forest):
    """外氣都高於切換點時 Economizer 看不出來：跟原流程一樣拒答，只是方法標成降級。"""
    record = analyze(without_cooling(make_window(damper=10.0)))
    assert record["baseline"]["rule"] == "R3"
    assert record["label"] == "unknown" and record["method"] == DEGRADED
    assert "無法區分" in record["abstention_reason"]


def test_nothing_found_is_unknown_never_normal(no_forest):
    record = analyze(without_cooling(moving_damper()))
    assert record["label"] == "unknown" and record["model_label"] == "unknown"
    assert record["method"] == DEGRADED and record["status"] == "needs_review"
    assert record["baseline"]["label"] == "unknown"
    assert "R2" in record["abstention_reason"] and "不能判定為正常" in record["abstention_reason"]


def test_window_that_would_be_r2_with_cooling_is_not_labelled_bias(no_forest):
    window = moving_damper()
    for row in window:
        row["supply_air_temp_c"] = round(row["supply_air_temp_c"] + 12.0, 2)
        row["cooling_call"] = 0
    assert baseline.classify(compute_features(check_quality(window).series, min_rows=114)).rule == "R2"
    record = analyze(without_cooling(window))
    assert record["label"] == "unknown" and record["baseline"]["rule"] == "none"


def test_r2_is_marked_not_checked():
    record = analyze(without_cooling(make_window()))
    assert record["baseline"]["rules_checked"] == ["R1", "R3"]
    assert record["baseline"]["rules_not_checked"] == ["R2"]
    assert not any(item.get("feature") == "supply_minus_mixed_no_cooling_c" for item in record["evidence"])
    trail_item = next(e for e in record["decision_trail"] if e["event"] == "degraded_no_cooling")
    assert trail_item["rules_not_checked"] == ["R2"]


def test_classify_without_cooling_does_not_read_cooling_features():
    features = compute_features(check_quality(without_cooling(make_window())).series, min_rows=114)
    for name in COOLING_FEATURES:
        del features[name]
    assert baseline.classify_without_cooling(features).label == STUCK


# ---------- 不跑隨機森林、不用常數補值 ----------

def test_no_random_forest_output(no_forest):
    record = analyze(without_cooling(make_window()))
    assert record["ai_comparison"] is None and record["class_probabilities"] is None
    assert record["fallback_used"] is True
    assert {item.get("source") for item in record["evidence"]} <= {"rule_baseline", None}


def test_no_constant_is_filled_in():
    window = without_cooling(make_window())
    record = analyze(window)
    assert record["observations"] == window
    assert all("cooling_call" not in row for row in record["observations"])
    for name in COOLING_FEATURES:
        assert record["features"][name] is None
    assert set(record["features"]) == set(FEATURE_NAMES)


def test_rule_file_unavailable_stops_judgement(monkeypatch, tmp_path, no_forest):
    monkeypatch.setenv("M3_RULES_PATH", str(tmp_path / "missing.json"))
    record = analyze(without_cooling(make_window()))
    assert record["label"] == "unknown" and record["method"] == "none"
    assert record["model_version"] == "unavailable"


def test_fan_off_without_cooling_still_abstains(no_forest):
    window = without_cooling(make_window())
    for row in window:
        row["fan_status"] = 0
    record = analyze(window)
    assert record["label"] == "unknown" and record["method"] == "none"
    assert "未運轉" in record["abstention_reason"]


# ---------- 有冷卻資料時原流程不變 ----------

@needs_model
@pytest.mark.parametrize("window", [make_window(), make_window(damper=None), cold_window_damper_at_min()])
def test_with_cooling_path_is_untouched(monkeypatch, window):
    def fail(*args, **kwargs):
        raise AssertionError("有冷卻資料時不應該走降級判斷")
    monkeypatch.setattr(service.baseline, "classify_without_cooling", fail)
    record = analyze(window)
    assert record["method"] == "rule_based"
    assert set(record["baseline"]) == {"label", "rule", "version"}
    assert record["ai_comparison"] is not None and record["fallback_used"] is False
    assert None not in record["features"].values()


@needs_model
def test_partly_missing_cooling_stays_on_original_path(monkeypatch):
    """部分缺值不算「整段都沒有」：照原流程，AI 也照跑。"""
    window = make_window()
    for row in window[:6]:
        row["cooling_call"] = None
    record = analyze(window)
    assert record["method"] == "rule_based" and record["ai_comparison"] is not None


def test_mostly_missing_cooling_still_fails_quality(no_forest):
    window = make_window()
    for row in window[:60]:
        row["cooling_call"] = None
    record = analyze(window)
    assert record["label"] == "unknown" and record["method"] == "none"
    assert "FIELD_MISSING_RATIO_HIGH" in {i["code"] for i in record["data_quality"]["issues"]}


@needs_model
def test_all_zero_cooling_is_real_data_not_missing():
    window = make_window()
    for row in window:
        row["cooling_call"] = 0
    assert analyze(window)["method"] == "rule_based"


@needs_model
def test_model_failure_with_cooling_is_still_plain_fallback(monkeypatch, tmp_path):
    """模型壞掉的 fallback 跟降級是兩條路，不能混在一起。"""
    def broken(path):
        raise ModelUnavailable("模型壞了")
    monkeypatch.setattr(service, "load_model", broken)
    record = analyze(make_window())
    assert record["method"] == "fallback_rule_based"
    assert set(record["baseline"]) == {"label", "rule", "version"}


# ---------- 回應、稽核、頁面、M5 ----------

def test_envelope_shows_degraded_result():
    record = analyze(without_cooling(make_window()))
    envelope = service.to_envelope(record, [])
    assert envelope.status == "partial" and envelope.confidence is None and envelope.needs_human_review
    assert envelope.data["method"] == DEGRADED and envelope.data["ai_comparison"] is None
    assert envelope.data["features"]["cooling_ratio"] is None


def test_api_records_degraded_judgement_in_audit(client, case_id):
    body = post(client, case_id, without_cooling(make_window()))
    assert body["data"]["method"] == DEGRADED and body["data"]["label"] == STUCK
    assert "degraded_no_cooling" in trail(case_id, body)
    event = creation_event(case_id, body["data"]["fault_analysis_id"])
    assert event["method"] == DEGRADED and event["fallback_used"] is True

    latest = client.get(f"/api/v1/cases/{case_id}/fault-analyses/latest")
    assert latest.status_code == 200
    assert latest.json()["data"]["baseline"]["rules_not_checked"] == ["R2"]


def test_api_unknown_when_nothing_found(client, case_id):
    body = post(client, case_id, without_cooling(moving_damper()))
    assert body["status"] == "needs_review" and body["data"]["label"] == "unknown"
    assert body["needs_human_review"] is True and body["data"]["low_confidence"] is True


def test_idempotent_replay_returns_first_result(client, case_id):
    url, payload = f"/api/v1/cases/{case_id}/fault-analyses", analysis_request(without_cooling(make_window()))
    headers = {"Idempotency-Key": "degraded-1"}
    first = client.post(url, json=payload, headers=headers)
    second = client.post(url, json=payload, headers=headers)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["data"]["fault_analysis_id"] == second.json()["data"]["fault_analysis_id"]


def test_template_says_r2_not_checked_and_does_not_quote_formal_score():
    template = (Path(service.__file__).parent / "templates" / "fault_analysis" / "index.html").read_text(encoding="utf-8")
    block = template.split('{% if data.method == "rule_based_degraded" %}')[1].split("{% endif %}")[0]
    assert "未檢查" in block and "沒有經過正式測試" in block and "0.423" not in block


def m5_view(record: dict) -> dict:
    intake = {"impact_level": "medium", "safety_concern": False, "symptom_summary": "空調不冷"}
    fault = {key: record[key] for key in ("label", "confidence", "low_confidence")}
    return work_order_baseline.suggest(intake, fault, {"answer_status": "insufficient_evidence"})


def test_m5_treats_degraded_hit_as_unconfirmed():
    view = m5_view(analyze(without_cooling(make_window())))
    assert "low_confidence" in view["warning_codes"]


def test_m5_gets_generic_work_order_for_degraded_unknown():
    view = m5_view(analyze(without_cooling(moving_damper())))
    assert "待確認" in view["suggested_title"]
    assert "fault_label" in view["fields_to_complete"]
    assert "low_confidence" in view["warning_codes"]

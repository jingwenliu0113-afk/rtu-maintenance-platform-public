"""
契約第 9 節的失敗處理：品質不良、低信心、模型不可用（以及規則版也不可用），
每一種都要在回應與共用稽核紀錄裡看得到，不能靜默切換。

需要資料庫（docker compose up -d --wait）；用的是 _test 資料庫。本機沒啟動會跳過。
"""

import json
from pathlib import Path

import pytest

from app.common import db

from .conftest import analysis_request, make_window, needs_model

QUALITY_CASES = (Path(__file__).resolve().parents[4] / "data_factory" / "releases" / "draft-v001" / "m3"
                 / "quality_cases.jsonl")


def post(client, case_id, observations):
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(observations))
    assert response.status_code == 201, response.text
    return response.json()


def creation_event(case_id: str, fault_analysis_id: str) -> dict:
    """共用稽核紀錄裡「建立分析」那一筆（完整內容）。"""
    with db.connect() as conn:
        return conn.execute(
            "SELECT data FROM audit_logs WHERE case_id = %s AND module = 'rtu_fault_analysis' "
            "AND action = 'fault_analysis_create' AND data->>'fault_analysis_id' = %s",
            (case_id, fault_analysis_id)).fetchone()[0]


def trail(case_id: str, body: dict) -> set[str]:
    event = creation_event(case_id, body["data"]["fault_analysis_id"])
    return {item["event"] for item in event["decision_trail"]}


def test_failure_1_missing_field_returns_unknown_with_reason(client, case_id):
    window = [{k: v for k, v in row.items() if k != "mixed_air_temp_c"} for row in make_window()]
    body = post(client, case_id, window)
    assert body["data"]["label"] == "unknown"
    assert body["data"]["data_quality"]["status"] == "fail"
    assert "混合空氣溫度" in body["data"]["abstention_reason"]
    assert body["data"]["class_probabilities"] is None and body["confidence"] is None
    assert "abstained" in trail(case_id, body)


def test_fan_off_returns_unknown(client, case_id):
    window = make_window()
    for row in window:
        row["fan_status"] = 0
    body = post(client, case_id, window)
    assert body["data"]["label"] == "unknown"
    assert "未運轉" in body["data"]["abstention_reason"]


def test_failure_3_model_unavailable_falls_back_to_rules_with_audit(client, case_id, monkeypatch, tmp_path):
    monkeypatch.setenv("M3_MODEL_PATH", str(tmp_path / "missing.pkl"))
    body = post(client, case_id, make_window(damper=50.0))
    data = body["data"]
    assert data["method"] == "fallback_rule_based"
    assert body["model_version"].startswith("rule-baseline")
    assert body["needs_human_review"] is True
    assert body["confidence"] is None, "規則版沒有機率，不可以虛構信心分數"
    assert any("規則版" in w for w in body["warnings"])
    event = creation_event(case_id, data["fault_analysis_id"])
    assert event["fallback_used"] is True, "fallback 必須寫進稽核紀錄"
    assert "model_fallback" in {item["event"] for item in event["decision_trail"]}
    assert len([e for e in body["evidence"] if e["type"] == "model_feature"]) >= 3
    assert data["explanation"]["explains"] == "rule_baseline", "退回規則版時，依據要標示是規則版的"


def test_corrupted_model_file_falls_back(client, case_id, monkeypatch, tmp_path):
    broken = tmp_path / "broken.pkl"
    broken.write_bytes(b"not a pickle")
    monkeypatch.setenv("M3_MODEL_PATH", str(broken))
    assert post(client, case_id, make_window())["data"]["method"] == "fallback_rule_based"


@needs_model
def test_failure_2_low_confidence_does_not_force_a_fault(client, case_id, monkeypatch):
    """把 AI 的門檻調到不可能達到：AI 一定沒把握 → 標成低信心、請人工確認，並附上 AI 的四類機率讓主管判斷。
    （10/7 起正式判斷是規則版：AI 沒把握時不硬選，用 low_confidence 與 warnings 提醒。）"""
    from app.modules.fault_analysis import model

    bundle = model.load_model()
    monkeypatch.setattr(bundle, "confidence_threshold", 1.01)
    body = post(client, case_id, make_window(damper=None))
    data = body["data"]
    assert data["low_confidence"] is True and body["needs_human_review"] is True
    assert body["status"] in ("partial", "needs_review")
    assert data["ai_comparison"]["abstained"] is True
    assert data["ai_comparison"]["class_probabilities"] is not None, "低信心時仍要顯示四類機率"
    assert data["label"] == "unknown" or any("AI 沒把握" in w for w in body["warnings"])
    assert {"second_opinion_flag", "abstained"} & trail(case_id, body)


@pytest.mark.skipif(not QUALITY_CASES.exists(), reason="還沒產生 quality_cases.jsonl")
def test_quality_cases_block_rate_at_least_80_percent(client, case_id):
    """契約第 8 節：12 個以上資料品質／拒答案例，正確阻擋率 ≥ 80%。"""
    cases = [json.loads(line) for line in QUALITY_CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(cases) >= 12
    blocked = sum(post(client, case_id, case["observations"])["data"]["label"] == "unknown" for case in cases)
    assert blocked / len(cases) >= 0.8, f"只擋下 {blocked}/{len(cases)}"


def test_model_and_rules_both_unavailable_stops_automatic_judgement(client, case_id, monkeypatch, tmp_path):
    """docs/03 第 9 節：規則版也無法處理時停止自動判斷，並留紀錄。"""
    monkeypatch.setenv("M3_MODEL_PATH", str(tmp_path / "missing.pkl"))
    monkeypatch.setenv("M3_RULES_PATH", str(tmp_path / "missing.json"))
    body = post(client, case_id, make_window())
    assert body["data"]["label"] == "unknown"
    assert body["data"]["method"] == "none"
    assert "停止自動判斷" in body["data"]["abstention_reason"]
    assert body["confidence"] is None and body["needs_human_review"] is True
    assert {"baseline_unavailable", "automatic_judgement_stopped"} <= trail(case_id, body)


@needs_model
def test_rules_broken_stops_formal_judgement_but_shows_ai(client, case_id, monkeypatch, tmp_path):
    """規則版（10/7 起的正式判斷）壞掉時：停止正式判斷、回 unknown，不讓 test 上輸給規則版的 AI 頂上；
    AI 對照照樣算、照樣顯示，只供參考（要確認真的用了模型，沒有模型檔時不能也通過）。"""
    monkeypatch.setenv("M3_RULES_PATH", str(tmp_path / "missing.json"))
    body = post(client, case_id, make_window())
    data = body["data"]
    assert data["label"] == "unknown" and data["method"] == "none" and body["status"] == "needs_review"
    assert data["baseline"] is None
    assert data["ai_comparison"]["model_version"] == "rtu-fault-rf-v1.0.0", "AI 對照真的用了模型"
    assert any("規則版無法使用" in w for w in body["warnings"])
    assert "formal_judgement_stopped" in trail(case_id, body)


@needs_model
def test_model_trained_with_other_sklearn_version_falls_back(client, case_id, monkeypatch, tmp_path):
    """pickle 換 scikit-learn 版本可能「載得進來但算錯」，所以版本不同就不用模型。"""
    import pickle

    from app.modules.fault_analysis.model import MODEL_PATH

    payload = pickle.loads(MODEL_PATH.read_bytes())
    payload["sklearn_version"] = "0.0.0"
    other = tmp_path / "other_version.pkl"
    other.write_bytes(pickle.dumps(payload))
    monkeypatch.setenv("M3_MODEL_PATH", str(other))
    body = post(client, case_id, make_window())
    assert body["data"]["method"] == "fallback_rule_based"
    assert any("scikit-learn 0.0.0" in w for w in body["warnings"])


def test_fallback_rules_also_refuse_unobservable_normal(client, case_id, monkeypatch, tmp_path):
    """規則版在溫暖時段說「正常」一樣是過度宣稱，要跟 AI 用同一條不可觀測規則。"""
    monkeypatch.setenv("M3_MODEL_PATH", str(tmp_path / "missing.pkl"))
    window = make_window(damper=10.0)                                # 外氣 18°C 以上、風門停在最小開度
    for row in window:                                               # 沒冷卻、送風≈混合空氣：規則版不會判感測偏移
        row["cooling_call"] = 0
        row["supply_air_temp_c"] = round(row["mixed_air_temp_c"] + 0.5, 2)
    body = post(client, case_id, window)
    assert body["data"]["method"] == "fallback_rule_based"
    assert body["data"]["baseline"]["label"] in ("normal", "incorrect_economizer_setpoint")
    assert body["data"]["label"] == "unknown"
    assert "無法區分" in body["data"]["abstention_reason"]
    assert {"model_fallback", "abstained"} <= trail(case_id, body)


def test_audit_timeline_is_returned_for_the_page(client, case_id, monkeypatch, tmp_path):
    """fallback 與覆核都要在畫面上看得到：GET 單筆會附上這筆分析的稽核時間軸。"""
    monkeypatch.setenv("M3_MODEL_PATH", str(tmp_path / "missing.pkl"))
    fault_analysis_id = post(client, case_id, make_window())["data"]["fault_analysis_id"]
    client.post(f"/api/v1/fault-analyses/{fault_analysis_id}/reviews",
                json={"review_label": "normal", "review_note": "x", "actor_id": "supervisor_a"})
    events = client.get(f"/api/v1/fault-analyses/{fault_analysis_id}").json()["data"]["audit_events"]
    assert [e["action"] for e in events] == ["fault_analysis_create", "fault_analysis_review"]
    assert events[0]["fallback_used"] is True


def test_empty_override_settings_use_the_real_model_and_rules(monkeypatch):
    """照 .env.example 複製、M3_MODEL_PATH／M3_RULES_PATH 留空時，要用 repo 裡的模型和規則門檻，不可以被當成「模型不見」。"""
    from app.modules.fault_analysis import baseline, service
    from app.modules.fault_analysis.model import MODEL_PATH

    monkeypatch.setenv("M3_MODEL_PATH", "")
    monkeypatch.setenv("M3_RULES_PATH", "")
    assert service.model_path() == MODEL_PATH
    assert service.rules_path() == baseline.RULES_PATH


"""
M5 工單流程｜第 7 步第 3 點：規則版和 AI 版的比較（docs/05 第 9 節）

- 用同一批案件：情境檔 development 的端到端情境（不碰 holdout 鎖定測試；「模型壞掉」是模擬的，不放進比較）
- 每個案件兩種方法各跑一次，記下：需要人工補的欄位數、草稿完成時間、需要人工修改的欄位（替代指標）、
  AI 版有沒有改用固定模板、第一次就合格還是修復後才合格
- 結果要寫明樣本數、硬體、起訖定義與限制（docs/05 第 9 節）

測試用假的模型，不連真的 Ollama。
"""

from app.common import llm
from app.modules.work_order import compare
from app.modules.work_order.tests.conftest import agree


def test_uses_only_development_scenarios_without_simulated_failures():
    """比較用的案件：只有 development 的端到端情境，不含 holdout，也不含模擬的「模型壞掉」。"""
    cases = compare.comparison_cases()
    assert cases and all(case["split"] == "development" for case in cases)
    assert all(case["condition"] != "model_unavailable" for case in cases)
    scenario_ids = [case["scenario_id"] for case in cases]
    assert len(scenario_ids) == len(set(scenario_ids))


def test_upstream_follows_the_scenario_conditions():
    """情境的 condition 決定上游結果（跟 test_scenarios.py 的解讀一樣）。"""
    intake, fault, knowledge = compare.upstream_for("missing_data")
    assert intake["asset_id"] is None
    assert compare.upstream_for("low_confidence")[1]["low_confidence"] is True
    assert compare.upstream_for("rag_insufficient_evidence")[2]["answer_status"] == "insufficient_evidence"
    assert compare.upstream_for("supply_air_temperature_sensor_bias")[1]["label"] == "supply_air_temperature_sensor_bias"


def test_report_compares_both_methods_on_the_same_cases(fake_model):
    """每個案件兩種方法都跑；摘要有樣本數、各項指標、定義和限制。"""
    fake_model(agree)
    cases = compare.comparison_cases()[:3]
    report = compare.run(cases)
    assert [row["scenario_id"] for row in report["cases"]] == [case["scenario_id"] for case in cases]
    for row in report["cases"]:
        assert set(row["results"]) == {"rule_baseline", "llm"}
        for result in row["results"].values():
            assert {"fields_to_complete", "draft_ms", "fields_needing_edit", "fallback_used"} <= set(result)
        assert row["results"]["llm"]["method"] == "llm"

    summary = report["summary"]
    assert summary["sample_size"] == 3
    assert set(summary["methods"]) == {"rule_baseline", "llm"}
    assert summary["methods"]["llm"]["fallback_rate"] == 0
    assert report["definitions"] and report["limitations"]
    assert report["environment"]["model_version"] == llm.MODEL_VERSION


def test_rule_baseline_time_is_not_rounded_to_zero():
    """規則版很快（不到 0.1 毫秒）：時間要記到小數第 3 位，不能四捨五入成 0。"""
    case = compare.comparison_cases()[0]
    assert compare.measure(case, "rule_baseline")["draft_ms"] > 0
    summary = compare.run([case])["summary"]["methods"]["rule_baseline"]
    assert summary["draft_ms_p50"] > 0 and summary["draft_ms_p95"] > 0


def test_fallback_is_counted_as_a_failure(fake_model):
    """AI 版改用固定模板的次數算進失敗率。"""
    fake_model(llm.LLMUnavailable("連不上", code="LLM_UNAVAILABLE"))
    report = compare.run(compare.comparison_cases()[:2])
    assert report["summary"]["methods"]["llm"]["fallback_rate"] == 1
    assert all(row["results"]["llm"]["fallback_used"] for row in report["cases"])


def test_empty_actions_need_filling_when_knowledge_is_missing():
    """查手冊沒有依據時，AI 版的處置是空的：算一個要主管補的欄位。"""
    rag_case = next(case for case in compare.comparison_cases() if case["condition"] == "rag_insufficient_evidence")
    result = compare.measure(rag_case, "rule_baseline")
    assert result["fields_to_complete"] >= 0
    empty = compare.count_fields_to_complete({"fields_to_complete": [], "suggested_actions": []})
    assert empty == 1

"""
M5 工單流程｜規則版和 AI 版的比較，改用真的上游（real_compare.py；docs/05 第 9 節；組長 10/12）

- 案件怎麼配是事先定好的規則（select）：跟 M5 情境檔的端到端情境一一對應，condition 決定挑哪一段 M1 報修、
  M3 感測資料、M4 問題；development 用各模組的開發資料，holdout（最後鎖定驗收）用各模組已經跑完的鎖定資料。
- 配好的案件寫進 comparison/real_upstream_cases.json，跑之前提交，跑的時候照檔案、不重新挑。
- 跑的時候每個案件真的建一個案件：M1 報修 → M3 分析 → M4 查手冊，再讓 M5 兩種方法各產生一次建議。
- 保護：不能用展示資料庫；holdout 要明講是最後一次（--final-holdout），而且只能跑一次。

配對規則的測試用假的資料來源（不用資料庫、不用 LBNL 原始檔）；跑的測試用 _test 資料庫、Golden 的感測片段、
合成迷你手冊，模型不能用時 M4、M5 會改用固定模板（不連真的 Ollama）。
"""

import hashlib
import json

import pytest

from app.common import db
from app.modules.knowledge import index
from app.modules.knowledge.tests.synthetic_corpus import write_corpus
from app.modules.work_order import compare, real_compare

FAULTS = ("oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias")


# ---------- 配對規則（假的資料來源） ----------

def scenario(number, condition, split="development"):
    return {"scenario_id": f"M5-E2E-{number:03d}", "condition": condition, "split": split}


def m1_case(case_id, hint="normal_or_other", missing=False):
    """M1 真的能送出的報修對話（M1 規則跑過）：資料集的故障提示、送出後有沒有設備編號。"""
    return {"evaluation_case_id": case_id, "fault_hint": hint, "asset_id_missing": missing}


class FakeSources:
    """假的上游資料：M1 可以送出的對話、M3 的檔案和時窗、M4 應拒答的題目。"""

    def __init__(self, m1, files, refusals=("M4-Q-041", "M4-Q-042"), unsure=()):
        self.m1, self.files, self.refusals, self.unsure = m1, files, list(refusals), set(unsure)

    def m1_candidates(self, splits):
        return list(self.m1)

    def m3_files(self, splits):
        return list(self.files)

    def m3_windows(self, file):
        return [(f"{file['archive_member']}#{number}", [{"n": number, "file": file["archive_member"]}]) for number in range(3)]

    def low_confidence(self, observations):
        return (observations[0]["file"], observations[0]["n"]) in self.unsure

    def m4_refusals(self, splits):
        return list(self.refusals)


def m3_file(label, number):
    return {"archive_member": f"{label}_{number}.csv", "label": label}


ALL_FILES = [m3_file(label, number) for label in ("normal", *FAULTS) for number in (1, 2)]


def test_fault_cases_use_the_same_fault_in_m1_and_m3():
    """三種故障：M1 取故障提示一樣的對話，M3 取標籤一樣的檔案的時窗。"""
    sources = FakeSources([m1_case("M1-001"), m1_case("M1-002", "oa_damper_stuck"), m1_case("M1-003", "oa_damper_stuck")],
                          ALL_FILES)
    cases = real_compare.select("development", [scenario(1, "oa_damper_stuck"), scenario(2, "oa_damper_stuck")], sources)
    assert [case["m1"]["evaluation_case_id"] for case in cases] == ["M1-002", "M1-003"]
    assert [case["m3"]["telemetry_window_id"] for case in cases] == ["oa_damper_stuck_1.csv#1", "oa_damper_stuck_2.csv#1"]
    assert all(case["m3"]["label"] == "oa_damper_stuck" and case["m4"] == {"question_from": "m1_symptom"}
               for case in cases)


def test_windows_are_spread_over_all_the_windows_of_that_label():
    """
    同一個標籤的時窗平均分散取（不要都是同一天連續的幾段）：那個標籤所有檔案的時窗照檔案、時間順序排成一列（N 段），
    這個 split 要 n 個案件，第 j 個取第 floor((2j+1)·N／2n) 段（每一等份的中間）。
    """
    sources = FakeSources([m1_case(f"M1-00{number}", "oa_damper_stuck") for number in range(1, 4)], ALL_FILES)
    cases = real_compare.select("development", [scenario(number, "oa_damper_stuck") for number in range(1, 4)], sources)
    assert [case["m3"]["telemetry_window_id"] for case in cases] == [
        "oa_damper_stuck_1.csv#1", "oa_damper_stuck_2.csv#0", "oa_damper_stuck_2.csv#2"]


def test_a_window_already_taken_moves_to_the_next_unused_one():
    """分散取到的時窗已經被低信心的案件用了：改取它後面第一個還沒用過的。"""
    sources = FakeSources([m1_case("M1-001"), m1_case("M1-002")], ALL_FILES, unsure={("normal_2.csv", 0)})
    cases = real_compare.select("development", [scenario(1, "low_confidence"), scenario(2, "normal")], sources)
    # normal 只有 1 個案件：6 段取第 floor(1·6／2)＝3 段 normal_2.csv#0，已經被低信心用了 → 改取 normal_2.csv#1
    assert [case["m3"]["telemetry_window_id"] for case in cases] == ["normal_2.csv#0", "normal_2.csv#1"]


def test_missing_data_uses_an_m1_case_without_an_asset_id():
    """缺資料：M1 送出後沒有設備編號（只有設備描述）的對話；M3 用正常的時窗（跟合成上游一樣）。"""
    sources = FakeSources([m1_case("M1-001"), m1_case("M1-002", missing=True)], ALL_FILES)
    [case] = real_compare.select("development", [scenario(1, "missing_data")], sources)
    assert case["m1"]["evaluation_case_id"] == "M1-002"
    assert case["m3"]["label"] == "normal"


def test_other_conditions_never_use_an_m1_case_without_an_asset_id():
    sources = FakeSources([m1_case("M1-001", missing=True), m1_case("M1-002")], ALL_FILES)
    [case] = real_compare.select("development", [scenario(1, "normal")], sources)
    assert case["m1"]["evaluation_case_id"] == "M1-002"


def test_insufficient_evidence_cases_ask_m4_questions_it_should_refuse():
    """查手冊沒依據：改問 M4 題庫裡應該拒答的題目，照編號順序、不重複。"""
    sources = FakeSources([m1_case("M1-001"), m1_case("M1-002")], ALL_FILES)
    cases = real_compare.select("development", [scenario(1, "rag_insufficient_evidence"),
                                                scenario(2, "rag_insufficient_evidence")], sources)
    assert [case["m4"] for case in cases] == [{"question_id": "M4-Q-041"}, {"question_id": "M4-Q-042"}]
    assert all(case["m3"]["label"] == "normal" for case in cases)


def test_low_confidence_cases_use_windows_m3_is_unsure_about():
    """低信心：所有檔案裡 M3 判斷是低信心的時窗（不看本來的標籤），一樣平均分散取、不重複。"""
    sources = FakeSources([m1_case("M1-001"), m1_case("M1-002")], ALL_FILES,
                          unsure={("oa_damper_stuck_1.csv", 2), ("normal_2.csv", 1)})
    cases = real_compare.select("development", [scenario(1, "low_confidence"), scenario(2, "low_confidence")], sources)
    assert [case["m3"]["telemetry_window_id"] for case in cases] == ["normal_2.csv#1", "oa_damper_stuck_1.csv#2"]
    assert [case["m3"]["label"] for case in cases] == ["normal", "oa_damper_stuck"]


def test_runs_out_of_matching_m1_cases_then_takes_another_one_and_says_so():
    """故障提示一樣的對話用完了：改取下一個還沒用過、可以送出的對話（不含沒有設備編號的），記下原因。"""
    sources = FakeSources([m1_case("M1-001", "oa_damper_stuck"), m1_case("M1-002", missing=True), m1_case("M1-003")],
                          ALL_FILES)
    cases = real_compare.select("development", [scenario(1, "oa_damper_stuck"), scenario(2, "oa_damper_stuck")], sources)
    assert [case["m1"]["evaluation_case_id"] for case in cases] == ["M1-001", "M1-003"]
    assert cases[0]["m1"]["note"] is None and "oa_damper_stuck" in cases[1]["m1"]["note"]


def test_every_choice_says_why():
    """配對清單每一項都寫理由（組長 10/12：固定來源 ID、版本及配對理由）。"""
    sources = FakeSources([m1_case("M1-001", "oa_damper_stuck"), m1_case("M1-002", missing=True), m1_case("M1-003"),
                           m1_case("M1-004")], ALL_FILES, unsure={("normal_2.csv", 0)})
    fault, missing, unsure, refused = real_compare.select("development", [
        scenario(1, "oa_damper_stuck"), scenario(2, "missing_data"), scenario(3, "low_confidence"),
        scenario(4, "rag_insufficient_evidence")], sources)
    assert "故障提示 oa_damper_stuck" in fault["m1"]["reason"] and "沒有設備編號" in missing["m1"]["reason"]
    assert "標籤 oa_damper_stuck" in fault["m3"]["reason"] and "6 段" in fault["m3"]["reason"]
    assert "低信心" in unsure["m3"]["reason"]
    assert "症狀" in fault["m4"]["reason"] and "應該拒答" in refused["m4"]["reason"]


def test_m1_cases_are_never_reused():
    sources = FakeSources([m1_case("M1-001")], ALL_FILES)
    with pytest.raises(real_compare.SelectionError, match="M1"):
        real_compare.select("development", [scenario(1, "normal"), scenario(2, "normal")], sources)


def test_not_enough_refusal_questions_is_an_error():
    sources = FakeSources([m1_case("M1-001"), m1_case("M1-002")], ALL_FILES, refusals=["M4-Q-041"])
    with pytest.raises(real_compare.SelectionError, match="M4"):
        real_compare.select("development", [scenario(1, "rag_insufficient_evidence"),
                                            scenario(2, "rag_insufficient_evidence")], sources)


def test_cases_are_numbered_in_scenario_order_and_record_what_was_used():
    """照情境編號排序、編號 M5-REAL-DEV-01／M5-REAL-HOLD-01；記下時窗內容的雜湊，跑的時候核對是同一段。"""
    sources = FakeSources([m1_case("M1-001"), m1_case("M1-002")], ALL_FILES)
    cases = real_compare.select("holdout", [scenario(9, "normal", "holdout"), scenario(3, "normal", "holdout")], sources)
    assert [(case["comparison_case_id"], case["scenario_id"]) for case in cases] == [
        ("M5-REAL-HOLD-01", "M5-E2E-003"), ("M5-REAL-HOLD-02", "M5-E2E-009")]
    observations = [{"n": 1, "file": "normal_1.csv"}]
    assert cases[0]["m3"]["observations_sha256"] == real_compare.observations_sha256(observations)
    assert real_compare.observations_sha256(observations) == hashlib.sha256(
        json.dumps(observations, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def test_each_split_uses_its_own_upstream_data():
    """development 用各模組的開發資料；holdout（M5 最後鎖定驗收）用各模組已經正式跑完的鎖定資料（組長 10/12）。"""
    assert real_compare.POOLS == {
        "development": {"m1": ("development", "validation", "selection_pool"), "m3": ("validation",),
                        "m4": ("development",)},
        "holdout": {"m1": ("holdout",), "m3": ("test",), "m4": ("holdout",)},
    }


def test_comparison_scenarios_are_the_end_to_end_ones_without_simulated_failures():
    for split in ("development", "holdout"):
        scenarios = real_compare.comparison_scenarios(split)
        assert scenarios and all(item["split"] == split and item["condition"] != "model_unavailable" for item in scenarios)
        assert [item["scenario_id"] for item in scenarios] == sorted(item["scenario_id"] for item in scenarios)
    assert [item["scenario_id"] for item in real_compare.comparison_scenarios("development")] == [
        case["scenario_id"] for case in sorted(compare.comparison_cases(), key=lambda case: case["scenario_id"])]


# ---------- 提交的配對檔 ----------

def test_committed_cases_follow_the_scenarios_and_the_upstream_splits():
    """提交的配對檔：每個 split 的案件跟情境一一對應；M1、M3、M4 都出自那個 split 該用的資料，M1 不重複。"""
    committed = json.loads(real_compare.CASES_FILE.read_text(encoding="utf-8"))
    for name, path in real_compare.SOURCE_FILES.items():   # 配的時候用的資料檔，現在還是同一份
        assert committed["sources"][name] == {"path": str(path.relative_to(real_compare.ROOT)),
                                              "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}, name
    assert committed["versions"]["m1_rule_version"] and committed["versions"]["m3_model_version"]
    m1_split = {row["evaluation_case_id"]: row["split"] for row in real_compare.read_jsonl(real_compare.M1_CASES)}
    m3_split = {row["archive_member"]: (row["split"], row["label"]) for row in real_compare.read_jsonl(real_compare.M3_MANIFEST)}
    m4 = {row["question_id"]: row for row in real_compare.read_jsonl(real_compare.M4_QUESTIONS)}
    for split in ("development", "holdout"):
        cases = [case for case in committed["cases"] if case["split"] == split]
        assert [(case["scenario_id"], case["condition"]) for case in cases] == [
            (item["scenario_id"], item["condition"]) for item in real_compare.comparison_scenarios(split)]
        pools = real_compare.POOLS[split]
        assert all(m1_split[case["m1"]["evaluation_case_id"]] in pools["m1"] for case in cases)
        assert len({case["m1"]["evaluation_case_id"] for case in cases}) == len(cases)
        # M1 送不出（到不了 M5）而沒用到的對話也列出來，不是挑過的
        excluded = committed["excluded_m1"][split]
        assert all(m1_split[case_id] in pools["m1"] for case_id in excluded["evaluation_case_ids"])
        assert not set(excluded["evaluation_case_ids"]) & {case["m1"]["evaluation_case_id"] for case in cases}
        assert excluded["reason"]
        assert all(case["m1"]["reason"] and case["m3"]["reason"] and case["m4"]["reason"] for case in cases)
        assert all(m3_split[case["m3"]["archive_member"]] == (pools["m3"][0], case["m3"]["label"]) for case in cases)
        assert all(len(case["m3"]["observations_sha256"]) == 64 for case in cases)
        for case in cases:
            if case["condition"] == "rag_insufficient_evidence":
                question = m4[case["m4"]["question_id"]]
                assert (question["split"], question["expected_status"]) == (pools["m4"][0], "insufficient_evidence")
            else:
                assert case["m4"] == {"question_from": "m1_symptom"}


# ---------- 真的跑一個案件（_test 資料庫） ----------

@pytest.fixture
def one_case(use_test_database, tmp_path, monkeypatch):
    """一個 development 案件：真的 M1 對話（第一個可以送出的）、Golden 的外氣風門感測片段、合成迷你手冊。"""
    db.seed(use_test_database)
    index.build_index("real_compare", *write_corpus(tmp_path / "m4_corpus"))
    golden = json.loads((real_compare.ROOT / "fixtures/golden_case_001/inputs/m3_sensor_fragment_oa_damper_stuck.json")
                        .read_text(encoding="utf-8"))
    monkeypatch.setattr(real_compare, "load_window", lambda archive_member, window_id: golden["observations"])
    m1 = real_compare.RealSources().m1_candidates(real_compare.POOLS["development"]["m1"])[0]
    return {"comparison_case_id": "M5-REAL-DEV-01", "split": "development", "scenario_id": "M5-E2E-001",
            "condition": "oa_damper_stuck", "m1": {**m1, "note": None},
            "m3": {"archive_member": "OA_damper_stuck_100_Spring_2021.csv", "label": "oa_damper_stuck",
                   "telemetry_window_id": golden["telemetry_window_id"],
                   "observations_sha256": real_compare.observations_sha256(golden["observations"])},
            "m4": {"question_from": "m1_symptom"}}


def test_a_case_builds_real_upstream_records_and_compares_both_methods(one_case, tmp_path):
    """真的建 M1 報修、M3 分析、M4 回答三筆紀錄（同一個案件），M5 兩種方法各產生一次建議；引用都追得回去。"""
    report = real_compare.run("development", [one_case], tmp_path)
    [row] = report["cases"]
    upstream = row["upstream"]
    with db.connect() as conn:
        for table, column in (("case_inputs", "case_input_id"), ("fault_analyses", "fault_analysis_id"),
                              ("knowledge_answers", "knowledge_answer_id")):
            owner = conn.execute(f"SELECT case_id FROM {table} WHERE {column} = %s",
                                 (upstream[column.replace("case_input_id", "intake_id")],)).fetchone()
            assert owner and str(owner[0]) == upstream["case_id"], table
    assert upstream["m4_query"].startswith(upstream["m1_fields"]["symptom_summary"])
    assert set(row["results"]) == set(compare.METHODS)
    rule, ai = row["results"]["rule_baseline"], row["results"]["llm"]
    assert rule["evidence_refs"] == ai["evidence_refs"], "兩版要用同一份上游結果"
    assert {ref["record_type"]: ref["version"] for ref in ai["evidence_refs"]} == upstream["versions"]
    assert upstream["m3"]["model_version"] and upstream["m4"]["model_version"]
    for result in row["results"].values():
        assert result["status_code"] == 200 and result["refs_traceable"] is True
        assert result["draft_ms"] > 0 and isinstance(result["fields_to_complete"], int)
    assert report["summary"]["sample_size"] == 1 and report["summary"]["refs_traceable_rate"] == 1.0
    assert report["split"] == "development" and report["definitions"] and report["limitations"]
    saved = json.loads(report["path"].read_text(encoding="utf-8"))
    assert saved["cases"][0]["comparison_case_id"] == "M5-REAL-DEV-01"


def test_a_changed_sensor_window_is_refused(one_case, tmp_path):
    """時窗內容跟配對檔記的雜湊不一樣（原始檔被換過）：不跑。"""
    one_case["m3"]["observations_sha256"] = "0" * 64
    with pytest.raises(real_compare.SelectionError, match="雜湊"):
        real_compare.run("development", [one_case], tmp_path)


# ---------- 保護 ----------

def test_refuses_without_a_database_or_with_the_demo_database(monkeypatch, capsys):
    monkeypatch.setattr(db, "database_url", lambda: None)
    assert real_compare.main(["--split", "development"]) == 1
    monkeypatch.setattr(db, "database_url", lambda: "postgresql://user:secret@127.0.0.1:5432/rtu_platform")
    assert real_compare.main(["--split", "development"]) == 1
    assert "rtu_platform" in capsys.readouterr().err


def test_holdout_needs_the_final_flag_and_runs_only_once(monkeypatch, tmp_path, capsys):
    """holdout 是 M5 最後的鎖定驗收：要加 --final-holdout，而且已經有 holdout 結果就不能再跑。"""
    monkeypatch.setattr(db, "database_url", lambda: "postgresql://user:secret@127.0.0.1:5432/rtu_m5_compare")
    monkeypatch.setattr(real_compare, "OUTPUT_DIR", tmp_path)
    assert real_compare.main(["--split", "holdout"]) == 1
    assert "--final-holdout" in capsys.readouterr().err
    (tmp_path / "20261013T000000Z_real_holdout.json").write_text("{}", encoding="utf-8")
    assert real_compare.main(["--split", "holdout", "--final-holdout"]) == 1
    assert "只能跑一次" in capsys.readouterr().err

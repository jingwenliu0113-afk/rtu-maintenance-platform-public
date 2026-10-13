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

import copy
import fcntl
import hashlib
import json

import pytest
from psycopg.conninfo import conninfo_to_dict

from app.common import db, llm
from app.modules.knowledge import index
from app.modules.knowledge.tests.synthetic_corpus import write_corpus
from app.modules.work_order import agent, compare, real_compare

FAULTS = ("oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias")
ORIGINAL_PREFLIGHT = real_compare.preflight


@pytest.fixture(autouse=True)
def skip_preflight(monkeypatch):
    """測試環境沒有 M4 模型檔和 Gemma：開跑前檢查另外測（test_preflight_*），其他測試先跳過。"""
    monkeypatch.setattr(real_compare, "preflight", lambda: None)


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
    assert all(case["m3"]["label"] == "oa_damper_stuck" and case["m4"]["question_from"] == "m1_symptom"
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
    assert [case["m4"]["question_id"] for case in cases] == ["M4-Q-041", "M4-Q-042"]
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
    assert committed["versions"] == real_compare.current_versions()   # M1 規則版本、M3 特徵版本、規則檔和模型檔的雜湊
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
                assert case["m4"]["question_from"] == "m1_symptom"


# ---------- 真的跑一個案件（_test 資料庫） ----------

GOLDEN_WINDOW = real_compare.ROOT / "fixtures/golden_case_001/inputs/m3_sensor_fragment_oa_damper_stuck.json"


@pytest.fixture
def golden_window(monkeypatch):
    """所有時窗都用 Golden 的外氣風門感測片段（測試沒有 LBNL 原始檔）。"""
    golden = json.loads(GOLDEN_WINDOW.read_text(encoding="utf-8"))
    monkeypatch.setattr(real_compare, "load_window", lambda archive_member, window_id: golden["observations"])
    return golden


def make_case(number, golden, split="development", m1=None):
    prefix = "DEV" if split == "development" else "HOLD"
    return {"comparison_case_id": f"M5-REAL-{prefix}-{number:02d}", "split": split, "scenario_id": f"M5-E2E-{number:03d}",
            "condition": "oa_damper_stuck", "m1": m1 or {"evaluation_case_id": "M1-001", "note": None},
            "m3": {"archive_member": "OA_damper_stuck_100_Spring_2021.csv", "label": "oa_damper_stuck",
                   "telemetry_window_id": golden["telemetry_window_id"],
                   "observations_sha256": real_compare.observations_sha256(golden["observations"])},
            "m4": {"question_from": "m1_symptom"}}


def content_for(cases, golden):
    """配對檔的內容：現在的來源雜湊和版本，加上這些案件。"""
    return {"sources": real_compare.current_sources(), "versions": real_compare.current_versions(),
            "cases": cases}


def planned(cases):
    return [{"scenario_id": case["scenario_id"], "condition": case["condition"]} for case in cases]


@pytest.fixture
def one_case(use_test_database, tmp_path, golden_window):
    """一個 development 案件：真的 M1 對話（第一個可以送出的）、Golden 的外氣風門感測片段、合成迷你手冊。"""
    db.seed(use_test_database)
    index.build_index("real_compare", *write_corpus(tmp_path / "m4_corpus"))
    m1 = real_compare.RealSources().m1_candidates(real_compare.POOLS["development"]["m1"])[0]
    return make_case(1, golden_window, m1={**m1, "note": None})


def test_a_case_builds_real_upstream_records_and_compares_both_methods(one_case, golden_window, tmp_path):
    """真的建 M1 報修、M3 分析、M4 回答三筆紀錄（同一個案件），M5 兩種方法各產生一次建議；引用都追得回去。"""
    report = real_compare.run("development", content_for([one_case], golden_window), tmp_path, expected=planned([one_case]))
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
    summary = report["summary"]
    assert summary["planned_cases"] == 1 and summary["upstream_failed"] == []
    assert all(summary["methods"][method]["generated"] == 1 and summary["methods"][method]["refs_traceable_rate"] == 1.0
               for method in compare.METHODS)
    assert report["split"] == "development" and report["definitions"] and report["limitations"]
    assert any("模擬追問" in item for item in report["limitations"])          # 組長 10/13：報告要註明
    assert any("送得到 M5" in item and "成功率" in item for item in report["limitations"])
    saved_text = report["path"].read_text(encoding="utf-8")
    saved = json.loads(saved_text)
    assert saved["cases"][0]["comparison_case_id"] == "M5-REAL-DEV-01"
    # 結果檔只記資料庫名稱，連線密碼不能寫進去
    connection = conninfo_to_dict(db.database_url())
    assert saved["database"] == connection["dbname"]
    assert connection["password"] not in saved_text


def test_a_changed_sensor_window_is_refused(one_case, golden_window, tmp_path):
    """時窗內容跟配對檔記的雜湊不一樣（原始檔被換過）：不跑。"""
    one_case["m3"]["observations_sha256"] = "0" * 64
    with pytest.raises(real_compare.SelectionError, match="雜湊"):
        real_compare.run("development", content_for([one_case], golden_window), tmp_path, expected=planned([one_case]))


# ---------- 執行前核對固定的來源（替身的上游和建議，不呼叫真的 API） ----------

class Interrupted(BaseException):
    """模擬程式在某一步被強制中斷（Ctrl-C、當機）：不是一般的錯誤，比較工具攔不到。"""


class FakeRun:
    """替身：記下呼叫了哪些案件和方法；可以指定哪個案件的上游、哪個方法出錯，或在哪一步中斷。"""

    def __init__(self, monkeypatch):
        self.calls, self.broken_upstream, self.broken_methods = [], set(), set()
        self.interrupt_at = None   # (案件編號, "upstream" 或方法)
        monkeypatch.setattr(real_compare, "build_upstream", self.build_upstream)
        monkeypatch.setattr(real_compare, "suggest", self.suggest)

    def build_upstream(self, app, case, observations):
        self.calls.append((case["comparison_case_id"], "upstream"))
        if self.interrupt_at == (case["comparison_case_id"], "upstream"):
            raise Interrupted
        if case["comparison_case_id"] in self.broken_upstream:
            raise RuntimeError("M3 故障分析 回 500")
        return {"comparison_case_id": case["comparison_case_id"], "case_id": "c", "m1_fields": {},
                "m3": {"label": "oa_damper_stuck", "low_confidence": False}, "m4": {"answer_status": "grounded"}}

    def suggest(self, app, built, method):
        self.calls.append((built["comparison_case_id"], method))
        if self.interrupt_at == (built["comparison_case_id"], method):
            raise Interrupted
        if (built["comparison_case_id"], method) in self.broken_methods:
            raise RuntimeError("M5 產生建議（llm） 回 500")
        return self.result(method)

    @staticmethod
    def result(method):
        return {"method": method, "fallback_used": False, "draft_ms": 10.0, "fields_to_complete": 0,
                "fields_needing_edit": [], "first_try_ok": True, "refs_traceable": True, "warning_codes": []}


@pytest.fixture
def fake_run(use_test_database, monkeypatch, golden_window, tmp_path_factory):
    # 方法設定要封存 M4 索引版本；迷你手冊放另一個暫存資料夾，不混進結果資料夾
    index.build_index("real_compare", *write_corpus(tmp_path_factory.mktemp("m4_corpus")))
    return FakeRun(monkeypatch)


def two_cases(golden, split="development"):
    return [make_case(1, golden, split), make_case(2, golden, split)]


def test_changed_source_files_stop_the_whole_run(fake_run, golden_window, tmp_path):
    """配對檔記的來源雜湊跟現在的檔案不一樣（M1、M3 清冊、M4、M5 情境被改過）：整輪不跑，一個案件都不建。"""
    cases = two_cases(golden_window)
    content = content_for(cases, golden_window)
    content["sources"]["m1_cases"]["sha256"] = "0" * 64
    with pytest.raises(real_compare.SelectionError, match="來源"):
        real_compare.run("development", content, tmp_path, expected=planned(cases))
    assert fake_run.calls == [] and list(tmp_path.iterdir()) == []


def test_changed_module_versions_stop_the_whole_run(fake_run, golden_window, tmp_path):
    cases = two_cases(golden_window)
    content = content_for(cases, golden_window)
    content["versions"]["m1_rule_version"] = "rule-v0"
    with pytest.raises(real_compare.SelectionError, match="版本"):
        real_compare.run("development", content, tmp_path, expected=planned(cases))
    assert fake_run.calls == []


def test_cases_that_do_not_match_the_scenarios_stop_the_whole_run(fake_run, golden_window, tmp_path):
    """配對檔的案件跟這個 split 的情境對不上（少了、多了、condition 不同）：整輪不跑。"""
    cases = two_cases(golden_window)
    with pytest.raises(real_compare.SelectionError, match="配對"):
        real_compare.run("development", content_for(cases[:1], golden_window), tmp_path, expected=planned(cases))
    assert fake_run.calls == []


# ---------- 失敗照實保存 ----------

def test_an_ai_failure_keeps_the_rule_output_and_stays_in_the_counts(fake_run, golden_window, tmp_path):
    """AI 版出錯：規則版已經成功的輸出照樣保存；兩版的錯誤分開記；統計寫清楚計畫幾案、各版成功／失敗幾案。"""
    cases = two_cases(golden_window)
    fake_run.broken_methods.add(("M5-REAL-DEV-02", "llm"))
    report = real_compare.run("development", content_for(cases, golden_window), tmp_path, expected=planned(cases))
    second = report["cases"][1]
    assert "error" not in second["results"]["rule_baseline"] and second["results"]["rule_baseline"]["method"] == "rule_baseline"
    assert "500" in second["results"]["llm"]["error"]
    summary = report["summary"]
    assert summary["planned_cases"] == 2
    assert summary["methods"]["rule_baseline"]["generated"] == 2 and summary["methods"]["rule_baseline"]["not_generated"] == []
    assert summary["methods"]["llm"]["generated"] == 1 and summary["methods"]["llm"]["not_generated"] == ["M5-REAL-DEV-02"]
    assert summary["methods"]["llm"]["planned"] == 2 and summary["paired_cases"] == 1


def test_an_upstream_failure_counts_against_both_methods(fake_run, golden_window, tmp_path):
    """上游建不起來（M5 沒辦法跑）：不從統計拿掉，兩版都算沒有產生。"""
    cases = two_cases(golden_window)
    fake_run.broken_upstream.add("M5-REAL-DEV-01")
    report = real_compare.run("development", content_for(cases, golden_window), tmp_path, expected=planned(cases))
    assert "500" in report["cases"][0]["upstream_error"] and "results" not in report["cases"][0]
    summary = report["summary"]
    assert summary["planned_cases"] == 2 and summary["upstream_failed"] == ["M5-REAL-DEV-01"]
    assert all(summary["methods"][method]["not_generated"] == ["M5-REAL-DEV-01"] for method in compare.METHODS)


# ---------- 鎖定組只能跑一次 ----------

def test_the_holdout_run_keeps_a_journal_case_by_case(fake_run, golden_window, tmp_path):
    """
    鎖定組一開始就留下執行紀錄（第一個案件之前），封存配對清單的雜湊、計畫案件和版本；
    每個案件的上游、每一版開始和做完都馬上存。
    """
    cases = two_cases(golden_window, "holdout")
    content = content_for(cases, golden_window)
    real_compare.run("holdout", content, tmp_path, final_holdout=True, expected=planned(cases))
    lines = [json.loads(line) for line in (tmp_path / real_compare.HOLDOUT_JOURNAL).read_text(encoding="utf-8").splitlines()]
    one_case_lines = ["started", "upstream", "method_started", "method", "method_started", "method", "finished"]
    assert [line["kind"] for line in lines] == ["header"] + one_case_lines * 2
    header = lines[0]
    assert header["planned"] == ["M5-REAL-HOLD-01", "M5-REAL-HOLD-02"]
    assert header["pairing_sha256"] == real_compare.pairing_fingerprint(content, "holdout")
    assert header["versions"] == content["versions"]
    settings = header["method_settings"]   # M5 提示詞、模型 digest、M4 設定與索引（組長 10/13 複查）
    assert settings["m5_prompt_version"] == agent.PROMPT_VERSION and settings["llm_digest"] == llm.ACTIVE_DIGEST
    assert settings["m4_index_version"] and settings["m4_llm_settings"] and settings["m4_rag_version"]
    assert list(tmp_path.glob("*_real_holdout.json"))


def test_the_holdout_cannot_start_again_once_it_has_started(fake_run, golden_window, tmp_path):
    """已經開始過（有執行紀錄）：不能重新開始；沒有執行紀錄時不能用 --resume。"""
    cases = two_cases(golden_window, "holdout")
    content = content_for(cases, golden_window)
    with pytest.raises(real_compare.RunRefused, match="resume"):
        real_compare.run("holdout", content, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    (tmp_path / real_compare.HOLDOUT_JOURNAL).write_text(json.dumps({"kind": "header"}) + "\n", encoding="utf-8")
    with pytest.raises(real_compare.RunRefused, match="已經開始過"):
        real_compare.run("holdout", content, tmp_path, final_holdout=True, expected=planned(cases))
    assert fake_run.calls == []


def three_holdout_cases(golden):
    return [make_case(number, golden, "holdout") for number in (1, 2, 3)]


def interrupt_first_run(fake_run, content, cases, tmp_path, at):
    """第一次跑在 at 那一步被強制中斷；回傳中斷前呼叫過的步驟。"""
    fake_run.interrupt_at = at
    with pytest.raises(Interrupted):
        real_compare.run("holdout", content, tmp_path, final_holdout=True, expected=planned(cases))
    fake_run.interrupt_at = None
    return list(fake_run.calls)


def test_an_interruption_keeps_every_finished_stage_and_never_calls_twice(fake_run, golden_window, tmp_path):
    """
    第 2 案規則版做完、AI 版跑到一半中斷：續跑時第 1 案整案、第 2 案的上游和規則版都沿用；
    第 2 案的 AI 版開始了沒做完（可能已經產生過答案），記成中斷、不重新產生；只跑還沒開始的第 3 案。統計都保留。
    """
    cases = three_holdout_cases(golden_window)
    content = content_for(cases, golden_window)
    before = interrupt_first_run(fake_run, content, cases, tmp_path, ("M5-REAL-HOLD-02", "llm"))
    assert before[-3:] == [("M5-REAL-HOLD-02", "upstream"), ("M5-REAL-HOLD-02", "rule_baseline"), ("M5-REAL-HOLD-02", "llm")]
    report = real_compare.run("holdout", content, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    assert fake_run.calls[len(before):] == [("M5-REAL-HOLD-03", "upstream"), ("M5-REAL-HOLD-03", "rule_baseline"),
                                            ("M5-REAL-HOLD-03", "llm")]
    assert len(fake_run.calls) == len(set(fake_run.calls)), "同一步不能呼叫兩次"
    second = {row["comparison_case_id"]: row for row in report["cases"]}["M5-REAL-HOLD-02"]
    assert "upstream_error" not in second and second["upstream"]["comparison_case_id"] == "M5-REAL-HOLD-02"
    assert second["results"]["rule_baseline"] == FakeRun.result("rule_baseline")
    assert "中斷" in second["results"]["llm"]["error"]
    summary = report["summary"]
    assert summary["planned_cases"] == 3 and summary["upstream_failed"] == [] and summary["paired_cases"] == 2
    assert summary["methods"]["rule_baseline"]["generated"] == 3
    assert summary["methods"]["llm"]["generated"] == 2 and summary["methods"]["llm"]["not_generated"] == ["M5-REAL-HOLD-02"]


def test_an_interruption_while_building_the_upstream_is_not_retried(fake_run, golden_window, tmp_path):
    """建上游時中斷（M4 可能已經用模型產生過回答）：續跑時記成中斷、兩版都不跑，只跑還沒開始的案件。"""
    cases = three_holdout_cases(golden_window)
    content = content_for(cases, golden_window)
    before = interrupt_first_run(fake_run, content, cases, tmp_path, ("M5-REAL-HOLD-02", "upstream"))
    report = real_compare.run("holdout", content, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    assert {case_id for case_id, _ in fake_run.calls[len(before):]} == {"M5-REAL-HOLD-03"}
    rows = {row["comparison_case_id"]: row for row in report["cases"]}
    assert "中斷" in rows["M5-REAL-HOLD-02"]["upstream_error"]
    assert report["summary"]["upstream_failed"] == ["M5-REAL-HOLD-02"]


def test_resume_refuses_a_pairing_changed_after_the_first_start(fake_run, golden_window, tmp_path):
    """
    中斷後換了配對清單（例如第 3 案改用別段 M1 對話；來源雜湊和情境都還對得上）：續跑要拒絕，什麼都不呼叫，
    免得舊結果和新資料混在一起；清單沒變就正常續跑。
    """
    cases = three_holdout_cases(golden_window)
    content = content_for(cases, golden_window)
    before = interrupt_first_run(fake_run, content, cases, tmp_path, ("M5-REAL-HOLD-02", "llm"))
    changed = copy.deepcopy(content)
    changed["cases"][2]["m1"]["evaluation_case_id"] = "M1-099"
    with pytest.raises(real_compare.RunRefused, match="封存"):
        real_compare.run("holdout", changed, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    assert fake_run.calls == before
    real_compare.run("holdout", content, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    assert fake_run.calls[len(before):] and all(case_id == "M5-REAL-HOLD-03" for case_id, _ in fake_run.calls[len(before):])


def test_resume_refuses_changed_m4_or_m5_settings(fake_run, golden_window, tmp_path, monkeypatch):
    """
    中斷後改了 M5 提示詞版本（配對、來源、M1／M3 都沒變）：續跑要拒絕，零建案、零模型呼叫，
    免得前後兩段用不同方法設定；改回原本的設定就正常續跑。
    """
    cases = three_holdout_cases(golden_window)
    content = content_for(cases, golden_window)
    before = interrupt_first_run(fake_run, content, cases, tmp_path, ("M5-REAL-HOLD-02", "llm"))
    original = agent.PROMPT_VERSION
    monkeypatch.setattr(agent, "PROMPT_VERSION", original + "-changed")   # 跟第一次執行時不同的提示詞版本
    with pytest.raises(real_compare.RunRefused, match="封存.*m5_prompt_version|m5_prompt_version.*封存"):
        real_compare.run("holdout", content, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    assert fake_run.calls == before
    monkeypatch.setattr(agent, "PROMPT_VERSION", original)
    report = real_compare.run("holdout", content, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    assert {case_id for case_id, _ in fake_run.calls[len(before):]} == {"M5-REAL-HOLD-03"}
    assert report["method_settings"]["m5_prompt_version"] == original


def test_resume_refuses_a_journal_without_the_sealed_settings(fake_run, golden_window, tmp_path):
    """舊的執行紀錄沒有封存方法設定（不知道第一次用哪一版提示詞、模型、索引）：不能續跑。"""
    cases = three_holdout_cases(golden_window)
    content = content_for(cases, golden_window)
    before = interrupt_first_run(fake_run, content, cases, tmp_path, ("M5-REAL-HOLD-02", "llm"))
    path = tmp_path / real_compare.HOLDOUT_JOURNAL
    lines = path.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    del header["method_settings"]
    path.write_text("\n".join([json.dumps(header, ensure_ascii=False)] + lines[1:]) + "\n", encoding="utf-8")
    with pytest.raises(real_compare.RunRefused, match="封存"):
        real_compare.run("holdout", content, tmp_path, final_holdout=True, resume=True, expected=planned(cases))
    assert fake_run.calls == before


def test_a_run_needs_the_m4_index(use_test_database, golden_window, monkeypatch, tmp_path):
    """資料庫還沒建 M4 索引：不跑（方法設定要記下用的是哪一版索引），一個案件都不建。"""
    fake = FakeRun(monkeypatch)
    cases = two_cases(golden_window)
    with pytest.raises(real_compare.RunRefused, match="索引"):
        real_compare.run("development", content_for(cases, golden_window), tmp_path, expected=planned(cases))
    assert fake.calls == []


def test_resume_refuses_a_journal_without_the_sealed_pairing(fake_run, golden_window, tmp_path):
    """執行紀錄缺封存的配對清單雜湊、計畫案件或版本（不知道第一次用的是哪一份）：不能續跑。"""
    cases = three_holdout_cases(golden_window)
    (tmp_path / real_compare.HOLDOUT_JOURNAL).write_text(
        json.dumps({"kind": "header", "planned": [case["comparison_case_id"] for case in cases]}) + "\n", encoding="utf-8")
    with pytest.raises(real_compare.RunRefused, match="封存"):
        real_compare.run("holdout", content_for(cases, golden_window), tmp_path, final_holdout=True, resume=True,
                         expected=planned(cases))
    assert fake_run.calls == []


def test_two_holdout_runs_at_once_are_refused(fake_run, golden_window, tmp_path):
    """另一個鎖定組正在跑（執行紀錄被鎖住）：第二個不能跑。"""
    cases = two_cases(golden_window, "holdout")
    path = tmp_path / real_compare.HOLDOUT_JOURNAL
    path.write_text(json.dumps({"kind": "header"}) + "\n", encoding="utf-8")
    with path.open("a") as running:
        fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(real_compare.RunRefused, match="正在跑"):
            real_compare.run("holdout", content_for(cases, golden_window), tmp_path, final_holdout=True, resume=True,
                             expected=planned(cases))
    assert fake_run.calls == []


# ---------- 保護 ----------

@pytest.mark.parametrize("url", [
    "postgresql://user:secret@127.0.0.1:5432/rtu_platform",
    "dbname=rtu_platform user=user password=secret host=127.0.0.1",
    "postgresql://user:secret@127.0.0.1/rtu%5Fplatform",
    "postgresql:///?dbname=rtu_platform&host=127.0.0.1&password=secret",
])
def test_the_demo_database_is_refused_in_every_connection_form(url, monkeypatch, capsys):
    """展示資料庫用哪一種合法的連線寫法都要擋（用 PostgreSQL 自己的解析）；錯誤訊息不印連線密碼。"""
    monkeypatch.setattr(db, "database_url", lambda: url)
    assert real_compare.main(["--split", "development"]) == 1
    err = capsys.readouterr().err
    assert "rtu_platform" in err and "secret" not in err


@pytest.mark.parametrize("url", [None, "postgresql://user:secret@127.0.0.1:5432", "host=127.0.0.1 user=user"])
def test_refuses_without_an_explicit_database_name(url, monkeypatch, capsys):
    monkeypatch.setattr(db, "database_url", lambda: url)
    assert real_compare.main(["--split", "development"]) == 1
    assert "secret" not in capsys.readouterr().err


def test_holdout_needs_the_final_flag_and_runs_only_once(monkeypatch, tmp_path, capsys):
    """holdout 是 M5 最後的鎖定驗收：要加 --final-holdout，而且已經有 holdout 結果就不能再跑。"""
    monkeypatch.setattr(db, "database_url", lambda: "postgresql://user:secret@127.0.0.1:5432/rtu_m5_compare")
    monkeypatch.setattr(real_compare, "OUTPUT_DIR", tmp_path)
    assert real_compare.main(["--split", "holdout"]) == 1
    assert "--final-holdout" in capsys.readouterr().err
    (tmp_path / "20261013T000000Z_real_holdout.json").write_text("{}", encoding="utf-8")
    assert real_compare.main(["--split", "holdout", "--final-holdout"]) == 1
    assert "只能跑一次" in capsys.readouterr().err


# ---------- 開跑前檢查（10/13 v2 試跑踩雷：M4 檢索模型不在，M4 全部退回關鍵字版，整輪白跑） ----------

def tags(*models):
    return {"models": [{"name": name, "digest": digest} for name, digest in models]}


@pytest.fixture
def models_ok(monkeypatch):
    from app.modules.knowledge import models
    monkeypatch.setattr(models, "verify", lambda spec: spec.folder)


def test_preflight_refuses_missing_m4_retrieval_models(monkeypatch):
    """M4 的 embedding／reranker 模型檔不在或雜湊不對：不跑（不然 M4 會全部退回關鍵字版，上游就不是正式的）。"""
    from app.modules.knowledge import models

    def missing(spec):
        raise models.ModelUnavailable(f"找不到 {spec.repo_id} 的模型檔", "MODEL_FILES_MISSING")
    monkeypatch.setattr(models, "verify", missing)
    with pytest.raises(real_compare.RunRefused, match="M4"):
        ORIGINAL_PREFLIGHT()


def test_preflight_refuses_when_gemma_is_off_or_a_different_version(models_ok, monkeypatch):
    """Gemma 沒開、或 Ollama 裡的模型 digest 跟選定的不一樣：不跑（不然 AI 版會全部改用模板）。"""
    def off(self, path, timeout):
        raise llm.LLMUnavailable("連不上", code="LLM_UNAVAILABLE")
    monkeypatch.setattr(llm.OllamaTransport, "get", off)
    with pytest.raises(real_compare.RunRefused, match="Gemma"):
        ORIGINAL_PREFLIGHT()
    monkeypatch.setattr(llm.OllamaTransport, "get", lambda self, path, timeout: tags((llm.ACTIVE_MODEL, "0" * 64)))
    with pytest.raises(real_compare.RunRefused, match="digest"):
        ORIGINAL_PREFLIGHT()


def test_preflight_passes_with_models_and_the_selected_gemma(models_ok, monkeypatch):
    monkeypatch.setattr(llm.OllamaTransport, "get",
                        lambda self, path, timeout: tags(("other:1b", "1" * 64), (llm.ACTIVE_MODEL, llm.ACTIVE_DIGEST)))
    ORIGINAL_PREFLIGHT()


def test_a_failed_preflight_runs_nothing(fake_run, golden_window, tmp_path, monkeypatch):
    """開跑前檢查沒過：一個案件都不建、不寫執行紀錄（鎖定組也不會被算成跑過）。"""
    def refuse():
        raise real_compare.RunRefused("M4 檢索模型不能用")
    monkeypatch.setattr(real_compare, "preflight", refuse)
    cases = two_cases(golden_window, "holdout")
    with pytest.raises(real_compare.RunRefused, match="M4"):
        real_compare.run("holdout", content_for(cases, golden_window), tmp_path, final_holdout=True,
                         expected=planned(cases))
    assert fake_run.calls == [] and list(tmp_path.iterdir()) == []

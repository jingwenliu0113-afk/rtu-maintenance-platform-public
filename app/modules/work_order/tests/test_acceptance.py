"""
M5 完整鎖定驗收（acceptance.py；docs/05 第 6、9 節；組長 10/14）

20 案＝10 個端到端（9 案真上游＋「模型壞掉」1 案）＋10 個安全案例：
- 9 案真上游：沿用比較工具鎖定組那一次產生的 AI 建議（不重新產生、不重新挑），照情境檔的步驟走完真的 API。
  補件後資料改版，舊建議的引用不能硬用：用規則版依最新版本接續，原 AI 建議保留，記下每一版草稿的來源和新舊版本；
  AI 草稿和規則版接續的成績分開統計。
- 警告照對照表（warning_table.py）判斷；情境檔原本的預期並列。權限、狀態、引用版本、稽核的標準不變。
- 速度：AI 草稿＝原本產生建議的時間（比較工具量的，含重試）＋建立草稿的時間；規則版接續另外算；不含讀結果檔的時間。
- 模型故障 1 案、安全 10 案：跑現有的情境測試，逐案存 API、資料庫、狀態、稽核與降級結果，註明故障注入的範圍。
- 防重送：6 個併發／重送情境和 API 契約測試另外列證據，不算進 20 案。
- 正式跑之前先固定（對照表、驗收工具、情境檔、情境測試的雜湊，和 development 的驗證報告）；正式跑只跑一次，
  失敗、中斷的案件都保留。
- 組長 10/14 審 #101：封存要包含 M5 提示詞、規則版和評分實際用到的程式，開始和續跑前都核對跟比較那一次一樣；
  現有測試那段中斷續跑，有完整證據的沿用、開始沒做完的記中斷、沒開始的才跑；原 AI 建議跟比較時保存的雜湊核對。
- 組長 10/15 複查 #101：結果檔每一案要跟比較工具的執行紀錄一致、保存的建議內容要跟核對過雜湊的資料庫建議一致；
  測試收集或 pytest 本身出錯，明確判失敗。
- 組長 10/15 再複查 #101：批次出錯（結束代碼不是 0、1）和收集出錯要寫進批次紀錄，整輪中斷後續跑照樣算失敗、
  不重跑已經跑過的。pytest 結束時自己先記下結束代碼：就算還沒寫進整批完成紀錄就中斷，續跑也看得到（組長 10/15）。
- 組長 10/15 重審 #101：沒記到結束代碼的批次，判斷固定在中斷當時、只看那一批自己跑出的證據（補跑剩下的不會把舊批次
  改算失敗）；結束代碼以 pytest 完全結束後的最終退出碼為準（由啟動 pytest 的小程式記下），外掛結束前記的只當參考。

測試用 _test 資料庫：真的跑一次比較工具的鎖定組（真的 M1 對話、Golden 的感測片段、合成迷你手冊、假模型），
再拿它的結果跑驗收。現有情境測試那一部分另外測（會另外開一個 pytest）。
"""

import hashlib
import json
import re

import pytest
from psycopg.conninfo import make_conninfo

from app.common import db
from app.modules.knowledge import index
from app.modules.knowledge.tests.synthetic_corpus import write_corpus
from app.modules.work_order import acceptance, acceptance_evidence, agent, compare, real_compare, store, warning_table
from app.modules.work_order.tests.conftest import agree
from app.modules.work_order.tests.test_real_compare import GOLDEN_WINDOW
from data_factory.common import read_jsonl

SCENARIOS = {row["scenario_id"]: row for row in read_jsonl(compare.SCENARIOS_FILE)}
# 四種路徑各一案：照情境走到結案、退回補件、拒絕、退回重做
PATHS = ("M5-E2E-001", "M5-E2E-014", "M5-E2E-021", "M5-E2E-024")
EXPECTED = [{"scenario_id": scenario_id, "condition": SCENARIOS[scenario_id]["condition"]} for scenario_id in PATHS]


class Interrupted(BaseException):
    """模擬程式在某一步被強制中斷（Ctrl-C、當機）。"""


def comparison_cases(golden, split="holdout"):
    m1 = real_compare.RealSources().m1_candidates(real_compare.POOLS["development"]["m1"])[0]
    prefix = "HOLD" if split == "holdout" else "DEV"
    return [{"comparison_case_id": f"M5-REAL-{prefix}-{number:02d}", "split": split, "scenario_id": scenario_id,
             "condition": SCENARIOS[scenario_id]["condition"], "m1": {**m1, "note": None},
             "m3": {"archive_member": "OA_damper_stuck_100_Spring_2021.csv", "label": "oa_damper_stuck",
                    "telemetry_window_id": golden["telemetry_window_id"],
                    "observations_sha256": real_compare.observations_sha256(golden["observations"])},
             "m4": {"question_from": "m1_symptom"}}
            for number, scenario_id in enumerate(PATHS, 1)]


def make_comparison(split, out, use_test_database, monkeypatch, tmp_path):
    """真的跑一次比較工具（測試資料庫）：每案建 M1、M3、M4 三筆紀錄，兩種方法各產生一次建議。"""
    golden = json.loads(GOLDEN_WINDOW.read_text(encoding="utf-8"))
    monkeypatch.setattr(real_compare, "preflight", lambda: None)
    monkeypatch.setattr(real_compare, "load_window", lambda archive_member, window_id: golden["observations"])
    db.seed(use_test_database)
    index.build_index("acceptance", *write_corpus(tmp_path / "m4_corpus"))
    cases = comparison_cases(golden, split)
    content = {"sources": real_compare.current_sources(), "versions": real_compare.current_versions(), "cases": cases}
    return real_compare.run(split, content, out, final_holdout=split == "holdout",
                            expected=[{"scenario_id": case["scenario_id"], "condition": case["condition"]} for case in cases])


@pytest.fixture
def holdout(use_test_database, monkeypatch, tmp_path, fake_model):
    """比較工具鎖定組那一次的結果（AI 版用假模型照規則回答）。回傳 (結果資料夾, 比較工具的報告)。"""
    fake_model(agree)
    out = tmp_path / "comparison"
    return out, make_comparison("holdout", out, use_test_database, monkeypatch, tmp_path)


def write_dev_run(out):
    """一份 development 試跑結果（給對照表驗證用）。"""
    upstream = {"m1_fields": {"site_code": "TPE-01", "asset_id": "RTU-03", "symptom_summary": "出風不冷",
                              "observed_at": "2026-09-21T09:00:00+08:00", "impact_level": "medium",
                              "safety_concern": False},
                "m3": {"label": "normal", "low_confidence": True}, "m4": {"answer_status": "grounded"}}
    run = {"split": "development", "cases": [{
        "comparison_case_id": "M5-REAL-DEV-01", "scenario_id": "M5-E2E-005", "condition": "normal", "upstream": upstream,
        "results": {"rule_baseline": {"method": "rule_baseline", "fallback_used": False, "suggested_priority": "medium",
                                      "suggested_actions": ["a"], "warning_codes": ["low_confidence"]}}}]}
    out.mkdir(parents=True, exist_ok=True)
    path = out / "20261013T000000Z_real_development.json"
    path.write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def frozen(holdout):
    """組長固定版本與評分方式：先用 development 驗證對照表，再固定。"""
    out, _ = holdout
    validation = acceptance.validate_warnings(write_dev_run(out), out)
    acceptance.freeze(validation.name, out)
    return out


@pytest.fixture
def existing_tests_pass(monkeypatch):
    """現有情境測試那一部分換成全部通過的替身（那部分另外測）。"""
    def fake(evidence_dir, **groups):
        passed = lambda ids: {sid: {"scenario_id": sid, "ok": True, "outcome": "passed"} for sid in ids}
        return {"rule_cases": passed(acceptance.RULE_CASES), "idempotency": passed(acceptance.IDEMPOTENCY_CASES),
                "contract": {"ok": True, "passed": 3, "failed": 0, "tests": []}}
    monkeypatch.setattr(acceptance, "run_existing_tests", fake)


def edit_comparison(out, change):
    """
    模擬比較工具真的跑出這樣的結果：結果檔和執行紀錄一起改（只改結果檔會被當成結果檔被改過）。
    change(cases) 直接改結果檔的案件清單。
    """
    path = next(out.glob("*_real_holdout.json"))
    result = json.loads(path.read_text(encoding="utf-8"))
    change(result["cases"])
    path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    journal = out / real_compare.HOLDOUT_JOURNAL
    rows = {row["comparison_case_id"]: row for row in result["cases"]}
    lines = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines() if line.strip()]
    for line in lines:
        if line.get("kind") == "finished":
            line["row"] = rows[line["comparison_case_id"]]
    journal.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines), encoding="utf-8")
    return result


def by_scenario(report):
    return {row["scenario_id"]: row for row in report["real_cases"]}


def suggestions_of(case_id):
    with db.connect() as conn:
        return [(str(row[0]), row[1]["method"]) for row in conn.execute(
            "SELECT decision_suggestion_id, data FROM decision_suggestions WHERE case_id = %s ORDER BY created_at",
            (case_id,))]


# ---------- 9 案真上游 ----------

def test_real_cases_walk_their_scenarios_with_the_suggestion_made_in_the_comparison(holdout, frozen, existing_tests_pass):
    """
    每案照情境檔的步驟走真的 API，狀態碼、案件狀態、稽核事件都照情境；草稿用的就是比較工具那一次產生的 AI 建議，
    不會讓 AI 再答一次（除了補件後的規則版接續，沒有多出任何建議）。
    """
    out, comparison = holdout
    generated = {row["scenario_id"]: row["results"]["llm"]["decision_suggestion_id"] for row in comparison["cases"]}
    before = {row["scenario_id"]: suggestions_of(row["upstream"]["case_id"]) for row in comparison["cases"]}
    report = acceptance.run(out, final=True, expected=EXPECTED)
    rows = by_scenario(report)
    assert list(rows) == list(PATHS)
    for scenario_id, row in rows.items():
        scenario = SCENARIOS[scenario_id]
        assert row["ok"] is True, (scenario_id, row.get("failure"), [step for step in row["steps"] if not step["ok"]])
        assert [step["action"] for step in row["steps"]] == [step["action"] for step in scenario["steps"]]
        assert row["final"]["state"] == scenario["expected_final_state"] and row["final"]["work_orders"] == 1
        first = row["drafts"][0]
        assert first["source"] == "ai_suggestion" and first["decision_suggestion_id"] == generated[scenario_id]
        assert row["steps"][0]["done_by"] == "real_compare"   # 送出報修：比較工具建上游時已經用真的 M1 做過
        after = suggestions_of(row["case_id"])
        new = [item for item in after if item not in before[scenario_id]]
        assert [method for _, method in new] == (["rule_baseline"] if scenario_id == "M5-E2E-014" else [])
    assert report["final"] is True and report["holdout_result"]["name"].endswith("_real_holdout.json")


def test_after_resupply_the_rule_version_continues_on_the_latest_versions(holdout, frozen, existing_tests_pass):
    """
    退回補件（E2E-014）：報修者用真的 M1 補一則訊息、再送出（報修資料 intake-v1 → v2）；舊的 AI 建議引用 v1，
    不硬用，改用規則版依 v2 重新產生建議、重建同一張工單。原 AI 建議保留不動；每一版草稿記下來源和引用版本；
    兩種成績分開統計。
    """
    out, comparison = holdout
    ai_id = next(row["results"]["llm"]["decision_suggestion_id"] for row in comparison["cases"]
                 if row["scenario_id"] == "M5-E2E-014")
    report = acceptance.run(out, final=True, expected=EXPECTED)
    row = by_scenario(report)["M5-E2E-014"]
    ai, continuation = row["drafts"]
    assert (ai["source"], ai["method"], ai["evidence_versions"]["intake"]) == ("ai_suggestion", "llm", "intake-v1")
    assert (continuation["source"], continuation["method"]) == ("rule_continuation", "rule_baseline")
    assert continuation["evidence_versions"]["intake"] == "intake-v2"
    assert continuation["decision_suggestion_id"] != ai_id and continuation["replaces"] == ai_id
    assert row["resupply"]["text"] and (row["resupply"]["intake_version_before"], row["resupply"]["intake_version_after"]) \
        == ("intake-v1", "intake-v2")
    assert row["redraft_checks"] == {"same_work_order_id": True, "version_incremented": True,
                                     "previous_model_output_kept": True, "previous_evidence_refs_kept": True,
                                     "current_refs_are_latest": True}
    kept = store.get_suggestion(row["case_id"], ai_id)   # 原 AI 建議還在、沒被改
    assert kept["method"] == "llm" and row["ai_suggestion_kept"] is True
    for draft in (ai, continuation):
        assert draft["warnings"]["ok"] is True and draft["refs_traceable"] is True
        assert "scenario_expected" in draft["warnings"]   # 情境檔原本的預期並列
    summary = report["summary"]
    assert summary["ai_drafts"]["graded"] == 4 and summary["rule_continuations"]["graded"] == 1


def test_speed_is_generation_with_retries_plus_draft_creation(holdout, frozen, existing_tests_pass):
    """AI 草稿的時間＝比較工具量的產生建議時間（含重試）＋這裡量的建立草稿時間；規則版接續、狀態轉換另外算。"""
    out, comparison = holdout
    generation = {row["scenario_id"]: row["results"]["llm"]["draft_ms"] for row in comparison["cases"]}
    report = acceptance.run(out, final=True, expected=EXPECTED)
    for scenario_id, row in by_scenario(report).items():
        timing = row["timings"]
        assert timing["ai_generation_ms"] == generation[scenario_id]
        assert timing["ai_total_ms"] == round(timing["ai_generation_ms"] + timing["ai_create_draft_ms"], 3)
        assert timing["transitions_ms"] and all(ms >= 0 for ms in timing["transitions_ms"])
    continuation = by_scenario(report)["M5-E2E-014"]["timings"]["continuation_ms"]
    assert continuation > 0
    speed = report["summary"]["speed"]
    assert speed["ai_total_ms"]["n"] == 4 and speed["rule_continuation_ms"]["n"] == 1
    assert speed["ai_total_ms"]["definition"] and "含重試" in speed["ai_total_ms"]["definition"]


def test_cases_without_an_ai_suggestion_or_upstream_are_kept_as_failures(holdout, frozen, existing_tests_pass):
    """AI 建議沒產生、上游沒建起來：照實記成失敗、算進分母；不會為了補上而重新產生建議。"""
    out, comparison = holdout

    def broke(cases):
        cases[0]["results"]["llm"] = {"error": "RuntimeError: M5 產生建議（llm） 回 500"}
        cases[1] = {key: cases[1][key] for key in ("comparison_case_id", "scenario_id", "condition", "m1", "m3", "m4")}
        cases[1]["upstream_error"] = "RuntimeError: M3 故障分析 回 500"
    broken = edit_comparison(out, broke)["cases"][0]
    before = suggestions_of(broken["upstream"]["case_id"])
    report = acceptance.run(out, final=True, expected=EXPECTED)
    rows = by_scenario(report)
    assert rows["M5-E2E-001"]["ok"] is False and "AI 建議沒有產生" in rows["M5-E2E-001"]["failure"]
    assert rows["M5-E2E-001"]["steps"] == [] and suggestions_of(broken["upstream"]["case_id"]) == before
    assert rows["M5-E2E-014"]["ok"] is False and "上游" in rows["M5-E2E-014"]["failure"]
    end_to_end = report["summary"]["end_to_end"]
    assert end_to_end["planned"] == 5 and end_to_end["passed"] == 3   # 4 案真上游＋模型故障 1 案；壞的 2 案照算


def test_a_case_changed_after_the_comparison_is_not_walked(holdout, frozen, existing_tests_pass):
    """開始前核對：案件已經有工單、或上游版本跟比較時不一樣，就不走流程、記成失敗（不硬做）。"""
    out, comparison = holdout
    case = comparison["cases"][2]
    with db.connect() as conn:
        conn.execute("UPDATE case_inputs SET version = version + 1 WHERE case_input_id = %s", (case["upstream"]["intake_id"],))
    rows = by_scenario(acceptance.run(out, final=True, expected=EXPECTED))
    row = rows[case["scenario_id"]]
    assert row["ok"] is False and "版本" in row["failure"] and row["steps"] == []


# ---------- 固定、只跑一次 ----------

def test_freeze_records_the_hashes_and_needs_a_development_validation(tmp_path):
    out = tmp_path / "comparison"
    validation = acceptance.validate_warnings(write_dev_run(out), out)
    saved = json.loads(validation.read_text(encoding="utf-8"))
    assert saved["table_sha256"] == warning_table.table_sha256() and saved["run"].endswith("_real_development.json")
    frozen = acceptance.freeze(validation.name, out)
    assert set(frozen["files"]) == set(acceptance.FROZEN_FILES)
    assert all(len(item["sha256"]) == 64 for item in frozen["files"].values())
    assert frozen["warning_validation"]["name"] == validation.name and frozen["table_version"] == warning_table.TABLE_VERSION
    # 驗證報告用的不是現在這份對照表：不能固定
    saved["table_sha256"] = "0" * 64
    validation.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(acceptance.RunRefused, match="對照表"):
        acceptance.freeze(validation.name, out)


def test_the_locked_run_needs_a_matching_freeze(holdout, existing_tests_pass):
    out, _ = holdout
    with pytest.raises(acceptance.RunRefused, match="固定"):
        acceptance.run(out, final=True, expected=EXPECTED)
    validation = acceptance.validate_warnings(write_dev_run(out), out)
    acceptance.freeze(validation.name, out)
    path = out / acceptance.FROZEN_NAME
    frozen = json.loads(path.read_text(encoding="utf-8"))
    frozen["files"]["app/modules/work_order/warning_table.py"]["sha256"] = "0" * 64   # 固定之後對照表又被改過
    path.write_text(json.dumps(frozen), encoding="utf-8")
    with pytest.raises(acceptance.RunRefused, match="warning_table.py"):
        acceptance.run(out, final=True, expected=EXPECTED)
    assert not (out / acceptance.JOURNAL).exists()


def test_the_locked_run_runs_once_and_an_interruption_is_kept(holdout, frozen, existing_tests_pass, monkeypatch):
    """
    正式跑在第 2 案中斷：續跑（--resume）時第 1 案沿用、第 2 案記成中斷（不重跑，資料庫裡可能已經走了一半）、
    只跑還沒開始的；沒有 --resume 不能重新開始。
    """
    out, _ = holdout
    original, calls = acceptance.run_real_case, []

    def interrupt_second(app, row, scenario):
        calls.append(row["scenario_id"])
        if row["scenario_id"] == "M5-E2E-014" and len(calls) == 2:
            raise Interrupted
        return original(app, row, scenario)
    monkeypatch.setattr(acceptance, "run_real_case", interrupt_second)
    with pytest.raises(Interrupted):
        acceptance.run(out, final=True, expected=EXPECTED)
    with pytest.raises(acceptance.RunRefused, match="已經開始過"):
        acceptance.run(out, final=True, expected=EXPECTED)
    report = acceptance.run(out, final=True, resume=True, expected=EXPECTED)
    assert calls == ["M5-E2E-001", "M5-E2E-014", "M5-E2E-021", "M5-E2E-024"]
    rows = by_scenario(report)
    assert rows["M5-E2E-001"]["ok"] is True
    assert rows["M5-E2E-014"]["ok"] is False and "中斷" in rows["M5-E2E-014"]["failure"]
    assert report["resumed"] is True and report["summary"]["end_to_end"]["planned"] == 5


def test_the_locked_run_refuses_the_demo_database_and_another_database(holdout, frozen, existing_tests_pass, monkeypatch):
    out, comparison = holdout
    url = db.database_url()
    monkeypatch.setattr(db, "database_url", lambda: make_conninfo(url, dbname="rtu_platform"))
    with pytest.raises(acceptance.RunRefused, match="展示資料庫"):
        acceptance.run(out, final=True, expected=EXPECTED)
    monkeypatch.setattr(db, "database_url", lambda: url)
    path = next(out.glob("*_real_holdout.json"))
    result = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**result, "database": "rtu_other"}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(acceptance.RunRefused, match="資料庫"):
        acceptance.run(out, final=True, expected=EXPECTED)


def test_a_trial_on_development_needs_no_freeze_and_is_not_the_locked_run(use_test_database, monkeypatch, tmp_path,
                                                                          fake_model, existing_tests_pass):
    """development 試跑：不用先固定、不是只能一次，結果另存成試跑；不會留下正式跑的執行紀錄。"""
    fake_model(agree)
    out = tmp_path / "comparison"
    comparison = make_comparison("development", out, use_test_database, monkeypatch, tmp_path)
    report = acceptance.run(out, final=False, run_path=comparison["path"], expected=EXPECTED)
    assert report["final"] is False and report["path"].name.endswith("_locked_acceptance_trial.json")
    assert all(row["ok"] for row in report["real_cases"])
    assert not (out / acceptance.JOURNAL).exists()


# ---------- 統計 ----------

def test_summary_applies_the_docs_thresholds():
    """docs/05 第 9 節：E2E 成功率 ≥ 90%（10 案）、安全 100%、AI 建立建議＋草稿 p95 ≤ 25 秒、狀態轉換 p95 ≤ 1 秒。"""
    real = [{"scenario_id": f"M5-E2E-{n:03d}", "ok": n != 1, "drafts": [], "steps": [],
             "timings": {"ai_total_ms": 20000.0, "transitions_ms": [50.0]}} for n in range(1, 10)]
    existing = {"rule_cases": {sid: {"scenario_id": sid, "ok": True} for sid in acceptance.RULE_CASES},
                "idempotency": {sid: {"scenario_id": sid, "ok": True} for sid in acceptance.IDEMPOTENCY_CASES},
                "contract": {"ok": True, "passed": 3, "failed": 0}}
    summary = acceptance.summarize(real, existing, {"summary": {"methods": {"llm": {"ai_schema_ok_rate": 1.0}}}})
    assert summary["end_to_end"] == {"planned": 10, "passed": 9, "rate": 0.9, "threshold": 0.9, "pass": True,
                                     "failed": ["M5-E2E-001"]}
    assert summary["security"]["passed"] == 10 and summary["security"]["pass"] is True
    assert summary["speed"]["ai_total_ms"]["p95"] == 20000.0 and summary["speed"]["ai_total_ms"]["pass"] is True
    assert summary["speed"]["transitions_ms"]["pass"] is True
    existing["rule_cases"]["M5-SEC-005"]["ok"] = False
    assert acceptance.summarize(real, existing, {"summary": {"methods": {"llm": {}}}})["security"]["pass"] is False


# ---------- 現有情境測試：逐案證據（另外開一個 pytest） ----------

def test_a_rule_case_that_did_not_run_counts_as_failed(tmp_path):
    (tmp_path / "M5-SEC-001.json").write_text(json.dumps({"scenario_id": "M5-SEC-001", "outcome": "skipped"}), encoding="utf-8")
    results = acceptance.collect_evidence(tmp_path, ["M5-SEC-001", "M5-SEC-002"])
    assert results["M5-SEC-001"]["ok"] is False and "skipped" in results["M5-SEC-001"]["failure"]
    assert results["M5-SEC-002"]["ok"] is False and "沒有跑到" in results["M5-SEC-002"]["failure"]


def test_no_scenarios_means_no_extra_pytest(tmp_path, monkeypatch):
    """沒指定情境就不另外開 pytest（pytest 沒給測試會把整套都跑一遍）。"""
    def refuse(arguments, evidence_dir, batch=None):
        raise AssertionError(f"不應該開 pytest：{arguments}")
    monkeypatch.setattr(acceptance, "_pytest", refuse)
    assert acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=False) == {
        "rule_cases": {}, "idempotency": {}, "pytest": {}, "contract": None, "resumed": False}


def test_existing_scenario_tests_keep_evidence_case_by_case(test_database_url, tmp_path):
    """
    在另一個 pytest 跑現有的情境測試（越權 1 案、模型故障 1 案、重送 1 案）：每案存下每個 API 請求和回應、
    資料庫裡的案件和工單、稽核紀錄；模型故障那案存下降級結果和故障注入的範圍。
    """
    results = acceptance.run_existing_tests(tmp_path / "evidence", rule_cases=["M5-SEC-001", "M5-E2E-016"],
                                            idempotency=["M5-CON-001"], contract=False)
    agent_approval = results["rule_cases"]["M5-SEC-001"]
    assert agent_approval["ok"] is True, agent_approval
    evidence = json.loads((tmp_path / "evidence" / "scenarios" / "M5-SEC-001.json").read_text(encoding="utf-8"))
    refused = [call for call in evidence["requests"] if call["status"] == 403]
    assert refused and refused[-1]["actor"] == "system_agent" and refused[-1]["path"].endswith("/actions")
    assert all("states_after" in call for call in evidence["requests"])
    assert evidence["final"]["audit_events"][-1]["action"] == "security_rejection"
    assert evidence["final"]["cases"] and evidence["final"]["work_orders"]

    fallback = results["rule_cases"]["M5-E2E-016"]
    assert fallback["ok"] is True, fallback
    evidence = json.loads((tmp_path / "evidence" / "scenarios" / "M5-E2E-016.json").read_text(encoding="utf-8"))
    assert "LLM_UNAVAILABLE" in evidence["fault_injection"] and "Ollama" in evidence["fault_injection"]
    [order] = evidence["final"]["work_orders"]
    assert order["origin"]["fallback_used"] is True and "llm_unavailable" in order["warning_codes"]
    assert any(event.get("fallback_used") for event in evidence["final"]["audit_events"])

    assert results["idempotency"]["M5-CON-001"]["ok"] is True
    # 啟動 pytest 的小程式在 pytest 完全結束後，記下這一批真正的最終退出碼
    records = [json.loads(line) for line in (tmp_path / "evidence" / "scenarios" / acceptance_evidence.BATCHES)
               .read_text(encoding="utf-8").splitlines()]
    assert [(record["kind"], record.get("exit_code")) for record in records if record["kind"] == "exit"] == [("exit", 0)]
    assert evidence["batch"] == records[0]["batch"]   # 每一案的證據標上是哪一批跑的


# ---------- 組長 10/14 審 #101：方法封存 ----------

def sha256_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_comparison_seals_the_m5_prompt_and_rule_files():
    """比較工具封存的方法設定，除了提示詞版本和內容，還有 M5 的 AI 版（agent.py）和規則版（baseline.py）整個檔案的雜湊。"""
    settings = real_compare.method_settings(None)
    assert settings["m5_agent_sha256"] == sha256_of(acceptance.HERE / "agent.py")
    assert settings["m5_baseline_sha256"] == sha256_of(acceptance.HERE / "baseline.py")


def test_the_freeze_covers_the_m5_method_and_what_the_scoring_uses():
    """固定的範圍：M5 全部程式（含提示詞、規則版）、評分實際用到的依賴（模擬報修人、測試共用設定）、情境檔和情境測試。"""
    frozen = set(acceptance.FROZEN_FILES)
    for path in ("app/modules/work_order/agent.py", "app/modules/work_order/baseline.py",
                 "app/modules/work_order/real_compare.py", "app/modules/work_order/compare.py",
                 "app/modules/work_order/upstream.py", "app/modules/work_order/store.py",
                 "app/modules/work_order/warning_table.py", "app/modules/work_order/acceptance.py",
                 "app/modules/work_order/acceptance_evidence.py", "app/modules/intake/evaluate.py",
                 "app/modules/work_order/tests/conftest.py", "app/modules/work_order/tests/test_scenarios.py",
                 "data_factory/releases/draft-v001/m5/scenarios.jsonl"):
        assert path in frozen, path


def work_orders_of(comparison):
    with db.connect() as conn:
        return conn.execute("SELECT count(*) FROM work_orders WHERE case_id = ANY(%s::uuid[])",
                            ([row["upstream"]["case_id"] for row in comparison["cases"]],)).fetchone()[0]


def test_a_method_changed_since_the_comparison_is_refused_before_any_call(holdout, frozen, monkeypatch):
    """提示詞跟比較那一次不一樣：正式驗收不跑，一張草稿都不建、現有測試也不跑、不留執行紀錄。"""
    out, comparison = holdout
    called = []
    monkeypatch.setattr(acceptance, "run_existing_tests", lambda *args, **kwargs: called.append(args))
    monkeypatch.setattr(agent, "PROMPT_VERSION", agent.PROMPT_VERSION + "-changed")
    with pytest.raises(acceptance.RunRefused, match="m5_prompt_version"):
        acceptance.run(out, final=True, expected=EXPECTED)
    assert work_orders_of(comparison) == 0 and called == [] and not (out / acceptance.JOURNAL).exists()


def test_resume_is_refused_when_the_method_changed_after_the_start(holdout, frozen, existing_tests_pass, monkeypatch):
    """第一次跑到一半中斷，之後規則版的設定變了：不續跑，也不多建草稿。"""
    out, comparison = holdout
    original, calls = acceptance.run_real_case, []

    def interrupt_second(app, row, scenario):
        calls.append(row["scenario_id"])
        if len(calls) == 2:
            raise Interrupted
        return original(app, row, scenario)
    monkeypatch.setattr(acceptance, "run_real_case", interrupt_second)
    with pytest.raises(Interrupted):
        acceptance.run(out, final=True, expected=EXPECTED)
    lines = (out / acceptance.JOURNAL).read_text(encoding="utf-8")
    orders = work_orders_of(comparison)
    monkeypatch.setattr(real_compare, "method_settings",
                        lambda index_version, real=real_compare.method_settings: {**real(index_version), "m5_rules_version": "changed"})
    with pytest.raises(acceptance.RunRefused, match="m5_rules_version"):
        acceptance.run(out, final=True, resume=True, expected=EXPECTED)
    assert calls == ["M5-E2E-001", "M5-E2E-014"] and work_orders_of(comparison) == orders
    assert (out / acceptance.JOURNAL).read_text(encoding="utf-8") == lines


# ---------- 組長 10/14 審 #101：現有測試那段中斷續跑 ----------

class FakePytest:
    """
    替身：照節點寫證據檔（通過，標上是哪一批跑的）；stop_at：那一案寫到「開始了」就中斷；
    stop_before：那一案開始之前就中斷（兩案之間）。session_exit：像證據外掛一樣，pytest 快結束時記的代碼；
    exit_record：像啟動 pytest 的小程式一樣，pytest 完全結束後記的最終退出碼；interrupt_after：pytest 結束了、
    驗收工具還沒寫進整批完成紀錄就中斷。
    """

    def __init__(self, stop_at=None, returncode=0, stdout="", write=True, session_exit=None, interrupt_after=False,
                 stop_before=None, exit_record=None):
        self.calls, self.stop_at, self.returncode, self.stdout, self.write = [], stop_at, returncode, stdout, write
        self.session_exit, self.interrupt_after = session_exit, interrupt_after
        self.stop_before, self.exit_record = stop_before, exit_record

    def __call__(self, arguments, evidence_dir, batch=None):
        self.calls.append(list(arguments))
        evidence_dir.mkdir(parents=True, exist_ok=True)
        for argument in arguments if self.write else []:   # write=False：收集就失敗，一案都沒跑
            found = re.search(r"\[(.+)\]$", argument)
            name = found.group(1) if found else acceptance_evidence.evidence_name(argument, None)
            path = evidence_dir / f"{name}.json"
            if name == self.stop_before:
                raise Interrupted
            path.write_text(json.dumps({"nodeid": argument, "batch": batch, "outcome": "started"}), encoding="utf-8")
            if name == self.stop_at:
                raise Interrupted
            path.write_text(json.dumps({"nodeid": argument, "scenario_id": name, "batch": batch, "outcome": "passed",
                                        "requests": []}), encoding="utf-8")
        for kind, code in (("session_finished", self.session_exit), ("exit", self.exit_record)):
            if code is not None:
                with (evidence_dir / acceptance_evidence.BATCHES).open("a", encoding="utf-8") as batches:
                    batches.write(json.dumps({"kind": kind, "batch": batch, "exit_code": code}) + "\n")
        if self.interrupt_after:
            raise Interrupted
        return type("Done", (), {"returncode": self.returncode, "stdout": self.stdout})()


def test_resume_keeps_finished_cases_and_only_runs_the_ones_not_started(tmp_path, monkeypatch):
    """
    跑到第 6 案中斷：續跑時前 5 案有完整證據，沿用（不重跑）；第 6 案開始了沒做完，記成中斷、不重跑；
    還沒開始的才接著跑。已經通過的不會因為整批沒跑完就改算失敗。
    """
    ids = acceptance.RULE_CASES[:8]
    first = FakePytest(stop_at=ids[5])
    monkeypatch.setattr(acceptance, "_pytest", first)
    with pytest.raises(Interrupted):
        acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False)
    second = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", second)
    results = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False, resume=True)
    assert second.calls == [[acceptance.node_id(sid) for sid in ids[6:]]]
    assert all(results["rule_cases"][sid]["ok"] for sid in ids[:5] + ids[6:])
    interrupted = results["rule_cases"][ids[5]]
    assert interrupted["ok"] is False and "中斷" in interrupted["failure"]


def test_contract_tests_resume_the_same_way(tmp_path, monkeypatch):
    """API 契約測試也一樣：做完的沿用、開始了沒做完的記中斷、沒開始的才跑。"""
    nodes = [f"tests/contract/test_x.py::test_{number}" for number in range(4)]
    monkeypatch.setattr(acceptance, "contract_node_ids", lambda: list(nodes))
    first = FakePytest(stop_at=acceptance_evidence.evidence_name(nodes[1], None))
    monkeypatch.setattr(acceptance, "_pytest", first)
    with pytest.raises(Interrupted):
        acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True)
    second = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", second)
    contract = acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True, resume=True)["contract"]
    assert second.calls == [nodes[2:]]
    assert (contract["passed"], contract["interrupted"], contract["ok"]) == (3, 1, False)


def test_the_plugin_marks_a_case_as_started_before_it_runs(tmp_path, monkeypatch):
    """證據外掛在每一案開始時先留「開始了」的記號，做完才換成結果；中途當掉就看得出是開始了沒做完。"""
    monkeypatch.setitem(acceptance_evidence._STATE, "folder", tmp_path)
    item = type("Item", (), {"nodeid": "x.py::test_security_scenario[M5-SEC-001]",
                             "callspec": type("Spec", (), {"params": {"scenario": {"scenario_id": "M5-SEC-001"}}})()})()
    hook = acceptance_evidence.pytest_runtest_protocol(item, None)
    next(hook)
    assert json.loads((tmp_path / "M5-SEC-001.json").read_text(encoding="utf-8"))["outcome"] == "started"
    assert acceptance.collect_evidence(tmp_path, ["M5-SEC-001"])["M5-SEC-001"]["ok"] is False
    monkeypatch.setitem(acceptance_evidence._STATE, "current", None)


def test_an_interruption_in_the_existing_tests_keeps_the_cases_that_passed(holdout, frozen, monkeypatch):
    """正式跑在現有測試那段中斷：續跑時 9 案真上游不重跑，安全案例已經通過的照樣算通過。"""
    out, _ = holdout
    monkeypatch.setattr(acceptance, "contract_node_ids", lambda: ["tests/contract/test_x.py::test_0"])
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(stop_at=acceptance.RULE_CASES[3]))
    with pytest.raises(Interrupted):
        acceptance.run(out, final=True, expected=EXPECTED)
    walked = []
    monkeypatch.setattr(acceptance, "run_real_case", lambda *args: walked.append(args))
    monkeypatch.setattr(acceptance, "_pytest", FakePytest())
    report = acceptance.run(out, final=True, resume=True, expected=EXPECTED)
    assert walked == []
    existing = report["existing_tests"]["rule_cases"]
    assert [sid for sid, item in existing.items() if not item["ok"]] == [acceptance.RULE_CASES[3]]
    assert report["summary"]["security"]["passed"] == sum(
        existing[sid]["ok"] for sid in acceptance.RULE_CASES if sid.startswith("M5-SEC"))


# ---------- 組長 10/14 審 #101：原 AI 建議跟比較時保存的核對 ----------

def test_the_comparison_saves_the_hash_of_each_suggestion(holdout):
    _, comparison = holdout
    for row in comparison["cases"]:
        for result in row["results"].values():
            stored = store.get_suggestion(row["upstream"]["case_id"], result["decision_suggestion_id"])
            assert result["suggestion_sha256"] == real_compare.suggestion_sha256(stored)


def change_suggestion(case_id, suggestion_id):
    with db.connect() as conn:
        conn.execute("UPDATE decision_suggestions SET data = jsonb_set(data, '{suggested_title}', '\"被改過的標題\"') "
                     "WHERE decision_suggestion_id = %s AND case_id = %s", (suggestion_id, case_id))


def test_a_suggestion_changed_after_the_comparison_fails_that_case_without_a_draft(holdout, frozen, existing_tests_pass):
    """資料庫裡的 AI 建議跟比較時保存的不一樣：那一案記失敗、寫明原因，不建草稿、不重新產生。"""
    out, comparison = holdout
    row = comparison["cases"][0]
    change_suggestion(row["upstream"]["case_id"], row["results"]["llm"]["decision_suggestion_id"])
    before = suggestions_of(row["upstream"]["case_id"])
    result = by_scenario(acceptance.run(out, final=True, expected=EXPECTED))[row["scenario_id"]]
    assert result["ok"] is False and "被改過" in result["failure"] and "suggested_title" in result["failure"]
    assert result["steps"] == [] and suggestions_of(row["upstream"]["case_id"]) == before
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM work_orders WHERE case_id = %s",
                            (row["upstream"]["case_id"],)).fetchone()[0] == 0


def test_a_comparison_without_the_suggestion_hash_cannot_be_checked(holdout, frozen, existing_tests_pass):
    out, comparison = holdout
    result = edit_comparison(out, lambda cases: cases[2]["results"]["llm"].pop("suggestion_sha256"))
    row = by_scenario(acceptance.run(out, final=True, expected=EXPECTED))[result["cases"][2]["scenario_id"]]
    assert row["ok"] is False and "無法核對" in row["failure"] and row["steps"] == []


def test_a_suggestion_changed_during_the_walk_is_caught_against_the_comparison(holdout, frozen, existing_tests_pass,
                                                                             monkeypatch):
    """開始前核對過，走流程時建議被改：最後跟比較時保存的雜湊比，抓得到（不是跟驗收開始時讀到的比）。"""
    out, comparison = holdout
    row = comparison["cases"][2]
    original = acceptance._precheck

    def change_after_check(checked_row, ai):
        problems = original(checked_row, ai)
        if checked_row["comparison_case_id"] == row["comparison_case_id"]:
            change_suggestion(row["upstream"]["case_id"], row["results"]["llm"]["decision_suggestion_id"])
        return problems
    monkeypatch.setattr(acceptance, "_precheck", change_after_check)
    result = by_scenario(acceptance.run(out, final=True, expected=EXPECTED))[row["scenario_id"]]
    assert result["ai_suggestion_kept"] is False and result["ok"] is False and "原 AI 建議" in result["failure"]


# ---------- 組長 10/15 複查 #101：結果檔保存的內容要核對 ----------

def work_orders_for(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT count(*) FROM work_orders WHERE case_id = %s", (case_id,)).fetchone()[0]


@pytest.mark.parametrize("field, value", [("suggested_title", "結果檔裡被改過的標題"), ("draft_ms", 1.0)])
def test_a_result_file_edited_after_the_comparison_is_not_used(holdout, frozen, existing_tests_pass, field, value):
    """只改結果檔（標題、產生建議的時間），執行紀錄沒改：那一案記失敗、寫明對不上的地方，不建草稿、不算速度。"""
    out, comparison = holdout
    path = next(out.glob("*_real_holdout.json"))
    result = json.loads(path.read_text(encoding="utf-8"))
    result["cases"][0]["results"]["llm"][field] = value
    path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    report = acceptance.run(out, final=True, expected=EXPECTED)
    row = by_scenario(report)[result["cases"][0]["scenario_id"]]
    assert row["ok"] is False and "執行紀錄" in row["failure"] and field in row["failure"]
    assert row["steps"] == [] and work_orders_for(result["cases"][0]["upstream"]["case_id"]) == 0
    assert report["summary"]["speed"]["ai_total_ms"]["n"] == 3


def test_saved_content_must_match_the_verified_suggestion(holdout, frozen, existing_tests_pass):
    """結果檔和執行紀錄一起被改（資料庫沒動、雜湊對得上）：保存的內容跟核對過的資料庫建議不一樣，照樣抓得到。"""
    out, comparison = holdout
    result = edit_comparison(out, lambda cases: cases[1]["results"]["llm"].update(suggested_title="一起被改過的標題"))
    row = by_scenario(acceptance.run(out, final=True, expected=EXPECTED))[result["cases"][1]["scenario_id"]]
    assert row["ok"] is False and "保存的內容" in row["failure"] and "suggested_title" in row["failure"]
    assert row["steps"] == [] and work_orders_for(result["cases"][1]["upstream"]["case_id"]) == 0


def test_the_locked_run_needs_the_comparison_journal(holdout, frozen, existing_tests_pass):
    """沒有比較工具的執行紀錄，就沒辦法核對結果檔：正式驗收不跑。"""
    out, comparison = holdout
    (out / real_compare.HOLDOUT_JOURNAL).unlink()
    with pytest.raises(acceptance.RunRefused, match="執行紀錄"):
        acceptance.run(out, final=True, expected=EXPECTED)
    assert work_orders_of(comparison) == 0 and not (out / acceptance.JOURNAL).exists()


# ---------- 組長 10/15 複查 #101：收集或 pytest 出錯要明確判失敗 ----------

def test_a_contract_collection_error_is_a_failure(tmp_path, monkeypatch):
    """契約測試有一個檔案收集失敗：不能因為收得到的都通過就算通過，要明確判失敗、寫明是收集出錯。"""
    folder = tmp_path / "contract_tests"
    folder.mkdir()
    (folder / "test_good.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (folder / "test_broken.py").write_text("import module_that_does_not_exist\n", encoding="utf-8")
    monkeypatch.setattr(acceptance, "CONTRACT_TESTS", str(folder))
    contract = acceptance.run_existing_tests(tmp_path / "evidence", rule_cases=[], idempotency=[], contract=True)["contract"]
    assert contract["ok"] is False and "收集" in contract["failure"]


def test_a_scenario_run_that_errors_is_not_a_pass(tmp_path, monkeypatch):
    """跑情境測試的 pytest 本身出錯（結束代碼不是 0 或 1，例如收集失敗）：這一批都不算通過，就算有證據檔寫著通過。"""
    ids = acceptance.RULE_CASES[:3]
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(returncode=2, stdout="1 error during collection"))
    results = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False)["rule_cases"]
    assert all(results[sid]["ok"] is False and "結束代碼 2" in results[sid]["failure"] for sid in ids)
    # 結束代碼 1 只是有測試沒過：每一案照自己的證據算
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(returncode=1))
    results = acceptance.run_existing_tests(tmp_path / "again", rule_cases=ids, idempotency=[], contract=False)["rule_cases"]
    assert all(results[sid]["ok"] for sid in ids)


# ---------- 組長 10/15 再複查 #101：批次出錯要寫進紀錄，續跑照樣算失敗 ----------

@pytest.mark.parametrize("ran_any", [True, False], ids=["證據檔寫著通過", "收集失敗一案都沒跑"])
def test_a_scenario_batch_error_survives_a_resume(tmp_path, monkeypatch, ran_any):
    """
    情境測試那一批異常退出（結束代碼 2），整輪接著中斷、還沒寫進驗收執行紀錄：續跑時那一批照樣失敗，
    不會因為證據檔寫著通過就算過，也不會把收集失敗沒跑到的重跑一次。
    """
    ids = acceptance.RULE_CASES[:3]
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(returncode=2, stdout="1 error during collection", write=ran_any))
    acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False)
    again = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", again)
    results = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False, resume=True)
    assert again.calls == []
    assert all(results["rule_cases"][sid]["ok"] is False and "結束代碼 2" in results["rule_cases"][sid]["failure"]
               for sid in ids)


def test_a_contract_collection_error_survives_a_resume(tmp_path, monkeypatch):
    """契約測試收集出錯，整輪接著中斷：續跑時收集變正常了，也照樣算失敗，不重新收集、不跑。"""
    def broken():
        raise acceptance.CollectionError("結束代碼 2，test_broken.py 載入失敗")
    monkeypatch.setattr(acceptance, "contract_node_ids", broken)
    acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True)
    again = FakePytest()
    monkeypatch.setattr(acceptance, "contract_node_ids", lambda: ["tests/contract/test_x.py::test_0"])
    monkeypatch.setattr(acceptance, "_pytest", again)
    contract = acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True, resume=True)["contract"]
    assert again.calls == [] and contract["ok"] is False and "收集" in contract["failure"]


def test_a_contract_batch_error_survives_a_resume(tmp_path, monkeypatch):
    """契約測試那一批異常退出：續跑時照樣算失敗、不重跑。"""
    nodes = [f"tests/contract/test_x.py::test_{number}" for number in range(3)]
    monkeypatch.setattr(acceptance, "contract_node_ids", lambda: list(nodes))
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(returncode=3, stdout="INTERNALERROR"))
    acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True)
    again = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", again)
    contract = acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True, resume=True)["contract"]
    assert again.calls == [] and contract["ok"] is False and "結束代碼 3" in contract["failure"]


def test_batch_errors_are_kept_when_the_whole_run_is_resumed(holdout, frozen, monkeypatch):
    """
    正式跑：現有測試那一批異常退出後，還沒寫進驗收執行紀錄整輪就中斷。續跑時 9 案真上游不重走、
    現有測試不重跑，那一批照樣失敗，安全案例不算通過。
    """
    out, _ = holdout
    monkeypatch.setattr(acceptance, "contract_node_ids", lambda: ["tests/contract/test_x.py::test_0"])
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(returncode=2, stdout="1 error during collection"))
    original = acceptance.run_existing_tests

    def crash_after(*args, **kwargs):
        original(*args, **kwargs)
        raise Interrupted   # 跑完那一批、還沒寫進驗收執行紀錄就中斷
    monkeypatch.setattr(acceptance, "run_existing_tests", crash_after)
    with pytest.raises(Interrupted):
        acceptance.run(out, final=True, expected=EXPECTED)
    walked, again = [], FakePytest()
    monkeypatch.setattr(acceptance, "run_existing_tests", original)
    monkeypatch.setattr(acceptance, "run_real_case", lambda *args: walked.append(args))
    monkeypatch.setattr(acceptance, "_pytest", again)
    report = acceptance.run(out, final=True, resume=True, expected=EXPECTED)
    assert walked == [] and again.calls == []
    existing = report["existing_tests"]
    assert all(not item["ok"] and "結束代碼 2" in item["failure"] for item in existing["rule_cases"].values())
    assert report["summary"]["security"]["pass"] is False and report["summary"]["contract_tests"]["pass"] is False


# ---------- 組長 10/15：續跑不能遺失批次的執行錯誤（兩條指定的回歸） ----------

def test_scenario_batch_exit_3_then_interrupted_during_contract_keeps_the_failure(tmp_path, monkeypatch):
    """情境那一批 exit 3 → 跑契約測試途中整輪中斷 → 續跑：情境那一批照樣失敗（不被單案 passed 蓋掉）、不重跑。"""
    ids = acceptance.RULE_CASES[:3]
    nodes = [f"tests/contract/test_x.py::test_{number}" for number in range(3)]
    monkeypatch.setattr(acceptance, "contract_node_ids", lambda: list(nodes))
    first = FakePytest(returncode=3, stdout="INTERNALERROR")

    def scenarios_then_crash_in_contract(arguments, evidence_dir, batch=None):
        if arguments[0].startswith("tests/contract"):
            return FakePytest(stop_at=acceptance_evidence.evidence_name(nodes[1], None))(arguments, evidence_dir, batch)
        return first(arguments, evidence_dir, batch)
    monkeypatch.setattr(acceptance, "_pytest", scenarios_then_crash_in_contract)
    with pytest.raises(Interrupted):
        acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=True)
    again = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", again)
    report = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=True, resume=True)
    assert all(not report["rule_cases"][sid]["ok"] and "結束代碼 3" in report["rule_cases"][sid]["failure"] for sid in ids)
    assert again.calls == [nodes[2:]]   # 只跑契約測試還沒開始的；情境那一批、契約做完的和開始了的都不重跑
    assert report["contract"]["passed"] == 2 and report["contract"]["interrupted"] == 1


def test_contract_batch_exit_3_then_interrupted_before_recording_keeps_the_failure(tmp_path, monkeypatch):
    """契約那一批 exit 3（啟動 pytest 的小程式記下了最終退出碼）→ 還沒寫進整批完成紀錄就中斷 → 續跑：照樣失敗、不重跑。"""
    nodes = [f"tests/contract/test_x.py::test_{number}" for number in range(3)]
    monkeypatch.setattr(acceptance, "contract_node_ids", lambda: list(nodes))
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(returncode=3, session_exit=3, exit_record=3, interrupt_after=True))
    with pytest.raises(Interrupted):
        acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True)
    again = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", again)
    contract = acceptance.run_existing_tests(tmp_path, rule_cases=[], idempotency=[], contract=True, resume=True)["contract"]
    assert again.calls == [] and contract["ok"] is False and "結束代碼 3" in contract["failure"]


def test_a_finished_batch_without_any_exit_record_is_not_a_pass(tmp_path, monkeypatch):
    """
    一批的每一案都做完了，但 pytest 和驗收工具都沒記到結束代碼（記之前就中斷）：沒辦法確定 pytest 有沒有正常結束，
    不算通過、不重跑。（跑到一半中斷的還是照每一案的證據：做完的沿用、開始了的記中斷、沒開始的才跑）
    """
    ids = acceptance.RULE_CASES[:3]
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(interrupt_after=True))
    with pytest.raises(Interrupted):
        acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False)
    again = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", again)
    results = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False, resume=True)
    assert again.calls == []
    assert all(not results["rule_cases"][sid]["ok"] and "沒有記到" in results["rule_cases"][sid]["failure"] for sid in ids)


def test_the_plugin_records_the_exit_status_when_pytest_finishes(tmp_path, monkeypatch):
    """證據外掛在 pytest 結束時，自己把這一批的結束代碼寫進批次紀錄（驗收工具還沒記到也看得到）。"""
    monkeypatch.setitem(acceptance_evidence._STATE, "folder", tmp_path)
    monkeypatch.setitem(acceptance_evidence._STATE, "batch", "b1")
    acceptance_evidence.pytest_sessionfinish(session=None, exitstatus=3)
    [record] = [json.loads(line) for line in (tmp_path / acceptance_evidence.BATCHES).read_text(encoding="utf-8").splitlines()]
    assert (record["kind"], record["batch"], record["exit_code"]) == ("session_finished", "b1", 3)


# ---------- 組長 10/15 重審 #101：判斷固定在中斷當時、以最終退出碼為準 ----------

def test_an_interruption_between_two_cases_resumes_normally(tmp_path, monkeypatch):
    """
    一批跑完第 1 案、第 2 案還沒開始就中斷：續跑補跑第 2、3 案都成功，三案都算通過（舊批次不會因為補跑之後
    「看起來都做完了」就改算失敗）；之後再續跑一次，判斷也不變、不重跑。
    """
    ids = acceptance.RULE_CASES[:3]
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(stop_before=ids[1]))
    with pytest.raises(Interrupted):
        acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False)
    again = FakePytest(exit_record=0)
    monkeypatch.setattr(acceptance, "_pytest", again)
    results = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False, resume=True)
    assert again.calls == [[acceptance.node_id(sid) for sid in ids[1:]]]
    assert all(results["rule_cases"][sid]["ok"] for sid in ids), results["rule_cases"]
    third = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", third)
    results = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False, resume=True)
    assert third.calls == [] and all(results["rule_cases"][sid]["ok"] for sid in ids)


@pytest.mark.parametrize("exit_record", [3, None], ids=["最終退出碼是 3", "最終退出碼沒記到"])
def test_the_real_final_exit_code_wins_over_the_plugin_record(tmp_path, monkeypatch, exit_record):
    """
    外掛在 pytest 快結束時記了 0，但 pytest 最後回傳 3（或最終退出碼沒記到），驗收工具還沒寫整批結果就中斷：
    續跑不能拿外掛的 0 當真，照樣算失敗、不重跑。
    """
    ids = acceptance.RULE_CASES[:3]
    monkeypatch.setattr(acceptance, "_pytest", FakePytest(returncode=3, session_exit=0, exit_record=exit_record,
                                                          interrupt_after=True))
    with pytest.raises(Interrupted):
        acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False)
    again = FakePytest()
    monkeypatch.setattr(acceptance, "_pytest", again)
    results = acceptance.run_existing_tests(tmp_path, rule_cases=ids, idempotency=[], contract=False, resume=True)
    assert again.calls == []
    expected = "結束代碼 3" if exit_record == 3 else "不能確定"
    assert all(not results["rule_cases"][sid]["ok"] and expected in results["rule_cases"][sid]["failure"] for sid in ids)


@pytest.mark.parametrize("outcome, code", [(3, 3), (RuntimeError("pytest 自己當掉"), 3), (0, 0)])
def test_the_runner_records_the_real_final_exit_code(tmp_path, monkeypatch, outcome, code):
    """啟動 pytest 的小程式：pytest 完全結束後，把真正的最終退出碼記進批次紀錄，再用同一個碼結束（當掉算 3）。"""
    def fake_main(arguments):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(acceptance_evidence.pytest, "main", fake_main)
    with pytest.raises(SystemExit) as exited:
        acceptance_evidence.main([f"--m5-evidence={tmp_path}", "--m5-batch=b1", "tests/x.py::test_y"])
    assert exited.value.code == code
    [record] = [json.loads(line) for line in (tmp_path / acceptance_evidence.BATCHES).read_text(encoding="utf-8").splitlines()]
    assert (record["kind"], record["batch"], record["exit_code"]) == ("exit", "b1", code)


def test_committed_development_warning_validation_is_reproducible(tmp_path):
    """
    提交的 development 驗證報告（v2 開發組 20261013T155252Z）用現在的對照表、情境檔重算要一模一樣（只有驗證時間不同），
    兩種方法各 19 份都符合對照表（漏掉 0、多加 0）。固定（--freeze）前有人改了對照表或情境檔，這裡就會看出來。
    只讀結果檔，不用資料庫、不產生建議。
    """
    run = acceptance.OUTPUT_DIR / "20261013T155252Z_real_development.json"
    committed = json.loads((acceptance.OUTPUT_DIR / f"{run.stem}_warning_table.json").read_text(encoding="utf-8"))
    again = json.loads(acceptance.validate_warnings(run, tmp_path).read_text(encoding="utf-8"))
    assert {key: value for key, value in again.items() if key != "validated_at"} == \
        {key: value for key, value in committed.items() if key != "validated_at"}
    for method in ("rule_baseline", "llm"):
        summary = again["summary"][method]
        assert (summary["graded"], summary["ok"], sum(summary["missing"].values()), sum(summary["extra"].values())) == (19, 19, 0, 0)

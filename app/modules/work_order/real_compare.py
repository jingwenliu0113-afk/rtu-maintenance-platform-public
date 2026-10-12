"""
M5 工單流程 — 規則版和 AI 版的比較，用真的上游（docs/05 第 9 節；tasks/M5 第 7 步第 3 點、第 8 步；組長 10/12）

compare.py 的上游是依情境的 condition 產生的合成資料；這支改用真的 M1、M3、M4：每個比較案件都在資料庫裡真的建一個
案件，照 M1 的資料集報修、送 M3 真的 LBNL 感測資料、問 M4（正式索引＋Gemma），再用這三筆紀錄讓 M5 兩種方法各產生一次建議。

案件怎麼配（事先定好，select；配好寫進 comparison/real_upstream_cases.json，跑之前提交，跑的時候照檔案、不重新挑）：
- 跟 M5 情境檔的端到端情境一一對應（不含模擬的「模型壞掉」），condition 照情境，照情境編號排序。
- development 用各模組的開發資料：M1 development／validation／selection_pool、M3 validation、M4 development；
  holdout（M5 最後的鎖定驗收）用各模組已經正式跑完的鎖定資料：M1 holdout、M3 test、M4 holdout（組長 10/12）。
- M1：資料集的報修對話，只用報修人的第一句，之後照 M1 的追問由模擬報修人照標準答案回答（跟 M1 評估的
  simulate_followups 一樣）；只用 M1 真的能送出的對話（挑的時候先用 M1 的規則離線跑一次），照編號順序、不重複。
  三種故障 → 資料集故障提示一樣的；normal、low_confidence、rag_insufficient_evidence → normal_or_other；
  missing_data → M1 送出後沒有設備編號（只有設備描述）的；其他 condition 不用沒有設備編號的。
  故障提示一樣的用完了，改取下一個還沒用過、可以送出的對話，原因記在 note。
- M3：LBNL 真的 2 小時時窗（間隔 120 分鐘、風機整段運轉中，跟 M3 評估一樣）。
  三種故障、normal → 標籤一樣的檔案；missing_data、rag_insufficient_evidence → normal 的檔案
  （跟 compare.py 的合成上游一樣，故障分析是正常）；low_confidence → 所有檔案裡 M3（service.analyze，不寫資料庫）
  判斷是低信心的時窗，不看本來的標籤。平均分散取，不要都是同一天連續的幾段：候選時窗照檔案、時間順序排成一列（N 段），
  這個 split 要 n 個案件，第 j 個取第 floor((2j+1)·N／2n) 段（每一等份的中間）；已經被用過就取後面第一個沒用過的。
  記下時窗內容的 SHA-256，跑的時候核對是同一段。
- M4：問「{M1 報修的症狀}，依手冊要先檢查哪些項目？」，帶 M3 的分析（跟主管頁一樣，fault_analysis_id）；
  rag_insufficient_evidence → 改問 M4 題庫同一個 split 裡應該拒答（insufficient_evidence）的題目，照編號順序、不重複。

在正式 Mac 上執行（要先準備：一個空的資料庫，不能用展示資料庫 rtu_platform；跑過 migration＋seed；
建好 M4 正式索引；開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh）：
    python -m app.modules.work_order.real_compare --write-cases          # 配對（只做一次，結果提交；要 M3 的 LBNL 原始檔）
    DATABASE_URL=…/rtu_m5_compare python -m app.modules.work_order.real_compare --split development
    DATABASE_URL=…/rtu_m5_compare python -m app.modules.work_order.real_compare --split holdout --final-holdout   # 只跑一次
結果存在 app/modules/work_order/comparison/<時間>_real_<split>.json。
"""

import argparse
import hashlib
import json
import socket
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from data_factory.common import read_jsonl

from app.common import db, llm
from app.common.errors import ApiError
from app.modules.work_order import agent, compare, store, upstream

ROOT = Path(__file__).resolve().parents[3]
CASES_FILE = Path(__file__).resolve().parent / "comparison" / "real_upstream_cases.json"
OUTPUT_DIR = Path(__file__).resolve().parent / "comparison"
M1_CASES = ROOT / "data_factory/releases/draft-v001/m1/cases.jsonl"
M3_MANIFEST = ROOT / "data_factory/releases/draft-v001/m3/data_manifest.jsonl"
M4_QUESTIONS = ROOT / "data_factory/releases/draft-v001/m4/question_plan.jsonl"
SOURCE_FILES = {"m1_cases": M1_CASES, "m3_manifest": M3_MANIFEST, "m4_questions": M4_QUESTIONS,
                "m5_scenarios": compare.SCENARIOS_FILE}
DEMO_DATABASE = "rtu_platform"
SPLITS = ("development", "holdout")
FAULTS = ("oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias")

# 每個 split 用哪些上游資料（組長 10/12：holdout 用各模組已經正式跑完的鎖定資料）
POOLS = {
    "development": {"m1": ("development", "validation", "selection_pool"), "m3": ("validation",), "m4": ("development",)},
    "holdout": {"m1": ("holdout",), "m3": ("test",), "m4": ("holdout",)},
}
# condition → M1 資料集的故障提示、M3 時窗的標籤（low_confidence 的時窗另外挑；missing_data 的 M1 另外挑）
M1_HINT = {**{fault: fault for fault in FAULTS}, "normal": "normal_or_other", "low_confidence": "normal_or_other",
           "rag_insufficient_evidence": "normal_or_other"}
M3_LABEL = {**{fault: fault for fault in FAULTS}, "normal": "normal", "missing_data": "normal",
            "rag_insufficient_evidence": "normal"}
SYMPTOM_QUESTION = "{symptom}，依手冊要先檢查哪些項目？"

DEFINITIONS = {
    **compare.DEFINITIONS,
    "draft_ms": "產生建議的時間：從送出 M5 產生建議的 API 請求到拿到回應（毫秒，記到小數第 3 位），"
                "含讀上游紀錄、呼叫模型和修復重試、存建議；不含建立草稿。用 TestClient，不經過真的網路。p95 用 nearest-rank。",
    "refs_traceable": "引用追得回去：建議引用的每一筆上游紀錄，用 M5 讀上游的同一套（upstream.get）都查得到、屬於這個案件、"
                      "版本一樣，而且 M1 報修、M3 分析、M4 回答三種都有引用。",
    "ai_schema_ok_rate": "AI 草稿 JSON Schema 合格率（含一次修復）：AI 版最後用模型的輸出（沒有因為輸出不合格改用模板）的比例；"
                         "模型連不上而改用模板的不算進分母。",
}
LIMITATIONS = [
    "M1 的報修只用資料集的第一句，之後由模擬報修人照標準答案回答 M1 的追問（跟 M1 評估的模擬一樣），不是真人對話。",
    "M3 是 LBNL 實驗資料的 2 小時時窗；M4 的問題是用 M1 報修的症狀組成的固定句型，不是主管自己打的問題。",
    "沒有 M2 照片（照片只補說明和警告，不改 AI 的輸入；照片流程另外由端到端測試和 Golden Case 驗證）。",
    "「需要人工修改」仍是依規則判斷的替代指標；主管真的修改比例另外由組長在主管頁審過草稿後計算（組長 10/12）。",
    "只代表這台 Mac、目前的模型、提示詞和各模組版本；不能換算成企業的省時或成本（docs/05 第 9 節）。",
]


class SelectionError(ValueError):
    """上游資料不夠配、或配對檔記的內容跟現在讀到的不一樣：不跑，說明缺什麼。"""


def observations_sha256(observations: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(observations, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def comparison_scenarios(split: str) -> list[dict[str, Any]]:
    """比較用的情境：這個 split 的端到端情境，不含模擬的「模型壞掉」，照情境編號排序。"""
    rows = read_jsonl(compare.SCENARIOS_FILE)
    return sorted((row for row in rows if row["scenario_type"] == "end_to_end" and row["split"] == split
                   and row.get("condition") != "model_unavailable"), key=lambda row: row["scenario_id"])


# ---------- 配對 ----------

def _pick_m1(candidates: list[dict[str, Any]], used: set[str], condition: str) -> dict[str, Any]:
    unused = [case for case in candidates if case["evaluation_case_id"] not in used]
    if condition == "missing_data":
        found = [case for case in unused if case["asset_id_missing"]]
        if not found:
            raise SelectionError("M1：沒有還沒用過、可以送出、又沒有設備編號的報修對話了")
        return {**found[0], "note": None, "reason": "缺資料情境：M1 送出後沒有設備編號（只有設備描述），照編號取第一個沒用過的"}
    with_asset = [case for case in unused if not case["asset_id_missing"]]
    wanted = M1_HINT[condition]
    matching = [case for case in with_asset if case["fault_hint"] == wanted]
    if matching:
        return {**matching[0], "note": None,
                "reason": f"資料集故障提示 {wanted} 跟情境要的一樣，照編號取第一個沒用過、M1 送得出的"}
    if not with_asset:
        raise SelectionError(f"M1：可以送出的報修對話不夠（{condition}）")
    other = with_asset[0]
    note = f"故障提示是 {wanted} 的對話用完了，改取下一個可以送出的（故障提示 {other['fault_hint']}）"
    return {**other, "note": note, "reason": note}


def select(split: str, scenarios: list[dict[str, Any]], sources: Any) -> list[dict[str, Any]]:
    """照上面的規則，替每個情境配一段 M1 報修、一個 M3 時窗、一個 M4 問題。資料不夠就 SelectionError。"""
    pools = POOLS[split]
    m1_candidates = sources.m1_candidates(pools["m1"])
    files = sources.m3_files(pools["m3"])
    refusals = sources.m4_refusals(pools["m4"])
    windows_of: dict[str, list[tuple[str, list[dict[str, Any]]]]] = {}

    def windows(file: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
        if file["archive_member"] not in windows_of:
            windows_of[file["archive_member"]] = sources.m3_windows(file)
        return windows_of[file["archive_member"]]

    def window_kind(condition: str) -> str:
        return "low_confidence" if condition == "low_confidence" else M3_LABEL[condition]

    needed = Counter(window_kind(item["condition"]) for item in scenarios)
    candidates_of: dict[str, list[tuple[dict[str, Any], str, list[dict[str, Any]]]]] = {}

    def candidates(kind: str) -> list[tuple[dict[str, Any], str, list[dict[str, Any]]]]:
        """這一種的候選時窗，照檔案、時間順序排成一列。"""
        if kind not in candidates_of:
            candidates_of[kind] = [(file, window_id, observations) for file in files
                                   if kind == "low_confidence" or file["label"] == kind
                                   for window_id, observations in windows(file)
                                   if kind != "low_confidence" or sources.low_confidence(observations)]
        return candidates_of[kind]

    used_m1: set[str] = set()
    used_windows: set[str] = set()
    used_questions: set[str] = set()
    taken: Counter[str] = Counter()
    cases = []
    prefix = "DEV" if split == "development" else "HOLD"
    for number, item in enumerate(sorted(scenarios, key=lambda row: row["scenario_id"]), 1):
        condition = item["condition"]
        m1 = _pick_m1(m1_candidates, used_m1, condition)
        used_m1.add(m1["evaluation_case_id"])

        kind = window_kind(condition)
        pool = candidates(kind)
        order = taken[kind]
        start = (2 * order + 1) * len(pool) // (2 * needed[kind])
        taken[kind] += 1
        step = next((step for step in range(len(pool)) if pool[(start + step) % len(pool)][1] not in used_windows), None)
        if step is None:
            raise SelectionError("M3：M3 判斷是低信心、還沒用過的時窗不夠" if kind == "low_confidence"
                                 else f"M3：標籤是 {kind}、還沒用過的時窗不夠")
        file, window_id, observations = pool[(start + step) % len(pool)]
        described = "M3 判斷低信心的時窗（不看本來的標籤）" if kind == "low_confidence" else f"標籤 {kind} 的時窗"
        m3_reason = (f"{described}共 {len(pool)} 段，這個 split 要 {needed[kind]} 個，第 {order + 1} 個取第 {start + 1} 段"
                     + (f"（已被用過，改取後面第一個沒用過的第 {(start + step) % len(pool) + 1} 段）" if step else ""))
        used_windows.add(window_id)

        if condition == "rag_insufficient_evidence":
            question = next((question_id for question_id in refusals if question_id not in used_questions), None)
            if question is None:
                raise SelectionError("M4：應該拒答的題目不夠")
            used_questions.add(question)
            m4 = {"question_id": question}
            m4_reason = f"查手冊沒依據情境：題庫 {pools['m4'][0]} 裡應該拒答（insufficient_evidence）的題目，照編號取第一個沒用過的"
        else:
            m4 = {"question_from": "m1_symptom"}
            m4_reason = "用 M1 報修的症狀問「依手冊要先檢查哪些項目」，帶 M3 的分析（跟主管頁一樣）"

        cases.append({
            "comparison_case_id": f"M5-REAL-{prefix}-{number:02d}", "split": split,
            "scenario_id": item["scenario_id"], "condition": condition,
            "m1": {key: m1[key] for key in ("evaluation_case_id", "fault_hint", "asset_id_missing", "note", "reason")},
            "m3": {"archive_member": file["archive_member"], "label": file["label"], "telemetry_window_id": window_id,
                   "observations_sha256": observations_sha256(observations), "reason": m3_reason},
            "m4": {**m4, "reason": m4_reason},
        })
    return cases


# ---------- 真的上游資料 ----------

def _m1_rows() -> dict[str, dict[str, Any]]:
    return {row["evaluation_case_id"]: row for row in read_jsonl(M1_CASES)}


def simulate_m1(case: dict[str, Any]) -> dict[str, Any] | None:
    """用 M1 的規則離線跑一次（第一句＋照追問回答），能送出就回傳 M1 的欄位，不能送出回 None。"""
    from app.modules.intake import evaluate
    from app.modules.intake.draft import IntakeDraft

    truth = case["ground_truth"]["fields"]
    first = next(turn["text"] for turn in case["generation"]["conversation"] if turn["role"] == "reporter")
    draft, sent_at = IntakeDraft(reporter_id="evaluation"), evaluate._sent_at(case)
    draft.apply_message("sim-0", first, sent_at)
    asked = 0
    while draft.asked is not None and asked < evaluate.MAX_SIMULATED_TURNS:
        asked += 1
        draft.apply_message(f"sim-{asked}", evaluate._answer(draft.asked, truth), sent_at)
    return draft.output_fields() if draft.status() == "ready_to_submit" else None


@lru_cache(maxsize=None)
def _frame(local_path: str):
    from app.modules.fault_analysis.pipeline import adapter
    return adapter.load_case_file(adapter.RELEASE_DIR / local_path)


def _windows(archive_member: str, local_path: str) -> list[tuple[str, list[dict[str, Any]]]]:
    from app.modules.fault_analysis.pipeline import adapter
    return [(adapter.window_id(archive_member, start), adapter.to_observations(piece))
            for start, piece in adapter.iter_windows(_frame(local_path), adapter.EVAL_STRIDE_MINUTES)]


def load_window(archive_member: str, window_id: str) -> list[dict[str, Any]]:
    """配對檔記的那個時窗，從 M3 的 LBNL 原始檔重新切出來。"""
    row = next((row for row in read_jsonl(M3_MANIFEST) if row["archive_member"] == archive_member), None)
    if row is None:
        raise SelectionError(f"M3：清冊裡沒有 {archive_member}")
    found = next((observations for found_id, observations in _windows(archive_member, row["local_path"])
                  if found_id == window_id), None)
    if found is None:
        raise SelectionError(f"M3：{archive_member} 切不出時窗 {window_id}")
    return found


class RealSources:
    """select 用的真資料：M1 資料集、M3 清冊和原始檔、M4 題庫。"""

    def m1_candidates(self, splits: tuple[str, ...]) -> list[dict[str, Any]]:
        from app.modules.intake import evaluate

        candidates = []
        for case in sorted(evaluate.load_cases(splits=tuple(splits)), key=lambda row: row["evaluation_case_id"]):
            fields = simulate_m1(case)
            if fields is not None:
                candidates.append({"evaluation_case_id": case["evaluation_case_id"],
                                   "fault_hint": case["fault_hint_for_coverage_only"],
                                   "asset_id_missing": fields["asset_id"] is None})
        return candidates

    def m3_files(self, splits: tuple[str, ...]) -> list[dict[str, Any]]:
        from app.modules.fault_analysis.pipeline import adapter
        return [{"archive_member": row["archive_member"], "label": row["label"], "local_path": row["local_path"]}
                for row in adapter.manifest_rows(set(splits))]

    def m3_windows(self, file: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
        return _windows(file["archive_member"], file["local_path"])

    def low_confidence(self, observations: list[dict[str, Any]]) -> bool:
        from app.modules.fault_analysis import service
        from app.modules.fault_analysis.pipeline import adapter
        record = service.analyze("00000000-0000-4000-8000-000000000000", adapter.DATASET_ID, "selection", observations, [])
        return bool(record["low_confidence"])

    def m4_refusals(self, splits: tuple[str, ...]) -> list[str]:
        return [row["question_id"] for row in sorted(read_jsonl(M4_QUESTIONS), key=lambda row: row["question_id"])
                if row["split"] in splits and row["expected_status"] == "insufficient_evidence"
                and row["annotation_status"] == "approved"]


def write_cases(path: Path = CASES_FILE) -> dict[str, Any]:
    """照規則配好 development、holdout 的案件，寫進配對檔（只做一次；檔案已經有了就不寫）。"""
    if path.exists():
        raise SelectionError(f"配對檔已經有了（{path.name}）：配好就不重新挑，要重配請先跟組長確認再刪掉")
    from app.modules.fault_analysis import service
    from app.modules.fault_analysis.features import FEATURE_VERSION
    from app.modules.fault_analysis.pipeline import adapter
    from app.modules.intake import evaluate
    from app.modules.intake.draft import RULE_VERSION

    sources = RealSources()
    cases = [case for split in SPLITS for case in select(split, comparison_scenarios(split), sources)]
    excluded = {}
    for split in SPLITS:
        pool = {case["evaluation_case_id"] for case in evaluate.load_cases(splits=POOLS[split]["m1"])}
        usable = {case["evaluation_case_id"] for case in sources.m1_candidates(POOLS[split]["m1"])}
        excluded[split] = {"evaluation_case_ids": sorted(pool - usable),
                           "reason": "照 M1 的追問模擬回答後，M1 還是不能送出（needs_information），案件到不了 M5；"
                                     "只看 M1 能不能送出，沒有看 M5 的結果"}
    first = cases[0]["m3"]
    m3_record = service.analyze("00000000-0000-4000-8000-000000000000", adapter.DATASET_ID, first["telemetry_window_id"],
                                load_window(first["archive_member"], first["telemetry_window_id"]), [])
    content = {
        "rules": "見 app/modules/work_order/real_compare.py 開頭；組長 10/12 決定 holdout 用各模組已跑完的鎖定資料",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": {name: {"path": str(source.relative_to(ROOT)), "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
                    for name, source in SOURCE_FILES.items()},
        "versions": {"m1_rule_version": RULE_VERSION, "m3_feature_version": FEATURE_VERSION,
                     "m3_model_version": m3_record["model_version"]},
        "excluded_m1": excluded,
        "cases": cases,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return content


# ---------- 跑 ----------

def _key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())}


def _login(app, account_id: str):
    from fastapi.testclient import TestClient
    browser = TestClient(app)
    browser.post("/api/v1/demo/session", json={"account_id": account_id}).raise_for_status()
    return browser


def _expect(response, status_code: int, what: str):
    if response.status_code != status_code:
        raise RuntimeError(f"{what} 回 {response.status_code}：{response.text[:300]}")
    return response.json()


def _timed(call):
    started = time.perf_counter()
    response = call()
    return response, round((time.perf_counter() - started) * 1000, 3)


def _message(text: str, number: int, sent_at: str) -> dict[str, Any]:
    return {"schema_version": "1.0", "message_id": f"real-compare-{uuid4().hex[:8]}-{number:02d}",
            "reporter_id": "reporter_a", "text": text, "sent_at": sent_at, "channel": "internal_web"}


def build_upstream(app, case: dict[str, Any], observations: list[dict[str, Any]]) -> dict[str, Any]:
    """真的建一個案件：M1 報修並送出 → M3 分析 → M4 查手冊。回傳三筆紀錄的 ID、摘要和各花多久。"""
    from app.modules.fault_analysis.pipeline import adapter
    from app.modules.intake import evaluate

    reporter, supervisor = _login(app, "reporter_a"), _login(app, "supervisor_a")
    m1_case = _m1_rows()[case["m1"]["evaluation_case_id"]]
    truth = m1_case["ground_truth"]["fields"]
    sent_at = evaluate._sent_at(m1_case).isoformat()
    timings: dict[str, float] = {}

    started = time.perf_counter()
    created = _expect(reporter.post("/api/v1/cases", headers=_key()), 201, "M1 建立案件")["data"]
    case_id, intake_id = created["case_id"], created["intake_id"]
    first = next(turn["text"] for turn in m1_case["generation"]["conversation"] if turn["role"] == "reporter")
    reply = _expect(reporter.post(f"/api/v1/cases/{case_id}/intake/messages", json=_message(first, 0, sent_at)),
                    200, "M1 報修第一句")
    followups = 0
    while reply["data"]["next_question_field"] and followups < evaluate.MAX_SIMULATED_TURNS:
        followups += 1
        answer = evaluate._answer(reply["data"]["next_question_field"], truth)
        reply = _expect(reporter.post(f"/api/v1/cases/{case_id}/intake/messages",
                                      json=_message(answer, followups, sent_at)), 200, "M1 回答追問")
    fields = reply["data"]["fields"]
    _expect(reporter.post(f"/api/v1/cases/{case_id}/intake/submit", headers=_key(), json={"confirmed": True}),
            200, "M1 送出報修")
    timings["m1_ms"] = round((time.perf_counter() - started) * 1000, 3)

    analysis, timings["m3_ms"] = _timed(lambda: supervisor.post(
        f"/api/v1/cases/{case_id}/fault-analyses", headers=_key(),
        json={"telemetry_dataset_id": adapter.DATASET_ID, "telemetry_window_id": case["m3"]["telemetry_window_id"],
              "observations": observations, "source_evidence_ids": []}))
    analysis_body = _expect(analysis, 201, "M3 故障分析")
    analysis = analysis_body["data"]

    if "question_id" in case["m4"]:
        question = next(row["question"] for row in read_jsonl(M4_QUESTIONS) if row["question_id"] == case["m4"]["question_id"])
    else:
        question = SYMPTOM_QUESTION.format(symptom=fields["symptom_summary"])
    knowledge, timings["m4_ms"] = _timed(lambda: supervisor.post(
        f"/api/v1/cases/{case_id}/knowledge-queries", headers=_key(),
        json={"query": question, "fault_analysis_id": analysis["fault_analysis_id"]}))
    knowledge_body = _expect(knowledge, 201, "M4 查手冊")
    knowledge = knowledge_body["data"]
    ids = {"intake": intake_id, "fault_analysis": analysis["fault_analysis_id"],
           "knowledge_answer": knowledge["knowledge_answer_id"]}

    return {
        "case_id": case_id, "intake_id": intake_id, "m1_fields": fields, "m1_followups": followups,
        "fault_analysis_id": analysis["fault_analysis_id"],
        "m3": {**{key: analysis.get(key) for key in ("label", "confidence", "low_confidence", "method", "fallback_used")},
               "model_version": analysis_body.get("model_version")},
        "knowledge_answer_id": knowledge["knowledge_answer_id"], "m4_query": question,
        "m4": {**{key: knowledge.get(key) for key in ("answer_status", "method", "fallback_used")},
               "model_version": knowledge_body.get("model_version")},
        # M5 讀到的上游版本（兩種方法都用這同一份）
        "versions": {name: upstream.get(name, record_id, case_id)["version"] for name, record_id in ids.items()},
        "timings_ms": timings,
    }


def _traceable(case_id: str, refs: list[dict[str, Any]]) -> bool:
    try:
        found = [upstream.get(ref["record_type"], ref["id"], case_id) for ref in refs]
    except ApiError:
        return False
    return (all(record["version"] == ref["version"] for record, ref in zip(found, refs))
            and {ref["record_type"] for ref in refs} >= {"intake", "fault_analysis", "knowledge_answer"})


def suggest(app, built: dict[str, Any], method: str) -> dict[str, Any]:
    """用三筆真的紀錄，讓 M5 用一種方法產生建議，記下結果和指標（跟 compare.measure 同樣的欄位）。"""
    supervisor = _login(app, "supervisor_a")
    response, draft_ms = _timed(lambda: supervisor.post(
        f"/api/v1/cases/{built['case_id']}/decision-suggestions",
        json={"intake_id": built["intake_id"], "evidence_ids": [], "fault_analysis_id": built["fault_analysis_id"],
              "knowledge_answer_id": built["knowledge_answer_id"], "method": method}))
    body = _expect(response, 200, f"M5 產生建議（{method}）")
    data = body["data"]
    trace = store.get_suggestion(built["case_id"], data["decision_suggestion_id"]).get("agent_trace") or []
    return {
        "status_code": response.status_code, "decision_suggestion_id": data["decision_suggestion_id"],
        "method": data["method"], "fallback_used": data["fallback_used"], "model_version": body["model_version"],
        "draft_ms": draft_ms,
        "fields_to_complete": compare.count_fields_to_complete(data),
        "fields_needing_edit": compare.fields_needing_edit(data),
        "suggested_title": data["suggested_title"], "suggested_priority": data["suggested_priority"],
        "suggested_actions": data["suggested_actions"], "description": data.get("description"),
        "warning_codes": data["warning_codes"],
        "attempts": len(trace), "first_try_ok": bool(trace) and not trace[0]["error"] and not trace[0]["problems"],
        "evidence_refs": [{key: ref.get(key) for key in ("record_type", "id", "version")} for ref in body["evidence"]],
        "refs_traceable": _traceable(built["case_id"], body["evidence"]),
        "agent_trace": trace,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    done = [row for row in rows if "results" in row]
    summary = compare.summarize(done) if done else {"sample_size": 0, "methods": {}}
    results = [result for row in done for result in row["results"].values()]
    ai = [row["results"]["llm"] for row in done]
    judged = [result for result in ai if result["method"] == "llm" or "llm_output_invalid" in result["warning_codes"]]
    summary.update({
        "failed_cases": [row["comparison_case_id"] for row in rows if "error" in row],
        "refs_traceable_rate": round(sum(result["refs_traceable"] for result in results) / len(results), 3) if results else None,
        "ai_schema_ok_rate": round(sum(result["method"] == "llm" for result in judged) / len(judged), 3) if judged else None,
        "m3_labels": dict(Counter(row["upstream"]["m3"]["label"] for row in done)),
        "m3_low_confidence": sum(bool(row["upstream"]["m3"]["low_confidence"]) for row in done),
        "m4_answer_status": dict(Counter(row["upstream"]["m4"]["answer_status"] for row in done)),
        "m1_substituted": sum(row["m1"]["note"] is not None for row in rows),
    })
    return summary


def run(split: str, cases: list[dict[str, Any]], out_dir: Path = OUTPUT_DIR, final_holdout: bool = False
        ) -> dict[str, Any]:
    """照配對檔跑這個 split 的案件：每個案件真的建上游，兩種方法各產生一次建議。結果寫成一個 JSON 檔。"""
    from app.main import app
    from app.modules.knowledge import index

    windows = {}
    for case in cases:   # 先全部核對時窗，有一個不對就整個不跑（不會跑到一半）
        observations = load_window(case["m3"]["archive_member"], case["m3"]["telemetry_window_id"])
        if observations_sha256(observations) != case["m3"]["observations_sha256"]:
            raise SelectionError(f"{case['comparison_case_id']}：時窗內容跟配對檔記的雜湊不一樣，原始檔可能被換過")
        windows[case["comparison_case_id"]] = observations

    started_at = datetime.now(timezone.utc)
    rows = []
    for case in cases:
        row = {key: case[key] for key in ("comparison_case_id", "scenario_id", "condition", "m1", "m3", "m4")}
        try:
            row["upstream"] = build_upstream(app, case, windows[case["comparison_case_id"]])
            row["results"] = {method: suggest(app, row["upstream"], method) for method in compare.METHODS}
        except Exception as error:   # 記下來、接著跑下一個（holdout 只能跑一次，不能因為一個案件整個重來）
            row["error"] = f"{type(error).__name__}: {error}"
        rows.append(row)
        print(f"{case['comparison_case_id']} {case['condition']}：" + ("出錯 " + row["error"] if "error" in row else
              " ／ ".join(f"{method} {result['draft_ms'] / 1000:.1f} 秒" for method, result in row["results"].items())),
              flush=True)

    with db.connect() as conn:
        index_version = index.active_version(conn)
    url = db.database_url() or ""
    report = {
        "run_at": started_at.isoformat(timespec="seconds"), "split": split, "final_holdout": final_holdout,
        "host": socket.gethostname(), "git_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                     text=True).stdout.strip() or None,
        "database": urlsplit(url).path.lstrip("/") or None, "index_version": index_version,
        "environment": {**compare.collect_environment(check_ollama=True), "llm_digest": llm.ACTIVE_DIGEST,
                        "prompt_version": agent.PROMPT_VERSION},
        "cases_file_sha256": hashlib.sha256(CASES_FILE.read_bytes()).hexdigest() if CASES_FILE.exists() else None,
        "definitions": DEFINITIONS, "limitations": LIMITATIONS,
        "summary": summarize(rows), "cases": rows,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{started_at.strftime('%Y%m%dT%H%M%SZ')}_real_{split}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {**report, "path": path}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="M5 規則版和 AI 版的比較（真的上游）")
    parser.add_argument("--write-cases", action="store_true", help="照規則配好案件，寫進配對檔（只做一次）")
    parser.add_argument("--split", choices=SPLITS)
    parser.add_argument("--final-holdout", action="store_true", help="holdout 是 M5 最後的鎖定驗收，只跑一次")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.write_cases:
        try:
            content = write_cases()
        except SelectionError as error:
            print(f"沒有完成：{error}", file=sys.stderr)
            return 1
        print(f"配好 {len(content['cases'])} 個案件：{CASES_FILE.relative_to(ROOT)}")
        return 0
    if args.split is None:
        print("沒有完成：要指定 --split development 或 --split holdout（或 --write-cases）", file=sys.stderr)
        return 1
    url = db.database_url()
    name = urlsplit(url).path.lstrip("/") if url else None
    if not name:
        print("沒有完成：還沒設定 DATABASE_URL（要指到一個另外開的資料庫）", file=sys.stderr)
        return 1
    if name == DEMO_DATABASE:
        print(f"沒有完成：不能用展示資料庫 {DEMO_DATABASE} 跑，會留下比較用的案件；請另開一個資料庫", file=sys.stderr)
        return 1
    if args.split == "holdout":
        if not args.final_holdout:
            print("沒有完成：holdout 是 M5 最後的鎖定驗收，要加 --final-holdout 明講這是最後一次", file=sys.stderr)
            return 1
        if any(OUTPUT_DIR.glob("*_real_holdout.json")):
            print("沒有完成：已經有 holdout 的結果了，鎖定驗收只能跑一次", file=sys.stderr)
            return 1
    try:
        cases = [case for case in json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"] if case["split"] == args.split]
        report = run(args.split, cases, OUTPUT_DIR, final_holdout=args.final_holdout)
    except (OSError, SelectionError) as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    summary = report["summary"]
    print(f"{args.split}：{summary['sample_size']} 個案件、出錯 {len(summary['failed_cases'])} 個｜"
          f"引用追得回去 {summary['refs_traceable_rate']}｜AI 合格率 {summary['ai_schema_ok_rate']}｜"
          f"結果 {report['path'].relative_to(ROOT)}")
    return 0 if not summary["failed_cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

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
結果存在 app/modules/work_order/comparison/<時間>_real_<split>.json；每個案件做完就先寫進執行紀錄（<…>.journal.jsonl）。

保護（組長 10/13 審 #90）：
- 資料庫名稱用 PostgreSQL 自己的解析（URL、keyword 寫法、% 編碼都一樣），沒明確寫或是展示資料庫就不跑；結果只記名稱。
- 跑之前核對配對檔記的來源雜湊、M1／M3 版本、案件跟情境一致、時窗雜湊，有一項不符整輪不跑。
- 鎖定組（--final-holdout）在第一個案件之前就建執行紀錄並鎖住：已經開始過不能重新開始，同時第二個不能跑；
  執行紀錄開頭封存配對清單的雜湊、計畫案件、版本和 M4／M5 方法設定（M5 提示詞、模型 digest、M4 設定與索引），
  續跑前核對，不一樣或缺封存資訊就不續跑（組長 10/13 複查）。
- 每個上游、每一版做完就寫進執行紀錄：中斷了用 --resume，做完的階段照樣沿用；開始了沒做完的記成中斷、
  不重新產生答案；開始過的案件裡還沒開始的那一版也不補跑；只跑還沒開始的案件。
- 兩種方法分開保存：AI 版出錯，規則版已經成功的輸出照樣留著；上游建不起來也記下來，統計不剔除。
- 開跑前檢查（preflight，10/13 v2 試跑踩雷）：M4 的 embedding／reranker 模型檔要在、雜湊要對（不然 M4 會全部退回
  關鍵字版，上游就不是正式的）；Gemma 要開著、Ollama 裡的 digest 要跟選定的一樣（不然 AI 版會全部改用模板）。
  沒過就整輪不跑，一個案件都不建、不寫執行紀錄。
"""

import argparse
import dataclasses
import fcntl
import hashlib
import json
import os
import socket
import statistics
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

from data_factory.common import read_jsonl
from psycopg.conninfo import conninfo_to_dict

from app.common import db, llm
from app.common.errors import ApiError
from app.modules.work_order import agent, baseline, compare, store, upstream

ROOT = Path(__file__).resolve().parents[3]
CASES_FILE = Path(__file__).resolve().parent / "comparison" / "real_upstream_cases.json"
OUTPUT_DIR = Path(__file__).resolve().parent / "comparison"
M1_CASES = ROOT / "data_factory/releases/draft-v001/m1/cases.jsonl"
M3_MANIFEST = ROOT / "data_factory/releases/draft-v001/m3/data_manifest.jsonl"
M4_QUESTIONS = ROOT / "data_factory/releases/draft-v001/m4/question_plan.jsonl"
SOURCE_FILES = {"m1_cases": M1_CASES, "m3_manifest": M3_MANIFEST, "m4_questions": M4_QUESTIONS,
                "m5_scenarios": compare.SCENARIOS_FILE}
DEMO_DATABASE = "rtu_platform"
HOLDOUT_JOURNAL = "real_holdout.journal.jsonl"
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
                         "分母＝用了模型的＋輸出不合格改用模板的；模型連不上而改用模板的另外計數、不算進分母。",
    "planned_cases": "計畫案數：配對檔裡這個 split 的全部案件，一個都不剔除。",
    "generated": "有產生建議：那一種方法的 API 回 200、拿到建議（AI 改用固定模板也算有產生，另外計數）。"
                 "上游建不起來、API 出錯、中斷沒做完的都算沒有產生（not_generated 列出案件）。",
    "metrics_denominator": "時間、需補欄位、修改比例、引用可追溯這些指標只算有產生建議的案件，分母寫在 metrics_denominator；"
                           "不是完整固定組的結果，要跟 planned 一起看。",
    "paired_cases": "兩種方法都有產生建議的案件數（兩版直接比較只看這些）。",
}
LIMITATIONS = [
    "M1 是「資料集第一句＋模擬追問」：第一句是資料集原文，之後 M1 的追問由模擬報修人照標準答案回答（跟 M1 評估的模擬一樣），"
    "不是原始對話逐句重播，也不是真人實驗；M1 自己解析，解析錯的照樣保留。",
    "只比較 M1 能送出（送得到 M5）的案件；送不出的對話列在配對檔 excluded_m1。所以不代表全系統、也不代表 M1 原始對話的成功率。",
    "上游是用資料集組出來的情境，不是同一個現場案件天然成對的觀測；故障提示一樣的對話用完時有改取的配對（配對檔的 note），"
    "不是每一案的語意都完全吻合。",
    "M3 是 LBNL 實驗資料的 2 小時時窗；M4 的問題是用 M1 報修的症狀組成的固定句型，不是主管自己打的問題。",
    "沒有 M2 照片（照片只補說明和警告，不改 AI 的輸入；照片流程另外由端到端測試和 Golden Case 驗證）。",
    "「需要人工修改」仍是依規則判斷的替代指標；主管真的修改比例另外由組長在主管頁審過草稿後計算（組長 10/12）。",
    "只代表這台 Mac、目前的模型、提示詞和各模組版本；不能換算成企業的省時或成本（docs/05 第 9 節）。",
]


class SelectionError(ValueError):
    """上游資料不夠配、或配對檔記的內容跟現在讀到的不一樣：不跑，說明缺什麼。"""


class RunRefused(RuntimeError):
    """保護擋下來：資料庫不對、鎖定組已經開始過或正在跑。"""


def database_name(url: str | None) -> str | None:
    """用 PostgreSQL 自己的解析取得要連的資料庫名稱（URL、keyword 寫法、% 編碼都一樣）；沒寫或解析不了回 None。"""
    if not url:
        return None
    try:
        return conninfo_to_dict(url).get("dbname") or None
    except Exception:   # 連線文字格式不對
        return None


def check_database(url: str | None) -> str:
    """沒明確寫資料庫名稱、或是展示資料庫，就不跑（訊息不帶連線文字，免得印出密碼）。回傳資料庫名稱。"""
    name = database_name(url)
    if not name:
        raise RunRefused("還沒設定 DATABASE_URL，或連線文字沒有明確寫資料庫名稱（要指到另外開的資料庫）")
    if name == DEMO_DATABASE:
        raise RunRefused(f"不能用展示資料庫 {DEMO_DATABASE} 跑，會留下比較用的案件；請另開一個資料庫")
    return name


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def current_sources() -> dict[str, dict[str, str]]:
    """配對要用的資料檔現在的雜湊。"""
    return {name: {"path": str(path.relative_to(ROOT)), "sha256": _sha256(path)} for name, path in SOURCE_FILES.items()}


def current_versions() -> dict[str, str]:
    """配對和上游會用到的模組版本：M1 規則版本、M3 特徵版本、M3 規則檔和模型檔的雜湊。"""
    from app.modules.fault_analysis.features import FEATURE_VERSION
    from app.modules.fault_analysis.model import MODEL_PATH
    from app.modules.intake.draft import RULE_VERSION
    return {"m1_rule_version": RULE_VERSION, "m3_feature_version": FEATURE_VERSION,
            "m3_baseline_rules_sha256": _sha256(MODEL_PATH.parent / "baseline_rules.json"),
            "m3_model_sha256": _sha256(MODEL_PATH)}


def _text_sha256(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def method_settings(index_version: str | None) -> dict[str, Any]:
    """
    會影響這一輪結果的 M4／M5 方法設定：M5 提示詞版本和內容、輸出格式、規則版版本，AI 版（agent.py）和規則版
    （baseline.py）整個檔案的雜湊（輸出檢查、規則表改了也看得出來；組長 10/14 審 #101），語言模型和 digest，
    M4 的索引版本、檢索和重新排序的設定、交給模型的方式、提示詞內容、embedding／reranker 模型、詞彙表、規則版版本。
    第一次開始時封存在執行紀錄，續跑前核對；M5 鎖定驗收（acceptance.py）開始和續跑前也拿來核對。
    """
    from app.modules.knowledge import glossary, models, rag
    from app.modules.knowledge import router as knowledge_router

    return {
        "m5_prompt_version": agent.PROMPT_VERSION,
        "m5_system_prompt_sha256": _text_sha256(agent.SYSTEM_PROMPT),
        "m5_output_schema_sha256": _text_sha256(agent.OUTPUT_SCHEMA),
        "m5_rules_version": baseline.RULES_VERSION,
        "m5_agent_sha256": _sha256(Path(agent.__file__)),
        "m5_baseline_sha256": _sha256(Path(baseline.__file__)),
        "llm_model": llm.ACTIVE_MODEL, "llm_digest": llm.ACTIVE_DIGEST,
        "m4_index_version": index_version,
        "m4_rag_version": rag.RAG_VERSION,
        "m4_retrieval": {"candidates_each": rag.CANDIDATES_EACH, "rrf_k": rag.RRF_K,
                         "rerank_candidates": rag.RERANK_CANDIDATES, "rerank_min_score": rag.RERANK_MIN_SCORE,
                         "support_min_score": rag.SUPPORT_MIN_SCORE, "auto_cite_min_score": rag.AUTO_CITE_MIN_SCORE},
        "m4_llm_settings": dataclasses.asdict(rag.DEFAULT_LLM_SETTINGS),
        "m4_system_prompt_sha256": _text_sha256(rag.SYSTEM_PROMPT),
        "m4_embedding": models.EMBEDDING.version, "m4_reranker": models.RERANKER.version,
        "m4_glossary_version": glossary.GLOSSARY_VERSION,
        "m4_baseline_version": knowledge_router.BASELINE_VERSION,
    }


def preflight() -> None:
    """開跑前檢查：M4 檢索模型檔和雜湊、Gemma 開著且 digest 對。沒過丟 RunRefused（訊息寫怎麼修）。"""
    from app.modules.knowledge import models

    for spec in (models.EMBEDDING, models.RERANKER):
        try:
            models.verify(spec)
        except models.ModelUnavailable as error:
            raise RunRefused(f"M4 的檢索模型不能用（{error.message}）；在這個資料夾跑會讓 M4 全部退回關鍵字版，"
                             f"請在有 data_factory/work/m4_models 的資料夾執行") from None
    try:
        listed = llm.OllamaTransport().get("/api/tags", 5).get("models") or []
    except llm.LLMUnavailable:
        raise RunRefused("Gemma 沒開：請先執行 sh evaluation/llm_bakeoff/serve_ollama_local.sh") from None
    digests = {item.get("digest") for item in listed if item.get("name") == llm.ACTIVE_MODEL}
    if llm.ACTIVE_DIGEST not in digests:
        raise RunRefused(f"Ollama 裡的 {llm.ACTIVE_MODEL} digest 跟選定的不一樣（要 {llm.ACTIVE_DIGEST[:12]}…），不跑")


def verify_fixed(content: dict[str, Any], cases: list[dict[str, Any]], expected: list[dict[str, Any]]) -> None:
    """跑之前核對：來源雜湊、模組版本跟配對時一樣，案件跟這個 split 的情境一一對應。有一項不符整輪不跑。"""
    problems = [f"來源 {name} 的檔案跟配對時不一樣（{info['path']}）"
                for name, info in current_sources().items() if (content.get("sources") or {}).get(name) != info]
    recorded = content.get("versions") or {}
    problems += [f"版本 {key}：配對時是 {recorded.get(key)}，現在是 {value}"
                 for key, value in current_versions().items() if recorded.get(key) != value]
    if [(case["scenario_id"], case["condition"]) for case in cases] != [
            (item["scenario_id"], item["condition"]) for item in expected]:
        problems.append("配對清單跟這個 split 的情境對不上（少了、多了或 condition 不同）")
    if len({case["comparison_case_id"] for case in cases}) != len(cases):
        problems.append("配對清單有重複的案件編號")
    if problems:
        raise SelectionError("；".join(problems) + "。整輪不跑")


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
    from app.modules.intake import evaluate

    sources = RealSources()
    cases = [case for split in SPLITS for case in select(split, comparison_scenarios(split), sources)]
    excluded = {}
    for split in SPLITS:
        pool = {case["evaluation_case_id"] for case in evaluate.load_cases(splits=POOLS[split]["m1"])}
        usable = {case["evaluation_case_id"] for case in sources.m1_candidates(POOLS[split]["m1"])}
        excluded[split] = {"evaluation_case_ids": sorted(pool - usable),
                           "reason": "照 M1 的追問模擬回答後，M1 還是不能送出（needs_information），案件到不了 M5；"
                                     "只看 M1 能不能送出，沒有看 M5 的結果"}
    content = {
        "rules": "見 app/modules/work_order/real_compare.py 開頭；組長 10/12 決定 holdout 用各模組已跑完的鎖定資料",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": current_sources(),
        "versions": current_versions(),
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


def suggestion_sha256(data: dict[str, Any]) -> str:
    """一份決策建議（資料庫裡存的內容）的雜湊：產生當下記進結果檔，鎖定驗收開始前拿來核對有沒有被改過。"""
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def suggest(app, built: dict[str, Any], method: str) -> dict[str, Any]:
    """用三筆真的紀錄，讓 M5 用一種方法產生建議，記下結果和指標（跟 compare.measure 同樣的欄位）。"""
    supervisor = _login(app, "supervisor_a")
    response, draft_ms = _timed(lambda: supervisor.post(
        f"/api/v1/cases/{built['case_id']}/decision-suggestions",
        json={"intake_id": built["intake_id"], "evidence_ids": [], "fault_analysis_id": built["fault_analysis_id"],
              "knowledge_answer_id": built["knowledge_answer_id"], "method": method}))
    body = _expect(response, 200, f"M5 產生建議（{method}）")
    data = body["data"]
    stored = store.get_suggestion(built["case_id"], data["decision_suggestion_id"])
    trace = stored.get("agent_trace") or []
    return {
        "status_code": response.status_code, "decision_suggestion_id": data["decision_suggestion_id"],
        "method": data["method"], "fallback_used": data["fallback_used"], "model_version": body["model_version"],
        "draft_ms": draft_ms,
        "fields_to_complete": compare.count_fields_to_complete(data),
        "fields_needing_edit": compare.fields_needing_edit(data),
        "suggested_title": data["suggested_title"], "suggested_priority": data["suggested_priority"],
        "suggested_actions": data["suggested_actions"], "description": data.get("description"),
        "safety_notes": data.get("safety_notes"), "suggestion_sha256": suggestion_sha256(stored),
        "warning_codes": data["warning_codes"],
        "attempts": len(trace), "first_try_ok": bool(trace) and not trace[0]["error"] and not trace[0]["problems"],
        "evidence_refs": [{key: ref.get(key) for key in ("record_type", "id", "version")} for ref in body["evidence"]],
        "refs_traceable": _traceable(built["case_id"], body["evidence"]),
        "agent_trace": trace,
    }


def _result(row: dict[str, Any], method: str) -> dict[str, Any] | None:
    """這個案件這種方法有產生建議就回傳結果；上游沒建起來、出錯、中斷都回 None。"""
    result = (row.get("results") or {}).get(method)
    return None if result is None or "error" in result else result


def _method_summary(rows: list[dict[str, Any]], method: str) -> dict[str, Any]:
    results = [result for row in rows if (result := _result(row, method))]
    summary: dict[str, Any] = {
        "planned": len(rows), "generated": len(results),
        "not_generated": [row["comparison_case_id"] for row in rows if not _result(row, method)],
        "metrics_denominator": len(results),
    }
    if results:
        times = [result["draft_ms"] for result in results]
        summary.update({
            "fields_to_complete_total": sum(result["fields_to_complete"] for result in results),
            "fields_to_complete_mean": round(statistics.mean(result["fields_to_complete"] for result in results), 2),
            "draft_ms_p50": round(statistics.median(times), 3), "draft_ms_p95": compare._p95(times), "draft_ms_max": max(times),
            "fields_needing_edit_ratio": round(sum(len(result["fields_needing_edit"]) for result in results)
                                               / (len(results) * len(store.EDITABLE_FIELDS)), 3),
            "fallback_used": sum(bool(result["fallback_used"]) for result in results),
            "refs_traceable_rate": round(sum(bool(result["refs_traceable"]) for result in results) / len(results), 3),
        })
    if method == "llm":
        used = sum(result["method"] == "llm" for result in results)
        invalid = sum("llm_output_invalid" in result["warning_codes"] for result in results)
        summary.update({
            "ai_used": used, "output_invalid": invalid,
            "model_unreachable": sum("llm_unavailable" in result["warning_codes"] for result in results),
            "ai_schema_ok_rate": round(used / (used + invalid), 3) if used + invalid else None,
            "first_try_ok": sum(bool(result["first_try_ok"]) for result in results),
        })
    return summary


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """統計：計畫的案件一個都不剔除；各方法寫成功／失敗幾案和指標的分母。"""
    built = [row["upstream"] for row in rows if row.get("upstream")]
    return {
        "planned_cases": len(rows),
        "upstream_failed": [row["comparison_case_id"] for row in rows if "upstream_error" in row],
        "methods": {method: _method_summary(rows, method) for method in compare.METHODS},
        "paired_cases": sum(all(_result(row, method) for method in compare.METHODS) for row in rows),
        "m3_labels": dict(Counter(upstream["m3"]["label"] for upstream in built)),
        "m3_low_confidence": sum(bool(upstream["m3"]["low_confidence"]) for upstream in built),
        "m4_answer_status": dict(Counter(upstream["m4"]["answer_status"] for upstream in built)),
        "m1_substituted": sum((row.get("m1") or {}).get("note") is not None for row in rows),
    }


INTERRUPTED = "上次執行中斷在這一步（可能已經產生過答案），鎖定組不重跑、不重新產生"
NOT_STARTED = "上次執行在這個案件中斷，這一版還沒開始；鎖定組只續跑還沒開始的案件，這一版不補跑"


def pairing_fingerprint(content: dict[str, Any], split: str) -> str:
    """這一輪用的配對清單（來源雜湊、版本、這個 split 的案件）的雜湊：第一次開始時封存，續跑時核對。"""
    sealed = {"sources": content.get("sources"), "versions": content.get("versions"),
              "cases": [case for case in content["cases"] if case["split"] == split]}
    return hashlib.sha256(json.dumps(sealed, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _run_case(app, case: dict[str, Any], observations: list[dict[str, Any]], row: dict[str, Any], log) -> None:
    """
    建上游，再兩種方法分開產生建議；每一步開始、做完都馬上用 log 寫進執行紀錄。
    哪一步出錯就記在那一步，已經成功的照樣留著。
    """
    case_id = case["comparison_case_id"]
    try:
        upstream_record = build_upstream(app, case, observations)
    except Exception as error:   # 上游建不起來，M5 沒辦法跑：記下來，統計算兩版都沒產生
        row["upstream_error"] = f"{type(error).__name__}: {error}"
        log({"kind": "upstream_error", "comparison_case_id": case_id, "error": row["upstream_error"]})
        return
    row["upstream"] = upstream_record
    log({"kind": "upstream", "comparison_case_id": case_id, "upstream": upstream_record})
    row["results"] = {}
    for method in compare.METHODS:
        log({"kind": "method_started", "comparison_case_id": case_id, "method": method})
        try:
            result = suggest(app, upstream_record, method)
        except Exception as error:   # 一版出錯不影響另一版
            result = {"error": f"{type(error).__name__}: {error}"}
        row["results"][method] = result
        log({"kind": "method", "comparison_case_id": case_id, "method": method, "result": result})


def _resumed_row(row: dict[str, Any], lines: list[dict[str, Any]]) -> None:
    """上次開始了卻沒做完的案件：做完的階段照執行紀錄放回去；開始了沒做完的記成中斷；沒開始的那一版不補跑。"""
    upstream_error = next((line for line in lines if line["kind"] == "upstream_error"), None)
    upstream_line = next((line for line in lines if line["kind"] == "upstream"), None)
    if upstream_error:
        row["upstream_error"] = upstream_error["error"]
        return
    if upstream_line is None:
        row["upstream_error"] = "建上游時" + INTERRUPTED + "（M4 可能已經用模型產生過回答）"
        return
    row["upstream"] = upstream_line["upstream"]
    row["results"] = {}
    for method in compare.METHODS:
        done = next((line for line in lines if line["kind"] == "method" and line["method"] == method), None)
        started = any(line["kind"] == "method_started" and line["method"] == method for line in lines)
        row["results"][method] = done["result"] if done else {"error": INTERRUPTED if started else NOT_STARTED}


def _check_sealed(header: dict[str, Any], content: dict[str, Any], split: str, cases: list[dict[str, Any]],
                  settings: dict[str, Any]) -> None:
    """續跑前核對：這次的配對清單、計畫案件、版本、M4／M5 方法設定，跟第一次開始時封存在執行紀錄開頭的一樣。"""
    sealed = {key: header.get(key) for key in ("pairing_sha256", "planned", "versions", "method_settings")}
    if header.get("kind") != "header" or any(value is None for value in sealed.values()):
        raise RunRefused("執行紀錄缺少第一次開始時封存的資訊（配對清單雜湊、計畫案件、版本、M4／M5 方法設定），"
                         "不知道第一次用的是哪一份、哪一套設定，不能續跑")
    changed = [name for name, same in (
        ("配對清單的雜湊", sealed["pairing_sha256"] == pairing_fingerprint(content, split)),
        ("計畫案件", sealed["planned"] == [case["comparison_case_id"] for case in cases]),
        ("模組版本", sealed["versions"] == current_versions())) if not same]
    different = sorted(key for key in set(sealed["method_settings"]) | set(settings)
                       if sealed["method_settings"].get(key) != settings.get(key))
    if different:
        changed.append("方法設定（" + "、".join(different) + "）")
    if changed:
        raise RunRefused("跟第一次開始時封存的不一樣：" + "、".join(changed)
                         + "；換過配對清單或方法設定不能續跑，免得前後兩段的結果混在一起")


def _scrub(text: str) -> str:
    """寫進檔案前，把連線密碼遮掉（萬一錯誤訊息裡有）。"""
    password = (conninfo_to_dict(db.database_url() or "") if database_name(db.database_url()) else {}).get("password")
    return text.replace(password, "***") if password else text


def _append(journal, line: dict[str, Any]) -> None:
    journal.write(_scrub(json.dumps(line, ensure_ascii=False)) + "\n")
    journal.flush()
    os.fsync(journal.fileno())


def _progress(row: dict[str, Any]) -> str:
    if "upstream_error" in row:
        return "上游沒建起來 " + row["upstream_error"]
    return " ／ ".join(f"{method} 出錯" if "error" in result else f"{method} {result['draft_ms'] / 1000:.1f} 秒"
                      for method, result in row["results"].items())


def run(split: str, content: dict[str, Any], out_dir: Path = OUTPUT_DIR, final_holdout: bool = False, resume: bool = False,
        expected: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """
    照配對檔跑這個 split：每個案件真的建上游，兩種方法各產生一次建議。
    跑之前先核對（資料庫、時窗雜湊、來源雜湊、版本、案件跟情境一致），有一項不符整輪不跑、什麼都不建。
    每個案件的上游、每一版開始和做完都馬上寫進執行紀錄；續跑時先核對第一次封存的配對清單，做完的沿用、
    開始了沒做完的記成中斷。全部做完再寫結果檔。expected：預期的情境（預設是這個 split 的比較用情境）。
    """
    from app.main import app
    from app.modules.knowledge import index

    check_database(db.database_url())
    with db.connect() as conn:   # 實際連到的資料庫再確認一次
        database = conn.execute("SELECT current_database()").fetchone()[0]
        index_version = index.active_version(conn)
    if database == DEMO_DATABASE:
        raise RunRefused(f"不能用展示資料庫 {DEMO_DATABASE} 跑")
    if index_version is None:
        raise RunRefused("這個資料庫還沒建好 M4 索引（方法設定要記下用的是哪一版索引）；請先建正式索引")
    preflight()   # M4 檢索模型、Gemma 版本：沒過就整輪不跑
    settings = method_settings(index_version)
    if resume and not final_holdout:
        raise RunRefused("只有鎖定組（--final-holdout）可以用 --resume")

    cases = [case for case in content["cases"] if case["split"] == split]
    windows = {}
    for case in cases:   # 先全部核對，有一個不對就整個不跑（不會跑到一半）
        observations = load_window(case["m3"]["archive_member"], case["m3"]["telemetry_window_id"])
        if observations_sha256(observations) != case["m3"]["observations_sha256"]:
            raise SelectionError(f"{case['comparison_case_id']}：時窗內容跟配對檔記的雜湊不一樣，原始檔可能被換過")
        windows[case["comparison_case_id"]] = observations
    verify_fixed(content, cases, comparison_scenarios(split) if expected is None else expected)
    if final_holdout and any(out_dir.glob("*_real_holdout.json")):
        raise RunRefused("已經有 holdout 的結果了，鎖定驗收只能跑一次")

    now = datetime.now(timezone.utc)
    journal_path = out_dir / (HOLDOUT_JOURNAL if final_holdout else f"{now.strftime('%Y%m%dT%H%M%SZ')}_real_{split}.journal.jsonl")
    if resume and not journal_path.exists():
        raise RunRefused("沒有鎖定組的執行紀錄，不能用 --resume")
    out_dir.mkdir(parents=True, exist_ok=True)
    with journal_path.open("a+", encoding="utf-8") as journal:
        try:   # 鎖住執行紀錄到跑完；程式中斷時系統會自動放開
            fcntl.flock(journal, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunRefused("另一個鎖定組正在跑（執行紀錄被鎖住），不能同時跑兩個") from None
        journal.seek(0)
        previous = [json.loads(line) for line in journal.read().splitlines() if line.strip()]
        if previous and not resume:
            raise RunRefused("鎖定組已經開始過（有執行紀錄），不能重新開始；中斷了要用 --resume 接著跑還沒開始的案件")
        if previous:
            header = previous[0]
            _check_sealed(header, content, split, cases, settings)   # 在任何建案或模型呼叫之前
        else:
            header = {"kind": "header", "run_at": now.isoformat(timespec="seconds"), "split": split,
                      "final_holdout": final_holdout, "planned": [case["comparison_case_id"] for case in cases],
                      "pairing_sha256": pairing_fingerprint(content, split), "versions": content.get("versions"),
                      "method_settings": settings,
                      "cases_file_sha256": _sha256(CASES_FILE) if CASES_FILE.exists() else None}
            _append(journal, header)
        finished = {line["row"]["comparison_case_id"]: line["row"] for line in previous if line.get("kind") == "finished"}
        lines_of: dict[str, list[dict[str, Any]]] = {}
        for line in previous[1:]:
            if line.get("comparison_case_id"):
                lines_of.setdefault(line["comparison_case_id"], []).append(line)

        rows = []
        for case in cases:
            case_id = case["comparison_case_id"]
            if case_id in finished:   # 上次已經做完：沿用，不重跑
                rows.append(finished[case_id])
                continue
            row = {key: case[key] for key in ("comparison_case_id", "scenario_id", "condition", "m1", "m3", "m4")}
            if case_id in lines_of:   # 上次開始了卻沒做完：做完的沿用，沒做完的記成中斷，不重新產生
                _resumed_row(row, lines_of[case_id])
            else:
                _append(journal, {"kind": "started", "comparison_case_id": case_id})
                _run_case(app, case, windows[case_id], row, lambda line: _append(journal, line))
            _append(journal, {"kind": "finished", "comparison_case_id": case_id, "row": row})
            rows.append(row)
            print(f"{case_id} {case['condition']}：{_progress(row)}", flush=True)

        report = {
            "run_at": header.get("run_at"), "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "split": split, "final_holdout": final_holdout, "resumed": bool(previous), "journal": journal_path.name,
            "host": socket.gethostname(), "git_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                                                       text=True).stdout.strip() or None,
            "database": database, "index_version": index_version,
            "environment": {**compare.collect_environment(check_ollama=True), "llm_digest": llm.ACTIVE_DIGEST,
                            "prompt_version": agent.PROMPT_VERSION},
            "cases_file_sha256": header.get("cases_file_sha256"), "pairing_sha256": header.get("pairing_sha256"),
            "method_settings": header.get("method_settings"),
            "sources": content.get("sources"),
            "versions": content.get("versions"),
            "definitions": DEFINITIONS, "limitations": LIMITATIONS,
            "summary": summarize(rows), "cases": rows,
        }
        stamp = datetime.fromisoformat(header["run_at"]).strftime("%Y%m%dT%H%M%SZ") if header.get("run_at") else \
            now.strftime("%Y%m%dT%H%M%SZ")
        path = out_dir / f"{stamp}_real_{split}.json"
        path.write_text(_scrub(json.dumps(report, ensure_ascii=False, indent=2)) + "\n", encoding="utf-8")
    return {**report, "path": path}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="M5 規則版和 AI 版的比較（真的上游）")
    parser.add_argument("--write-cases", action="store_true", help="照規則配好案件，寫進配對檔（只做一次）")
    parser.add_argument("--split", choices=SPLITS)
    parser.add_argument("--final-holdout", action="store_true", help="holdout 是 M5 最後的鎖定驗收，只跑一次")
    parser.add_argument("--resume", action="store_true", help="鎖定組中斷後接著跑還沒開始的案件（不重跑、不重新產生答案）")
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
    try:
        check_database(db.database_url())
        if args.split == "holdout":
            if not args.final_holdout:
                raise RunRefused("holdout 是 M5 最後的鎖定驗收，要加 --final-holdout 明講這是最後一次")
            if any(OUTPUT_DIR.glob("*_real_holdout.json")):
                raise RunRefused("已經有 holdout 的結果了，鎖定驗收只能跑一次")
        content = json.loads(CASES_FILE.read_text(encoding="utf-8"))
        report = run(args.split, content, OUTPUT_DIR, final_holdout=args.final_holdout, resume=args.resume)
    except (OSError, SelectionError, RunRefused) as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    summary = report["summary"]
    methods = "｜".join(f"{method} 產生 {item['generated']}／{item['planned']}" for method, item in summary["methods"].items())
    print(f"{args.split}：計畫 {summary['planned_cases']} 案、上游沒建起來 {len(summary['upstream_failed'])} 案｜{methods}｜"
          f"結果 {report['path'].relative_to(ROOT)}")
    failed = summary["upstream_failed"] or any(item["not_generated"] for item in summary["methods"].values())
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

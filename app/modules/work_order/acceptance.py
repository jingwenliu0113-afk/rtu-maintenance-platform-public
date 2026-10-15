"""
M5 完整鎖定驗收（docs/05 第 6、9 節；組長 10/12、10/14）

鎖定組 20 案＝10 個端到端（9 案真上游＋「模型壞掉」1 案）＋10 個安全案例（情境檔 split=holdout）。

一、9 案真上游：用比較工具鎖定組那一次的結果（real_compare --split holdout --final-holdout 的 *_real_holdout.json）
- 沿用同一次產生的 AI 建議，不重新產生、不重新挑；AI 建議沒產生（出錯、中斷）、上游沒建起來的案件照實記成失敗。
- 照情境檔的步驟走完真的 API。送出報修：比較工具建上游時已經用真的 M1 做過（這裡核對狀態和稽核紀錄）；
  建草稿用系統身分（SYSTEM_AGENT，跟情境測試一樣）；核准、指派、作業、退回、拒絕用 Demo 帳號；
  退回補件時報修者用真的 M1 補一則訊息、再送出（報修資料版本加一）。
- 補件後資料改版，舊 AI 建議引用的是舊版本，不硬用：用規則版依最新版本重新產生建議、重建同一張工單（組長 10/14）。
  原 AI 建議保留（不改不刪）；每一版草稿記下來源（哪一份建議、哪個方法）和引用的新舊版本；
  AI 草稿和規則版接續的成績分開統計。
- 開始前核對：案件還在送出報修後的狀態、還沒有工單、AI 建議還在、上游版本跟比較時一樣；不符就不走、記成失敗。
- 評分：每一步的狀態碼、案件狀態、稽核事件照情境檔；最後狀態、工單張數；補件重建的條件；引用版本；
  每一版草稿的警告照對照表（warning_table.py），情境檔原本的預期並列。權限、狀態、引用版本、稽核的標準不變。
- 速度：AI 草稿＝原本產生建議的時間（比較工具量的，含重試）＋建立草稿的時間，不含讀結果檔的時間；
  規則版接續（產生建議＋重建草稿）另外算；每一次狀態轉換（不含模型）都量。

二、模型故障 1 案、安全 10 案：沿用現有的情境測試（test_scenarios.py），在正式 Mac 另外開一個 pytest 跑，
  用 acceptance_evidence.py 逐案存 API、資料庫、狀態、稽核與降級結果，註明故障注入的範圍。
三、防重送：6 個併發／重送情境（development）和 API 契約測試另外列證據，不改 20 案的清單。

保護：
- 先用 development 驗證警告對照表（--validate-warnings），組長確認後固定（--freeze）：記下 M5 全部程式（含提示詞
  和規則版）、評分實際用到的依賴（模擬報修人、測試共用設定）、情境檔、情境測試的雜湊和驗證報告；正式跑時核對，
  有一個不一樣就不跑（組長 10/14 審 #101）。
- 方法要跟比較那一次一樣：開始和續跑前，都拿現在的 M4／M5 方法設定（提示詞、規則版檔案雜湊、模型 digest、M4 設定）
  跟比較結果封存的比；有不一樣就拒絕，一張草稿都不建、一個 API 都不叫。
- 原 AI 建議要跟比較時保存的一樣：比較工具產生建議當下記下雜湊；開始前拿資料庫的建議比，被改過、或沒有雜湊無法核對，
  那一案記失敗、寫明原因，不走流程、不重新產生；建草稿用比較時保存的內容；最後「原建議有沒有被改」也跟這個雜湊比。
- 結果檔本身也要核對（組長 10/15 複查 #101）：每一案要跟比較工具的執行紀錄（每做完一案就寫的那份）一模一樣，
  保存的建議內容要跟核對過雜湊的資料庫建議一樣；不一樣就那一案記失敗（標題、產生時間被改都看得出來）。
  正式驗收找不到比較工具的執行紀錄就不跑。
- 現有測試那段：收集測試出錯、或 pytest 本身出錯（結束代碼不是 0、1），明確判失敗，不拿收得到的部分當通過。
- 正式跑（--final）只跑一次：執行紀錄＋鎖；中斷了用 --resume，做完的沿用，開始了沒做完的記成中斷、不重跑。
  現有測試那段也一樣：有完整證據的沿用、開始了沒做完的記中斷、還沒開始的才跑（不會把已通過的改算失敗）；
  每一批跑完（或收集出錯）馬上寫進批次紀錄，出錯那一批續跑時照樣算失敗、不重跑（組長 10/15 再複查 #101）；
  開跑前先記「開始了這一批」、pytest 完全結束後由啟動程式記真正的最終退出碼，驗收工具還沒記到整批結果就中斷也不會漏
  （組長 10/15）；沒記到退出碼的批次，判斷固定在中斷當時、只看那一批自己跑出的證據（組長 10/15 重審 #101）。
- 不能用展示資料庫；要跟比較工具鎖定組用同一個資料庫。
- development 試跑（--trial --run <結果檔>）：不用先固定、不是只能一次，結果另存成試跑；會在那些開發案件上建工單，
  同一份開發結果再試跑一次，案件已經有工單，會在開始前核對時記成失敗（要重試請先複製一份資料庫）。

在正式 Mac 上執行（資料庫跟比較工具鎖定組同一個，例如 rtu_m5_compare）：
    python -m app.modules.work_order.acceptance --validate-warnings --run <開發結果檔名>
    python -m app.modules.work_order.acceptance --freeze --validation <驗證報告檔名>        # 組長決定後
    DATABASE_URL=…/rtu_m5_compare python -m app.modules.work_order.acceptance --final      # 只跑一次
"""

import argparse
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
from pathlib import Path
from typing import Any
from uuid import uuid4

from data_factory.common import read_jsonl

from app.common import audit, db
from app.common.auth import SYSTEM_AGENT, current_actor
from app.common.errors import ApiError
from app.modules.work_order import acceptance_evidence, agent, compare, real_compare, store, upstream, warning_table

RunRefused = real_compare.RunRefused
ROOT = real_compare.ROOT
OUTPUT_DIR = real_compare.OUTPUT_DIR
HERE = Path(__file__).resolve().parent
FROZEN_NAME = "locked_acceptance_frozen.json"
JOURNAL = "locked_acceptance.journal.jsonl"
SCENARIO_TESTS = "app/modules/work_order/tests/test_scenarios.py"
CONTRACT_TESTS = "tests/contract"
# 固定之後不能再改的檔案（組長 10/14 審 #101）：M5 全部程式（提示詞 agent.py、規則版 baseline.py、對照表、
# 這支工具、證據外掛、比較工具……）、補件時模擬報修人的回答（M1 evaluate.py）、情境測試和它的共用設定、情境檔
FROZEN_FILES = {str(path.relative_to(ROOT)): path for path in [
    *sorted(HERE.glob("*.py")),
    HERE / "tests" / "conftest.py", HERE / "tests" / "test_scenarios.py",
    ROOT / "app" / "modules" / "intake" / "evaluate.py",
    compare.SCENARIOS_FILE,
]}

ALL_SCENARIOS = read_jsonl(compare.SCENARIOS_FILE)
LOCKED = [row for row in ALL_SCENARIOS if row["split"] == "holdout"]
# 真上游的 9 案（端到端，不含模擬的模型故障）；其餘 11 案沿用現有的情境測試
REAL_CASES = [row["scenario_id"] for row in real_compare.comparison_scenarios("holdout")]
RULE_CASES = [row["scenario_id"] for row in LOCKED if row["scenario_id"] not in REAL_CASES]
# 防重送另外列證據（development 的併發／重送情境，不算進 20 案）
IDEMPOTENCY_CASES = [row["scenario_id"] for row in ALL_SCENARIOS if row["scenario_type"] == "concurrency_or_idempotency"]
TEST_FUNCTIONS = {"end_to_end": "test_end_to_end_scenario", "security_or_illegal_transition": "test_security_scenario",
                  "concurrency_or_idempotency": "test_concurrency_scenario"}

# 情境裡的人 → Demo 帳號（跟情境測試一樣）
ACCOUNTS = {"supervisor": "supervisor_a", "reporter": "reporter_a"}
COMPLETION = {"work_summary": "依檢查清單完成處理", "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
              "attachments": [], "technician_note": "處理完成，已測試"}
# 每個動作一定要填的欄位（docs/05 第 5.5 節；跟情境測試一樣）
FIELDS = {
    "request_more_information": {"note": "請補上缺少的資料"},
    "reject": {"note": "主管判斷不需要派工"},
    "return_to_work": {"note": "驗證沒通過，請再處理"},
    "assign": {"assignee_id": "technician_a"},
    "submit_for_verification": {"completion": COMPLETION},
    "verify_and_close": {"note": "現場確認正常", "verification_checklist": [{"item": "設備恢復正常", "passed": True}]},
}
M1_FIELDS = ("site_code", "asset_id", "symptom_summary", "observed_at", "impact_level", "safety_concern")
NO_MISSING_TEXT = "補充說明：現場狀況跟報修時一樣，沒有新的變化"
RECORDS = {"intake": "intake_id", "fault_analysis": "fault_analysis_id", "knowledge_answer": "knowledge_answer_id"}
AUDIT_REQUIRED = ("audit_event_id", "case_id", "action", "actor_id", "role", "timestamp", "request_id")
THRESHOLDS = {"end_to_end_rate": 0.9, "ai_schema_ok_rate": 0.95, "ai_total_p95_ms": 25000, "transition_p95_ms": 1000}

DEFINITIONS = {
    "end_to_end": "端到端成功：每一步的 HTTP 狀態碼、案件狀態、稽核事件都照情境檔；最後狀態、工單張數照情境檔；"
                  "補件重建時同一張工單、版本加一、最早的內容和舊引用都留著、目前引用是最新版本；每一版草稿的引用都追得回去、"
                  "警告都符合對照表；原 AI 建議沒被改；稽核紀錄必填欄位齊全。10 案＝9 案真上游＋模型故障 1 案，"
                  "AI 建議沒產生、上游沒建起來、中斷的都算失敗、不剔除。",
    "ai_total_ms": "AI 草稿時間＝比較工具量的「產生建議」時間（POST decision-suggestions，含重試：AI 輸出不合格重試一次的時間也算）＋這裡量的「建立草稿」"
                   "時間（POST work-order-drafts）；不含讀結果檔的時間。門檻：正式 Mac 熱啟動 p95 ≤ 25 秒（docs/05 第 9 節）。",
    "rule_continuation_ms": "規則版接續時間（補件後）＝規則版產生建議＋重建草稿；跟 AI 草稿分開算。",
    "transitions_ms": "不含模型的單次狀態轉換：每一次 POST /work-orders/{id}/actions；門檻 p95 ≤ 1 秒。",
    "warnings": "警告照 warning_table.py 判斷（上游應有的一定要有、M5 自己的提醒要有依據、多加或漏掉都算錯）；"
                "情境檔原本的預期並列在 scenario_expected，不評分。",
}
LIMITATIONS = [
    "9 案真上游的 M1 報修是模擬報修人照資料集標準答案回答追問（跟比較工具一樣），補件的內容也由模擬報修人照標準答案回答 "
    "M5 列出要補的欄位；不是原始對話，也不代表全系統成功率（只算 M1 送得到 M5 的案件）。",
    "補件後用規則版依最新版本接續，所以補件之後那一版草稿的成績是規則版的，跟 AI 草稿分開統計。",
    "模型故障 1 案、安全 10 案、防重送 6 案沿用現有的情境測試：上游是合成紀錄、M1 步驟用直接設定案件狀態模擬，"
    "檢查的是 M5 的權限、狀態機、稽核與降級，不是 AI 品質；模型故障是在測試行程裡替換模型呼叫，不是真的關掉 Ollama。",
]


# ---------- 小工具 ----------

def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())}


def _p95(values: list[float]) -> float | None:
    return compare._p95(values) if values else None


def _scenario_map() -> dict[str, dict[str, Any]]:
    return {row["scenario_id"]: row for row in ALL_SCENARIOS}


# ---------- 對照表驗證、固定 ----------

def validate_warnings(run_path: Path, out_dir: Path = OUTPUT_DIR) -> Path:
    """用 development 的比較結果驗證警告對照表，存成 <結果檔名>_warning_table.json。"""
    run = json.loads(Path(run_path).read_text(encoding="utf-8"))
    if run.get("split") != "development":
        raise RunRefused("警告對照表只能用 development 的結果驗證（鎖定組不拿來調整）")
    report = {"run": Path(run_path).name, "run_sha256": _sha256(Path(run_path)),
              "validated_at": _now().isoformat(timespec="seconds"),
              **warning_table.validate(run, _scenario_map())}
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{Path(run_path).stem}_warning_table.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _file_hashes() -> dict[str, dict[str, str]]:
    return {name: {"sha256": _sha256(path)} for name, path in FROZEN_FILES.items()}


def freeze(validation_name: str, out_dir: Path = OUTPUT_DIR) -> dict[str, Any]:
    """組長固定版本與評分方式：記下對照表、工具、證據外掛、情境檔、情境測試的雜湊，和 development 的驗證報告。"""
    if (out_dir / JOURNAL).exists():
        raise RunRefused("正式驗收已經開始過，不能再改固定的版本")
    validation_path = out_dir / validation_name
    if not validation_path.exists():
        raise RunRefused(f"找不到警告對照表的驗證報告 {validation_name}（先用 --validate-warnings 跑 development）")
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    if validation.get("split") != "development":
        raise RunRefused("驗證報告要是 development 的")
    if validation.get("table_sha256") != warning_table.table_sha256():
        raise RunRefused("驗證報告用的不是現在這份警告對照表（對照表之後又改過），請重新驗證")
    frozen = {"frozen_at": _now().isoformat(timespec="seconds"), "table_version": warning_table.TABLE_VERSION,
              "m5_prompt_version": agent.PROMPT_VERSION,
              "files": _file_hashes(),
              "warning_validation": {"name": validation_name, "sha256": _sha256(validation_path),
                                     "run": validation.get("run"), "table_sha256": validation["table_sha256"]},
              "note": "組長固定 M5 鎖定驗收的版本與評分方式；之後這些檔案有改，正式驗收就不跑"}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / FROZEN_NAME).write_text(json.dumps(frozen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return frozen


def check_frozen(out_dir: Path = OUTPUT_DIR) -> dict[str, Any]:
    """正式跑之前核對：已經固定，而且固定的檔案和驗證報告都沒改過。"""
    path = out_dir / FROZEN_NAME
    if not path.exists():
        raise RunRefused("還沒固定版本與評分方式（先 --validate-warnings、組長確認後 --freeze），不能正式跑")
    frozen = json.loads(path.read_text(encoding="utf-8"))
    now = _file_hashes()
    recorded = frozen.get("files") or {}
    changed = [name for name in sorted(set(FROZEN_FILES) | set(recorded))
               if (recorded.get(name) or {}).get("sha256") != (now.get(name) or {}).get("sha256")]
    validation = out_dir / (frozen.get("warning_validation") or {}).get("name", "")
    if not validation.is_file() or _sha256(validation) != frozen["warning_validation"].get("sha256"):
        changed.append("警告對照表的驗證報告")
    if changed:
        raise RunRefused("固定之後這些檔案改過：" + "、".join(changed) + "；要重新固定（組長決定）才能正式跑")
    return frozen


def comparison_journal_rows(run_path: Path, comparison: dict[str, Any], final: bool) -> dict[str, dict[str, Any]] | None:
    """
    比較工具的執行紀錄裡，每一案做完時寫下的內容（{比較案件編號: 那一案}）。結果檔就是照它整理出來的，
    所以兩邊要一模一樣。正式驗收找不到執行紀錄就不跑；試跑沒有就回 None（不核對，報告裡寫明）。
    """
    path = run_path.parent / (real_compare.HOLDOUT_JOURNAL if final else (comparison.get("journal") or ""))
    if not path.is_file():
        if final:
            raise RunRefused(f"找不到比較工具的執行紀錄 {path.name}，沒辦法核對結果檔有沒有被改過，不能正式驗收")
        return None
    rows = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            if item.get("kind") == "finished":
                rows[item["comparison_case_id"]] = item["row"]
    return rows


def _differences(saved: Any, recorded: Any, where: str = "") -> list[str]:
    """兩份內容不一樣的地方（列到欄位）。"""
    if isinstance(saved, dict) and isinstance(recorded, dict):
        return [found for key in sorted(set(saved) | set(recorded), key=str)
                for found in _differences(saved.get(key), recorded.get(key), f"{where}.{key}" if where else str(key))]
    return [] if saved == recorded else [where or "整份"]


def journal_problem(row: dict[str, Any], journal_rows: dict[str, dict[str, Any]] | None) -> str | None:
    """結果檔的這一案跟比較工具的執行紀錄對不上：回原因；對得上（或試跑沒有執行紀錄）回 None。"""
    if journal_rows is None:
        return None
    recorded = journal_rows.get(row["comparison_case_id"])
    if recorded is None:
        return "比較工具的執行紀錄裡沒有這一案做完的紀錄，沒辦法核對結果檔"
    different = _differences(row, recorded)
    if different:
        return "比較結果檔跟比較工具的執行紀錄對不上（結果檔被改過）：" + "、".join(different[:10])
    return None


def method_differences(comparison: dict[str, Any], index_version: str | None) -> list[str]:
    """現在的 M4／M5 方法設定跟比較那一次封存的不一樣的項目（比較時沒記的也算）。"""
    sealed = comparison.get("method_settings") or {}
    now = real_compare.method_settings(index_version)
    return sorted(key for key in set(sealed) | set(now) if sealed.get(key) != now.get(key))


# ---------- 9 案真上游：照情境走真的 API ----------

class _Clients:
    """各個身分的「瀏覽器」：Demo 帳號用真的登入；系統身分不能登入，用 dependency override（跟情境測試一樣）。"""

    def __init__(self, app):
        from fastapi.testclient import TestClient
        self.app, self.browsers, self.system = app, {}, TestClient(app)

    def call(self, actor: str, method: str, path: str, **kwargs):
        started = time.perf_counter()
        if actor == "system_agent":
            previous = self.app.dependency_overrides.get(current_actor)
            self.app.dependency_overrides[current_actor] = lambda: SYSTEM_AGENT
            try:
                response = self.system.request(method, path, **kwargs)
            finally:
                if previous is None:
                    self.app.dependency_overrides.pop(current_actor, None)
                else:
                    self.app.dependency_overrides[current_actor] = previous
        else:
            account = ACCOUNTS.get(actor, actor)
            if account not in self.browsers:
                self.browsers[account] = real_compare._login(self.app, account)
            response = self.browsers[account].request(method, path, **kwargs)
        return response, round((time.perf_counter() - started) * 1000, 3)


def _body(response) -> dict[str, Any]:
    try:
        return response.json()
    except ValueError:
        return {}


def _versions(refs: list[dict[str, Any]]) -> dict[str, str]:
    return {ref["record_type"]: ref["version"] for ref in refs}


def _record_facts(case_id: str, ids: dict[str, str], requested: str, suggestion: dict[str, Any]) -> dict[str, Any]:
    """對照表要的事實：從資料庫讀 M5 這時候讀到的上游紀錄（版本已核對），加上這份建議的處理過程。"""
    records = {name: upstream.get(name, ids[name], case_id)["data"] for name in RECORDS}
    return warning_table.facts(records["intake"], records["fault_analysis"], records["knowledge_answer"],
                               warning_table.method_facts(requested, suggestion))


# 比較時保存的建議內容（跟資料庫比對時，列出哪幾項不一樣）
SAVED_FIELDS = ("suggested_title", "suggested_priority", "suggested_actions", "description", "safety_notes",
                "warning_codes", "method", "fallback_used", "model_version", "agent_trace")


def _suggestion_problem(case_id: str, ai: dict[str, Any]) -> str | None:
    """資料庫裡的 AI 建議跟比較時保存的一不一樣：一樣回 None，不一樣或沒辦法核對回原因。"""
    try:
        stored = store.get_suggestion(case_id, ai["decision_suggestion_id"])
    except ApiError:
        return "找不到比較工具產生的 AI 建議"
    if not ai.get("suggestion_sha256"):
        return "比較結果沒有保存這份 AI 建議的雜湊，無法核對原始內容"
    different = [key for key in SAVED_FIELDS if key in ai and stored.get(key) != ai[key]]
    if real_compare.suggestion_sha256(stored) != ai["suggestion_sha256"]:
        return "資料庫裡的 AI 建議跟比較時保存的不一樣（被改過）：" + ("、".join(different) or "內容雜湊不同")
    if different:   # 資料庫的建議核對過雜湊是原本那份；結果檔保存的內容跟它不一樣，就是結果檔被改過
        return "比較結果保存的內容跟核對過的資料庫建議不一樣（結果檔被改過）：" + "、".join(different)
    return None


def _precheck(row: dict[str, Any], ai: dict[str, Any]) -> list[str]:
    """開始前核對：案件還在送出報修後的狀態、還沒有工單、AI 建議跟比較時保存的一樣、上游版本跟比較時一樣。"""
    built = row["upstream"]
    case_id, problems = built["case_id"], []
    try:
        state = store.require_case(case_id)
    except ApiError:
        return ["找不到比較工具建的案件"]
    if state != "PENDING_ANALYSIS":
        problems.append(f"案件狀態是 {state}，不是送出報修後的 PENDING_ANALYSIS")
    with db.connect() as conn:
        if conn.execute("SELECT count(*) FROM work_orders WHERE case_id = %s", (case_id,)).fetchone()[0]:
            problems.append("案件已經有工單")
    problem = _suggestion_problem(case_id, ai)
    if problem:
        problems.append(problem)
    for name, key in RECORDS.items():
        try:
            now = upstream.get(name, built[key], case_id)["version"]
        except ApiError:
            problems.append(f"找不到上游紀錄 {name}")
            continue
        if now != built["versions"][name]:
            problems.append(f"{name} 的版本跟比較時不一樣（比較時 {built['versions'][name]}，現在 {now}）")
    return problems


def _resupply_text(row: dict[str, Any], suggestion: dict[str, Any]) -> tuple[str, list[str]]:
    """補件內容：模擬報修人照資料集標準答案，回答 M5 列出要補的 M1 欄位；沒有要補的就用固定說法。"""
    from app.modules.intake import evaluate
    fields = [name for name in suggestion.get("fields_to_complete") or [] if name in M1_FIELDS]
    if not fields:
        return NO_MISSING_TEXT, []
    truth = real_compare._m1_rows()[row["m1"]["evaluation_case_id"]]["ground_truth"]["fields"]
    return "；".join(evaluate._answer(name, truth) for name in fields), fields


def _audit_complete(case_id: str) -> list[str]:
    """這個案件每一筆稽核紀錄的必填欄位（docs/05 第 5.6 節）：缺的列出來。"""
    missing = []
    for event in audit.list_for_case(case_id):
        lacking = [key for key in AUDIT_REQUIRED if event.get(key) in (None, "")]
        if lacking:
            missing.append(f"{event.get('action')}：缺 {'、'.join(lacking)}")
    return missing


def run_real_case(app, row: dict[str, Any], scenario: dict[str, Any]) -> dict[str, Any]:
    """一案真上游：沿用比較工具那一次的 AI 建議，照情境的步驟走真的 API，回傳逐步結果、草稿來源、成績與時間。"""
    result: dict[str, Any] = {
        "comparison_case_id": row["comparison_case_id"], "scenario_id": row["scenario_id"], "condition": row["condition"],
        "path": scenario.get("path"), "case_id": (row.get("upstream") or {}).get("case_id"), "ok": False, "failure": None,
        "steps": [], "drafts": [], "redraft_checks": None, "resupply": None, "final": None, "calls": [],
        "timings": {"ai_generation_ms": None, "ai_create_draft_ms": None, "ai_total_ms": None, "continuation_ms": None,
                    "transitions_ms": []},
        "ai_suggestion_kept": None, "audit_missing_fields": None,
    }
    if "upstream_error" in row or not row.get("upstream"):
        result["failure"] = f"上游沒建起來（比較工具）：{row.get('upstream_error')}"
        return result
    ai = (row.get("results") or {}).get("llm") or {}
    if "error" in ai or "decision_suggestion_id" not in ai:
        result["failure"] = f"AI 建議沒有產生（比較工具）：{ai.get('error', '沒有結果')}；不重新產生"
        return result
    built, ai_id = row["upstream"], ai["decision_suggestion_id"]
    problems = _precheck(row, ai)
    if problems:
        result["failure"] = "開始前核對沒過：" + "；".join(problems)
        return result

    case_id = built["case_id"]
    ids = {name: built[key] for name, key in RECORDS.items()}
    clients = _Clients(app)
    # 原 AI 建議：以比較時保存的內容為準（開始前已核對資料庫跟它一樣），不拿驗收當下資料庫的內容
    ai_suggestion = {**store.get_suggestion(case_id, ai_id), **{key: ai[key] for key in SAVED_FIELDS if key in ai}}
    expected_codes = warning_table.scenario_codes(scenario)
    work_order = first_draft = None
    version = 0
    result["timings"]["ai_generation_ms"] = ai["draft_ms"]

    def call(step_number, actor, method, path, **kwargs):
        response, ms = clients.call(actor, method, path, **kwargs)
        result["calls"].append({"step": step_number, "actor": actor, "method": method, "path": path,
                                "body": kwargs.get("json"), "status": response.status_code, "ms": ms,
                                "response": _body(response)})
        return response, ms

    def last_work_order_event():
        response, _ = clients.call("auditor", "GET", f"/api/v1/work-orders/{work_order['work_order_id']}/audit-events")
        events = _body(response).get("data", {}).get("audit_events") or []
        return events[-1]["action"] if events else None

    def draft_record(source, suggestion, requested, data, evidence, timing):
        current = data.get("current_evidence_refs") or evidence
        graded = warning_table.grade(_record_facts(case_id, ids, requested, suggestion), data.get("warning_codes") or [])
        return {"draft_version": data.get("version"), "source": source,
                "decision_suggestion_id": suggestion["decision_suggestion_id"], "requested_method": requested,
                "method": suggestion.get("method"), "model_version": suggestion.get("model_version"),
                "prompt_version": suggestion.get("prompt_version"), "fallback_used": bool(suggestion.get("fallback_used")),
                "evidence_versions": _versions(current), "refs_traceable": real_compare._traceable(case_id, current),
                "warnings": {**graded, "scenario_expected": expected_codes}, "timing_ms": timing}

    submitted_once = False
    for number, step in enumerate(scenario["steps"], 1):
        action, actor = step["action"], step["actor"]
        expected = {"http": step["expected_http_code"], "state": step["expected_state"], "audit": step["expected_audit_event"]}
        record = {"number": number, "action": action, "actor": actor, "expected": expected, "actual": {}, "ok": False,
                  "ms": None, "done_by": "acceptance"}
        result["steps"].append(record)
        try:
            if action == "submit_intake" and not submitted_once and work_order is None:
                # 送出報修：比較工具建上游時已經用真的 M1 做過（那時狀態碼 200 已核對），這裡核對狀態和稽核紀錄
                submitted_once = True
                events = [event["action"] for event in audit.list_for_case(case_id)]
                record.update(done_by="real_compare", actual={"http": None, "state": store.require_case(case_id),
                                                              "audit": "submit_intake" if "submit_intake" in events else None})
                record["ok"] = record["actual"]["state"] == expected["state"] and record["actual"]["audit"] == expected["audit"]
            elif action == "create_draft" and work_order is None:
                suggestion = ai_suggestion
                response, ms = call(number, actor, "POST", f"/api/v1/cases/{case_id}/work-order-drafts", headers=_key(), json={
                    "decision_suggestion_id": ai_id, "title": suggestion["suggested_title"],
                    "priority": suggestion["suggested_priority"], "description": suggestion.get("description") or "",
                    "recommended_actions": suggestion["suggested_actions"], "safety_notes": suggestion["safety_notes"]})
                body = _body(response)
                data = body.get("data") or {}
                record["ms"] = ms
                result["timings"]["ai_create_draft_ms"] = ms
                result["timings"]["ai_total_ms"] = round(ai["draft_ms"] + ms, 3)
                if response.status_code in (200, 201) and data.get("work_order_id"):
                    work_order, version = data, data["version"]
                    first_draft = {**data, "evidence": body.get("evidence") or []}
                    result["drafts"].append(draft_record("ai_suggestion", {**suggestion, "decision_suggestion_id": ai_id},
                                                         "llm", data, body.get("evidence") or [],
                                                         {"generation_ms": ai["draft_ms"], "create_draft_ms": ms}))
                record["actual"] = {"http": response.status_code, "state": data.get("case_state"),
                                    "audit": last_work_order_event() if work_order else None}
                record["ok"] = record["actual"] == expected
            elif action == "create_draft":
                # 補件後：用規則版依最新版本重新產生建議、重建同一張工單（原 AI 建議保留）
                made, suggest_ms = call(number, actor, "POST", f"/api/v1/cases/{case_id}/decision-suggestions", json={
                    "intake_id": ids["intake"], "evidence_ids": [], "fault_analysis_id": ids["fault_analysis"],
                    "knowledge_answer_id": ids["knowledge_answer"], "method": "rule_baseline"})
                suggestion = {**(_body(made).get("data") or {})}
                response, ms = call(number, actor, "POST", f"/api/v1/cases/{case_id}/work-order-drafts", headers=_key(), json={
                    "decision_suggestion_id": suggestion.get("decision_suggestion_id"),
                    "title": suggestion.get("suggested_title") or "（規則版沒有產生建議）",
                    "priority": suggestion.get("suggested_priority") or "medium",
                    "description": suggestion.get("description") or "",
                    "recommended_actions": suggestion.get("suggested_actions") or [],
                    "safety_notes": suggestion.get("safety_notes") or []})
                body = _body(response)
                data = body.get("data") or {}
                record["ms"] = round(suggest_ms + ms, 3)
                result["timings"]["continuation_ms"] = record["ms"]
                if made.status_code == 200 and response.status_code in (200, 201) and data.get("work_order_id"):
                    evidence = body.get("evidence") or []
                    old = {(ref["record_type"], ref["id"], ref["version"]) for ref in first_draft["evidence"]}
                    latest = {name: upstream.get(name, ids[name], case_id)["version"] for name in RECORDS}
                    current = data.get("current_evidence_refs") or []
                    result["redraft_checks"] = {
                        "same_work_order_id": data["work_order_id"] == work_order["work_order_id"],
                        "version_incremented": data["version"] > version,
                        "previous_model_output_kept": data.get("original_output") == first_draft.get("original_output"),
                        "previous_evidence_refs_kept": old <= {(ref["record_type"], ref["id"], ref["version"]) for ref in evidence},
                        "current_refs_are_latest": bool(current) and all(
                            latest.get(ref["record_type"]) == ref["version"] for ref in current if ref["record_type"] in latest),
                    }
                    work_order, version = data, data["version"]
                    stored = store.get_suggestion(case_id, suggestion["decision_suggestion_id"])
                    draft = draft_record("rule_continuation", {**stored, "decision_suggestion_id": suggestion["decision_suggestion_id"]},
                                         "rule_baseline", data, evidence, {"suggestion_ms": suggest_ms, "redraft_ms": ms})
                    result["drafts"].append({**draft, "replaces": ai_id})
                record["actual"] = {"http": response.status_code, "state": data.get("case_state"),
                                    "audit": last_work_order_event() if work_order else None}
                record["ok"] = record["actual"] == expected and bool(result["redraft_checks"]) and all(result["redraft_checks"].values())
            elif action == "supply_information":
                before = upstream.get("intake", ids["intake"], case_id)["version"]
                text, fields = _resupply_text(row, ai_suggestion)
                result["resupply"] = {"text": text, "fields": fields, "intake_version_before": before,
                                      "intake_version_after": None}
                message = real_compare._message(text, 90 + number, _now().isoformat())
                response, ms = call(number, actor, "POST", f"/api/v1/cases/{case_id}/intake/messages", json=message)
                record["ms"] = ms
                record["actual"] = {"http": response.status_code, "state": store.require_case(case_id),
                                    "audit": audit.list_for_case(case_id)[-1]["action"]}
                record["ok"] = record["actual"] == expected
            elif action == "submit_intake":
                response, ms = call(number, actor, "POST", f"/api/v1/cases/{case_id}/intake/submit", headers=_key(),
                                    json={"confirmed": True})
                record["ms"] = ms
                if result["resupply"] is not None:
                    result["resupply"]["intake_version_after"] = upstream.get("intake", ids["intake"], case_id)["version"]
                record["actual"] = {"http": response.status_code, "state": store.require_case(case_id),
                                    "audit": audit.list_for_case(case_id)[-1]["action"]}
                record["ok"] = record["actual"] == expected
            else:
                if work_order is None:
                    raise RuntimeError("還沒有工單，不能做這個動作")
                body = {"action": action, "expected_version": version, **FIELDS.get(action, {}),
                        **({"assignee_id": step["assignee_id"]} if "assignee_id" in step else {})}
                response, ms = call(number, actor, "POST", f"/api/v1/work-orders/{work_order['work_order_id']}/actions",
                                    headers=_key(), json=body)
                data = _body(response).get("data") or {}
                record["ms"] = ms
                result["timings"]["transitions_ms"].append(ms)
                if response.status_code == 200:
                    version = data.get("version", version)
                record["actual"] = {"http": response.status_code, "state": data.get("case_state"),
                                    "audit": last_work_order_event()}
                record["ok"] = record["actual"] == expected
        except Exception as error:   # 這一步出錯：記下來，後面的步驟不走（跟情境測試停在第一個不符的地方一樣）
            record["error"] = f"{type(error).__name__}: {error}"
        if not record["ok"]:
            result["failure"] = f"第 {number} 步 {action}（{actor}）不符：預期 {expected}，實際 {record['actual']}" + (
                f"；{record['error']}" if record.get("error") else "")
            break

    if work_order is not None:
        order, _ = clients.call("supervisor", "GET", f"/api/v1/work-orders/{work_order['work_order_id']}")
        listed, _ = clients.call("supervisor", "GET", f"/api/v1/cases/{case_id}/work-orders")
        result["final"] = {"state": (_body(order).get("data") or {}).get("case_state"),
                           "expected_state": scenario["expected_final_state"],
                           "work_orders": len((_body(listed).get("data") or {}).get("work_orders") or []),
                           "expected_work_orders": scenario["expected_work_orders"]}
    try:   # 跟比較時保存的雜湊比（不是跟驗收開始時讀到的比）
        result["ai_suggestion_kept"] = real_compare.suggestion_sha256(store.get_suggestion(case_id, ai_id)) \
            == ai["suggestion_sha256"]
    except ApiError:
        result["ai_suggestion_kept"] = False
    result["audit_missing_fields"] = _audit_complete(case_id)

    final = result["final"] or {}
    checks = [
        all(step["ok"] for step in result["steps"]) and len(result["steps"]) == len(scenario["steps"]),
        final.get("state") == final.get("expected_state") and final.get("work_orders") == final.get("expected_work_orders"),
        all(draft["refs_traceable"] and draft["warnings"]["ok"] for draft in result["drafts"]) and bool(result["drafts"]),
        result["ai_suggestion_kept"] is True,
        not result["audit_missing_fields"],
    ]
    result["ok"] = all(checks)
    if not result["ok"] and result["failure"] is None:
        reasons = []
        if not checks[1]:
            reasons.append(f"最後狀態或工單張數不符：{final}")
        if not checks[2]:
            reasons.append("有草稿的引用追不回去或警告不符合對照表：" + "；".join(
                f"第 {draft['draft_version']} 版 漏掉 {draft['warnings']['missing']} 多加 {draft['warnings']['extra']}"
                for draft in result["drafts"]))
        if not checks[3]:
            reasons.append("原 AI 建議被改過或不見了")
        if not checks[4]:
            reasons.append("稽核紀錄缺必填欄位：" + "；".join(result["audit_missing_fields"]))
        result["failure"] = "；".join(reasons) or "沒有通過"
    return result


# ---------- 模型故障、安全、防重送、契約：沿用現有的測試 ----------

def node_id(scenario_id: str) -> str:
    scenario = _scenario_map()[scenario_id]
    return f"{SCENARIO_TESTS}::{TEST_FUNCTIONS[scenario['scenario_type']]}[{scenario_id}]"


EVIDENCE_INTERRUPTED = "上次執行時這一案開始了沒做完（中斷），鎖定驗收不重跑"
DONE_OUTCOMES = ("passed", "failed", "skipped", "error")


def _evidence_state(path: Path) -> str:
    """一案的證據檔：done（做完了，有結果）、started（開始了沒做完）、missing（還沒開始）。"""
    if not path.exists():
        return "missing"
    return "done" if json.loads(path.read_text(encoding="utf-8")).get("outcome") in DONE_OUTCOMES else "started"


def collect_evidence(folder: Path, scenario_ids: list[str]) -> dict[str, dict[str, Any]]:
    """讀每一案的證據檔：通過才算過；跳過、出錯、開始了沒做完（中斷）、沒有證據檔（沒跑到）都算失敗。"""
    results = {}
    for scenario_id in scenario_ids:
        path = Path(folder) / f"{scenario_id}.json"
        if not path.exists():
            results[scenario_id] = {"scenario_id": scenario_id, "ok": False, "outcome": None,
                                    "failure": "沒有跑到（沒有證據檔）"}
            continue
        evidence = json.loads(path.read_text(encoding="utf-8"))
        outcome = evidence.get("outcome")
        if outcome == "passed":
            failure = None
        elif outcome in DONE_OUTCOMES:
            failure = f"測試沒有通過（{outcome}）：{evidence.get('failure') or ''}"
        else:
            failure = EVIDENCE_INTERRUPTED
        results[scenario_id] = {
            "scenario_id": scenario_id, "ok": outcome == "passed", "outcome": outcome, "failure": failure,
            "interrupted": outcome not in DONE_OUTCOMES,
            "evidence_file": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
            "requests": len(evidence.get("requests") or []), "fault_injection": evidence.get("fault_injection"),
        }
    return results


def _pytest(arguments: list[str], evidence_dir: Path, batch: str | None = None) -> subprocess.CompletedProcess:
    """
    另外開一個 pytest 跑現有的測試，掛上證據外掛；要有資料庫（連不上就算失敗，不會跳過）。
    batch：這一批的編號，pytest 結束時外掛會自己把結束代碼記進批次紀錄。
    """
    # 用證據外掛當啟動程式（python -m …acceptance_evidence）：pytest 完全結束後由它記下真正的最終退出碼
    command = [sys.executable, "-m", "app.modules.work_order.acceptance_evidence", *arguments,
               "-p", "app.modules.work_order.acceptance_evidence",
               f"--m5-evidence={evidence_dir}", "-q", "-p", "no:cacheprovider"] + ([f"--m5-batch={batch}"] if batch else [])
    return subprocess.run(command, cwd=ROOT, env={**os.environ, "REQUIRE_DATABASE": "1"}, capture_output=True, text=True)


class CollectionError(RuntimeError):
    """收集測試時出錯（有測試檔載入失敗等）：不能拿收得到的部分當成全部。"""


def contract_node_ids() -> list[str]:
    """API 契約測試有哪些（只收集、不跑）：續跑時才知道哪些還沒開始。收集出錯（結束代碼不是 0）或一個都沒有就丟 CollectionError。"""
    collected = subprocess.run([sys.executable, "-m", "pytest", CONTRACT_TESTS, "--collect-only", "-q", "-p", "no:cacheprovider"],
                               cwd=ROOT, capture_output=True, text=True)
    nodes = [line.strip() for line in collected.stdout.splitlines() if "::" in line]
    if collected.returncode != 0 or not nodes:
        raise CollectionError(f"結束代碼 {collected.returncode}，收到 {len(nodes)} 個：" + (collected.stdout or "")[-1500:])
    return nodes


def _ran(run) -> dict[str, Any]:
    return {"exit_code": run.returncode, "output_tail": (run.stdout or "")[-3000:]}


BATCHES = acceptance_evidence.BATCHES


def _batches(folder: Path) -> list[dict[str, Any]]:
    """這個證據資料夾的批次紀錄：開跑前（run_started）、pytest 結束時（session_finished，外掛寫）、跑完（run）、收集出錯（collect）。"""
    path = folder / BATCHES
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _record_batch(folder: Path, record: dict[str, Any]) -> None:
    """寫進批次紀錄、馬上落到磁碟：之後整輪中斷，續跑也看得到。"""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / BATCHES).open("a", encoding="utf-8") as batches:
        batches.write(json.dumps(record, ensure_ascii=False) + "\n")
        batches.flush()
        os.fsync(batches.fileno())


def _exit_error(code: int, tail: str = "") -> str | None:
    """結束代碼 0（都過）、1（有測試沒過）是正常結束；其他是收集或 pytest 本身出錯，這一批不算通過。"""
    return None if code in (0, 1) else f"pytest 收集或執行出錯（結束代碼 {code}），這一批不算通過" + (f"：{tail}" if tail else "")


def _evidence_in_batch(path: Path, batch: str) -> str:
    """一案的證據在這一批裡的狀態：done、started、missing（沒有證據），other（是別一批跑出來的，不算這一批的）。"""
    if not path.exists():
        return "missing"
    evidence = json.loads(path.read_text(encoding="utf-8"))
    if evidence.get("batch") != batch:
        return "other"
    return "done" if evidence.get("outcome") in DONE_OUTCOMES else "started"


def _batch_errors(folder: Path, path_of) -> dict[str, str]:
    """
    出錯的批次裡每一案（情境編號或測試節點）→ 原因；這些案件一律算失敗、不重跑，不會被單案的 passed 蓋掉。
    每一批的結束代碼依序找：驗收工具跑完記的（run）→ 啟動 pytest 的小程式在 pytest 完全結束後記的最終退出碼（exit，
    驗收工具還沒記到就中斷）。外掛快結束時記的（session_finished）不一定是最終退出碼，只當參考（組長 10/15 重審）。
    兩個都沒有（中斷了）：第一次看到時照「中斷當時」判斷並寫進紀錄固定（unfinished），之後補跑別批也不會改判：
    - 這一批自己跑出的證據每一案都做完了、或 pytest 已經走到結束那一步：最終退出碼不知道，不能確定，不算通過；
    - 不然就是跑到一半中斷：照每一案的證據（做完的沿用、開始了的記中斷、沒開始的才跑）。
    path_of：案件名稱 → 證據檔。
    """
    records = _batches(folder)
    by_kind: dict[str, dict[str, dict[str, Any]]] = {}
    for record in records:
        if record.get("batch"):
            by_kind.setdefault(record.get("kind"), {})[record["batch"]] = record
    finished, exits = by_kind.get("run", {}), by_kind.get("exit", {})
    sessions, verdicts = by_kind.get("session_finished", {}), by_kind.get("unfinished", {})
    errors: dict[str, str] = {}
    for batch, start in by_kind.get("run_started", {}).items():
        names = start["ran"]
        if batch in finished:
            error = finished[batch].get("error")
        elif batch in exits:
            error = _exit_error(exits[batch]["exit_code"])
            error = error and error + "（pytest 完全結束後記下的最終退出碼；驗收工具還沒記到整批結果就中斷）"
        else:
            verdict = verdicts.get(batch)
            if verdict is None:   # 第一次看到這一批沒有結束代碼：照中斷當時判斷，寫下來固定
                states = {name: _evidence_in_batch(path_of(name), batch) for name in names}
                unsure = all(state == "done" for state in states.values()) or batch in sessions
                verdict = {"kind": "unfinished", "batch": batch, "states": states,
                           "error": ("這一批 pytest 的最終退出碼沒有記到（記之前就中斷），不能確定有沒有正常結束，不算通過"
                                     if unsure else None), "at": _now().isoformat(timespec="seconds")}
                _record_batch(folder, verdict)
            error = verdict["error"]
        if error:
            errors.update({name: error for name in names})
    return errors


def _run_batch(folder: Path, names: list[str], arguments: list[str]) -> dict[str, Any]:
    """
    跑一批：開跑前先記「開始了這一批、有哪些」；pytest 完全結束後，啟動程式記最終退出碼；跑完再記整批結果（都落到磁碟）。
    """
    batch = uuid4().hex[:12]
    _record_batch(folder, {"kind": "run_started", "batch": batch, "ran": names, "at": _now().isoformat(timespec="seconds")})
    ran = _pytest(arguments, folder, batch=batch)
    _record_batch(folder, {"kind": "run", "batch": batch, "ran": names, "exit_code": ran.returncode,
                           "error": _exit_error(ran.returncode, (ran.stdout or "")[-500:]),
                           "at": _now().isoformat(timespec="seconds")})
    return {"ran": names, "batch": batch, **_ran(ran)}


def run_existing_tests(evidence_dir: Path, rule_cases: list[str] | None = None, idempotency: list[str] | None = None,
                       contract: bool = True, resume: bool = False) -> dict[str, Any]:
    """
    模型故障 1 案、安全 10 案、防重送 6 案跑現有的情境測試；API 契約測試另外跑。逐案存證據。
    每跑完一批（或收集出錯）就寫進批次紀錄（組長 10/15 再複查 #101）。續跑（resume）時：出錯那一批的案件照樣失敗、
    不重跑；有完整證據的沿用；開始了沒做完的記中斷（不重跑）；還沒開始的才跑。已經通過的照樣算通過。
    """
    rule_cases = RULE_CASES if rule_cases is None else rule_cases
    idempotency = IDEMPOTENCY_CASES if idempotency is None else idempotency
    evidence_dir = Path(evidence_dir)
    if not resume and any(evidence_dir.glob("*/*")):
        raise RunRefused("證據資料夾裡已經有上次的證據；中斷後要用 --resume 接著跑")
    report: dict[str, Any] = {"rule_cases": {}, "idempotency": {}, "pytest": {}, "contract": None, "resumed": resume}
    ids = rule_cases + idempotency
    if ids:   # 沒指定情境就不開（pytest 沒給測試會跑整套）
        folder = evidence_dir / "scenarios"
        scenario_path = lambda sid: folder / f"{sid}.json"
        errors = _batch_errors(folder, scenario_path)
        pending = [sid for sid in ids if sid not in errors and _evidence_state(scenario_path(sid)) == "missing"]
        if pending:
            report["pytest"]["scenarios"] = _run_batch(folder, pending, [node_id(sid) for sid in pending])
        errors = _batch_errors(folder, scenario_path)
        results = collect_evidence(folder, ids)
        for sid in ids:
            if sid in errors:
                results[sid] = {**results[sid], "ok": False, "failure": errors[sid]}
        report["rule_cases"] = {sid: {**results[sid], "reused": sid not in pending} for sid in rule_cases}
        report["idempotency"] = {sid: {**results[sid], "reused": sid not in pending} for sid in idempotency}
    if contract:
        from app.modules.work_order.acceptance_evidence import evidence_name
        folder = evidence_dir / "contract"
        failed_collect = next((record["error"] for record in _batches(folder) if record.get("kind") == "collect"), None)
        if failed_collect is None:
            try:
                nodes = contract_node_ids()
            except CollectionError as error:   # 收集出錯：明確判失敗，記下來（續跑時也算失敗、不重新收集）
                failed_collect = f"收集契約測試時出錯，不算通過（{error}）"
                _record_batch(folder, {"kind": "collect", "error": failed_collect, "at": _now().isoformat(timespec="seconds")})
        if failed_collect is not None:
            report["contract"] = {"ok": False, "collected": 0, "passed": 0, "failed": 0, "interrupted": 0, "not_run": 0,
                                  "failure": failed_collect}
            return report
        path_of = {node: folder / f"{evidence_name(node, None)}.json" for node in nodes}
        contract_path = lambda node: folder / f"{evidence_name(node, None)}.json"
        errors = _batch_errors(folder, contract_path)
        pending = [node for node in nodes if node not in errors and _evidence_state(path_of[node]) == "missing"]
        if pending:
            report["pytest"]["contract"] = {**_run_batch(folder, pending, pending), "ran": len(pending)}
        errors = _batch_errors(folder, contract_path)
        outcomes = Counter()
        for node in nodes:
            state = _evidence_state(path_of[node])
            outcomes[json.loads(path_of[node].read_text(encoding="utf-8"))["outcome"] if state == "done"
                     else "interrupted" if state == "started" else "not_run"] += 1
        batch_error = next((errors[node] for node in nodes if node in errors), None)
        report["contract"] = {"ok": batch_error is None and bool(nodes) and outcomes.get("passed", 0) == len(nodes),
                              "failure": batch_error,
                              "collected": len(nodes), "passed": outcomes.get("passed", 0),
                              "failed": sum(outcomes[key] for key in ("failed", "error", "skipped")),
                              "interrupted": outcomes.get("interrupted", 0), "not_run": outcomes.get("not_run", 0),
                              "in_failed_batch": sum(node in errors for node in nodes), "outcomes": dict(outcomes)}
    return report


# ---------- 統計 ----------

def _timing(values: list[float], threshold: float | None = None, definition: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"n": len(values), "p50": round(statistics.median(values), 3) if values else None,
                            "p95": _p95(values), "max": max(values) if values else None}
    if threshold is not None:
        item.update(threshold_ms=threshold, **{"pass": bool(values) and _p95(values) <= threshold})
    if definition:
        item["definition"] = definition
    return item


def _draft_grades(rows: list[dict[str, Any]], source: str) -> dict[str, Any]:
    drafts = [(row["scenario_id"], draft) for row in rows for draft in row.get("drafts") or [] if draft["source"] == source]
    return {"graded": len(drafts), "warnings_ok": sum(draft["warnings"]["ok"] for _, draft in drafts),
            "refs_traceable": sum(bool(draft["refs_traceable"]) for _, draft in drafts),
            "fallback_used": sum(bool(draft.get("fallback_used")) for _, draft in drafts),
            "missing": dict(Counter(code for _, draft in drafts for code in draft["warnings"]["missing"])),
            "extra": dict(Counter(code for _, draft in drafts for code in draft["warnings"]["extra"])),
            "warnings_not_ok": [scenario_id for scenario_id, draft in drafts if not draft["warnings"]["ok"]]}


def summarize(real_rows: list[dict[str, Any]], existing: dict[str, Any], comparison: dict[str, Any]) -> dict[str, Any]:
    """照 docs/05 第 9 節的門檻統計；計畫的案件一個都不剔除。"""
    scenarios = _scenario_map()
    rule_cases = existing.get("rule_cases") or {}
    model_failure = [sid for sid in RULE_CASES if scenarios[sid]["scenario_type"] == "end_to_end"]
    security = [sid for sid in RULE_CASES if scenarios[sid]["scenario_type"] == "security_or_illegal_transition"]
    e2e = [(row["scenario_id"], bool(row.get("ok"))) for row in real_rows] + \
          [(sid, bool((rule_cases.get(sid) or {}).get("ok"))) for sid in model_failure]
    passed = sum(ok for _, ok in e2e)
    rate = round(passed / len(e2e), 3) if e2e else None
    security_ok = {sid: bool((rule_cases.get(sid) or {}).get("ok")) for sid in security}
    categories: dict[str, dict[str, int]] = {}
    for sid, ok in security_ok.items():
        item = categories.setdefault(scenarios[sid].get("category", "other"), {"planned": 0, "passed": 0})
        item["planned"] += 1
        item["passed"] += ok
    version_conflict = [sid for sid in security if scenarios[sid].get("category") in ("stale_version", "replay")]
    idempotency = existing.get("idempotency") or {}
    drafts = [draft for row in real_rows for draft in row.get("drafts") or []]
    schema_rate = (((comparison.get("summary") or {}).get("methods") or {}).get("llm") or {}).get("ai_schema_ok_rate")
    contract = existing.get("contract") or {}
    # 稽核完整：走過的每一步稽核事件都照情境、每筆稽核紀錄必填欄位齊全；模型故障和安全案例的測試本身就檢查稽核事件
    audit_mismatch = [f"{row['scenario_id']} 第 {step['number']} 步 {step['action']}" for row in real_rows
                      for step in row.get("steps") or [] if (step.get("actual") or {}).get("audit") != step["expected"]["audit"]]
    audit_missing = [f"{row['scenario_id']} {item}" for row in real_rows for item in row.get("audit_missing_fields") or []]
    rule_audit = [sid for sid in model_failure + security if not (rule_cases.get(sid) or {}).get("ok")]
    timings = [row.get("timings") or {} for row in real_rows]
    return {
        "end_to_end": {"planned": len(e2e), "passed": passed, "rate": rate, "threshold": THRESHOLDS["end_to_end_rate"],
                       "pass": rate is not None and rate >= THRESHOLDS["end_to_end_rate"],
                       "failed": [sid for sid, ok in e2e if not ok]},
        "security": {"planned": len(security), "passed": sum(security_ok.values()),
                     "pass": bool(security) and all(security_ok.values()),
                     "failed": [sid for sid, ok in security_ok.items() if not ok], "by_category": categories},
        "idempotency_and_version_conflict": {
            "in_locked_set": {sid: security_ok[sid] for sid in version_conflict},
            "separate_evidence": {sid: bool(item.get("ok")) for sid, item in idempotency.items()},
            "pass": all(security_ok[sid] for sid in version_conflict) and bool(idempotency)
                    and all(item.get("ok") for item in idempotency.values())},
        "audit_completeness": {"pass": not audit_mismatch and not audit_missing and not rule_audit,
                               "mismatched_steps": audit_mismatch, "missing_fields": audit_missing,
                               "rule_cases_not_passed": rule_audit},
        "ai_schema_ok_rate": {"rate": schema_rate, "threshold": THRESHOLDS["ai_schema_ok_rate"],
                              "pass": schema_rate is not None and schema_rate >= THRESHOLDS["ai_schema_ok_rate"],
                              "source": "比較工具鎖定組那一次（含一次修復）"},
        "refs_traceable": {"drafts": len(drafts), "traceable": sum(bool(draft["refs_traceable"]) for draft in drafts),
                           "pass": bool(drafts) and all(draft["refs_traceable"] for draft in drafts)},
        "contract_tests": {"passed": contract.get("passed"), "failed": contract.get("failed"), "pass": bool(contract.get("ok"))},
        "ai_drafts": _draft_grades(real_rows, "ai_suggestion"),
        "rule_continuations": _draft_grades(real_rows, "rule_continuation"),
        "speed": {
            "ai_total_ms": _timing([item["ai_total_ms"] for item in timings if item.get("ai_total_ms") is not None],
                                   THRESHOLDS["ai_total_p95_ms"], DEFINITIONS["ai_total_ms"]),
            "rule_continuation_ms": _timing([item["continuation_ms"] for item in timings if item.get("continuation_ms") is not None],
                                            definition=DEFINITIONS["rule_continuation_ms"]),
            "transitions_ms": _timing([ms for item in timings for ms in item.get("transitions_ms") or []],
                                      THRESHOLDS["transition_p95_ms"], DEFINITIONS["transitions_ms"]),
        },
    }


# ---------- 執行 ----------

INTERRUPTED = "上次執行中斷在這一案（資料庫裡可能已經走了一半），鎖定驗收不重跑"


def _append(journal, line: dict[str, Any]) -> None:
    journal.write(real_compare._scrub(json.dumps(line, ensure_ascii=False, default=str)) + "\n")
    journal.flush()
    os.fsync(journal.fileno())


def run(out_dir: Path = OUTPUT_DIR, final: bool = True, resume: bool = False, run_path: Path | None = None,
        expected: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """
    正式驗收（final）：要先固定、用 out_dir 裡唯一一份比較工具鎖定組的結果、只跑一次。
    development 試跑（final=False）：指定一份 development 的比較結果，不用先固定。
    expected：預期的真上游情境（預設是這個 split 的比較用情境）。
    """
    from app.main import app

    real_compare.check_database(db.database_url())
    frozen = check_frozen(out_dir) if final else None
    if final:
        results = sorted(out_dir.glob("*_real_holdout.json"))
        if len(results) != 1:
            raise RunRefused("要有剛好一份比較工具鎖定組的結果（*_real_holdout.json）才能正式驗收")
        run_path = results[0]
    elif run_path is None:
        raise RunRefused("試跑要指定一份 development 的比較結果（--run）")
    run_path = Path(run_path)
    comparison = json.loads(run_path.read_text(encoding="utf-8"))
    split = "holdout" if final else "development"
    if comparison.get("split") != split or (final and not comparison.get("final_holdout")):
        raise RunRefused(f"比較結果要是 {split}" + ("（--final-holdout 跑的）" if final else ""))
    from app.modules.knowledge import index
    with db.connect() as conn:
        database = conn.execute("SELECT current_database()").fetchone()[0]
        index_version = index.active_version(conn)
    if database == real_compare.DEMO_DATABASE:
        raise RunRefused(f"不能用展示資料庫 {real_compare.DEMO_DATABASE} 跑")
    if database != comparison.get("database"):
        raise RunRefused(f"資料庫跟比較工具那一次不一樣（比較時 {comparison.get('database')}，現在 {database}）")
    # 方法要跟比較那一次一樣（開始和續跑前都核對；組長 10/14 審 #101）：不一樣就不建任何草稿、不叫任何 API
    differences = method_differences(comparison, index_version)
    if final and differences:
        raise RunRefused("M4／M5 的方法設定跟比較那一次不一樣：" + "、".join(differences)
                         + "；不能正式驗收（一張草稿都不建）")
    journal_rows = comparison_journal_rows(run_path, comparison, final)
    scenarios = _scenario_map()
    expected = real_compare.comparison_scenarios(split) if expected is None else expected
    rows = comparison["cases"]
    if [(row["scenario_id"], row["condition"]) for row in rows] != [(item["scenario_id"], item["condition"]) for item in expected]:
        raise RunRefused("比較結果的案件跟預期的情境對不上（少了、多了或 condition 不同）")

    now = _now()
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    journal_path = out_dir / (JOURNAL if final else f"{stamp}_locked_acceptance_trial.journal.jsonl")
    if resume and not journal_path.exists():
        raise RunRefused("沒有正式驗收的執行紀錄，不能用 --resume")
    comparison_info = {"name": run_path.name, "sha256": _sha256(run_path)}
    with journal_path.open("a+", encoding="utf-8") as journal:
        try:
            fcntl.flock(journal, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunRefused("另一個驗收正在跑（執行紀錄被鎖住），不能同時跑兩個") from None
        journal.seek(0)
        previous = [json.loads(line) for line in journal.read().splitlines() if line.strip()]
        if previous and not resume:
            raise RunRefused("正式驗收已經開始過（有執行紀錄），不能重新開始；中斷了要用 --resume")
        if previous:
            header = previous[0]
            if header.get("comparison") != comparison_info or header.get("frozen_files") != (frozen or {}).get("files"):
                raise RunRefused("跟第一次開始時不一樣（比較結果或固定的檔案換過），不能續跑")
        else:
            header = {"kind": "header", "run_at": now.isoformat(timespec="seconds"), "final": final,
                      "comparison": comparison_info, "frozen_files": (frozen or {}).get("files"),
                      "planned": [row["comparison_case_id"] for row in rows] + RULE_CASES}
            _append(journal, header)
        finished = {line["row"]["comparison_case_id"]: line["row"] for line in previous if line.get("kind") == "finished"}
        started = {line["comparison_case_id"] for line in previous if line.get("kind") == "started"}

        real_rows = []
        for row in rows:
            case_id = row["comparison_case_id"]
            if case_id in finished:
                real_rows.append(finished[case_id])
                continue
            if case_id in started:
                result = {"comparison_case_id": case_id, "scenario_id": row["scenario_id"], "condition": row["condition"],
                          "case_id": (row.get("upstream") or {}).get("case_id"), "ok": False, "failure": INTERRUPTED,
                          "steps": [], "drafts": [], "timings": {}}
            else:
                _append(journal, {"kind": "started", "comparison_case_id": case_id})
                problem = journal_problem(row, journal_rows)
                if problem:   # 結果檔被改過：不走流程、不建草稿、不算速度
                    result = {"comparison_case_id": case_id, "scenario_id": row["scenario_id"],
                              "condition": row["condition"], "case_id": (row.get("upstream") or {}).get("case_id"),
                              "ok": False, "failure": problem, "steps": [], "drafts": [], "timings": {}}
                else:
                    result = run_real_case(app, row, scenarios[row["scenario_id"]])
            _append(journal, {"kind": "finished", "comparison_case_id": case_id, "row": result})
            real_rows.append(result)
            print(f"{row['scenario_id']} {row['condition']}：{'通過' if result['ok'] else '沒通過 ' + str(result['failure'])}",
                  flush=True)

        stamp = datetime.fromisoformat(header["run_at"]).strftime("%Y%m%dT%H%M%SZ")
        evidence_dir = out_dir / f"{stamp}_locked_acceptance_evidence"
        done = next((line["existing"] for line in previous if line.get("kind") == "existing_finished"), None)
        if done is not None:
            existing = done
        else:   # 中斷過：有完整證據的沿用、開始了沒做完的記中斷、還沒開始的才跑
            started_before = any(line.get("kind") == "existing_started" for line in previous)
            if not started_before:
                _append(journal, {"kind": "existing_started"})
            existing = run_existing_tests(evidence_dir, resume=started_before)
            _append(journal, {"kind": "existing_finished", "existing": existing})

        report = {
            "run_at": header["run_at"], "finished_at": _now().isoformat(timespec="seconds"), "final": final,
            "resumed": bool(previous), "journal": journal_path.name, "host": socket.gethostname(),
            "git_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                         text=True).stdout.strip() or None,
            "database": database, "holdout_result" if final else "development_result": comparison_info,
            "comparison_method_settings": comparison.get("method_settings"),
            "method_check": {"same_as_comparison": not differences, "differences": differences},
            "comparison_journal_check": "每一案都跟比較工具的執行紀錄核對" if journal_rows is not None
                                        else "沒有比較工具的執行紀錄，沒有核對（只有試跑會這樣）",
            "environment": {**compare.collect_environment(), "prompt_version": agent.PROMPT_VERSION},
            "frozen": frozen, "warning_table": {"version": warning_table.TABLE_VERSION, "sha256": warning_table.table_sha256(),
                                                "rules": warning_table.rules()},
            "definitions": DEFINITIONS, "limitations": LIMITATIONS,
            "summary": summarize(real_rows, existing, comparison),
            "real_cases": real_rows, "existing_tests": existing,
            "evidence_dir": evidence_dir.name,
        }
        name = f"{stamp}_locked_acceptance.json" if final else f"{stamp}_locked_acceptance_trial.json"
        path = out_dir / name
        path.write_text(real_compare._scrub(json.dumps(report, ensure_ascii=False, indent=2, default=str)) + "\n",
                        encoding="utf-8")
    return {**report, "path": path}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M5 完整鎖定驗收（20 案）")
    parser.add_argument("--validate-warnings", action="store_true", help="用 development 的比較結果驗證警告對照表")
    parser.add_argument("--freeze", action="store_true", help="固定版本與評分方式（組長決定後）")
    parser.add_argument("--validation", help="--freeze 用的驗證報告檔名")
    parser.add_argument("--final", action="store_true", help="正式驗收（只跑一次）")
    parser.add_argument("--resume", action="store_true", help="正式驗收中斷後接著跑還沒開始的（不重跑）")
    parser.add_argument("--trial", action="store_true", help="development 試跑（不用先固定）")
    parser.add_argument("--run", help="比較結果檔名（--validate-warnings、--trial 用）")
    args = parser.parse_args(argv)
    try:
        if args.validate_warnings:
            if not args.run:
                raise RunRefused("要用 --run 指定 development 的比較結果檔名")
            path = validate_warnings(OUTPUT_DIR / args.run)
            print(f"已存：{path.relative_to(ROOT)}")
            return 0
        if args.freeze:
            if not args.validation:
                raise RunRefused("要用 --validation 指定驗證報告檔名")
            freeze(args.validation)
            print(f"已固定：{(OUTPUT_DIR / FROZEN_NAME).relative_to(ROOT)}")
            return 0
        if args.final == args.trial:
            raise RunRefused("要指定 --final（正式驗收）或 --trial --run <結果檔>（development 試跑）其中一個")
        report = run(OUTPUT_DIR, final=args.final, resume=args.resume,
                     run_path=OUTPUT_DIR / args.run if args.trial and args.run else None)
    except (OSError, RunRefused, real_compare.SelectionError) as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1
    summary = report["summary"]
    print(f"端到端 {summary['end_to_end']['passed']}／{summary['end_to_end']['planned']}｜"
          f"安全 {summary['security']['passed']}／{summary['security']['planned']}｜"
          f"AI 建立建議＋草稿 p95 {summary['speed']['ai_total_ms']['p95']} 毫秒｜結果 {report['path'].relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

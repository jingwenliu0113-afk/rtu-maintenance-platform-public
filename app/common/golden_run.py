"""
Golden Case 完整流程｜正式 Mac 用真的素材跑一次（docs/08 G4：正式 Mac 獨立跑完 Golden Case；docs/06 第 9 節；共用，組長）

    DATABASE_URL=postgresql://…/rtu_golden_run python -m app.common.golden_run
    DATABASE_URL=… python -m app.common.golden_run --repeat 10 --start-delay 180 --require-offline   # 斷網連跑 10 次

跟 tests/e2e/test_golden_case_flow.py 走同一條路、同一個 case_id，但全部用真的：
- M2 用改良版辨識（跟產品一樣看 RTU_OCR_ENGINE：預設 PaddleOCR，Paddle 出錯整張改走 Tesseract；明確設 tesseract 才用 Tesseract）；
  M3 規則版正式判斷＋AI 第二意見；
- M4 用正式索引（真的手冊）＋Gemma 整理答案，問題帶 M3 的分析（跟主管頁一樣）；
- M5 用 Gemma 產生建議（AI 版，不能用時自動改模板，會記下來），再照建議建草稿、核准、指派、作業、送驗、結案。
每一步記處理時間、HTTP 狀態和 request_id／trace_id，結果寫進 reports/golden_case/<電腦>-<時間>.json；全部通過回 0，有沒過的回 1。
整理成 E2E 測試報告（docs/08 G4）：python -m app.common.e2e_report reports/golden_case/<結果>.json --out reports/e2e/<報告>.md

斷網連跑（docs/09：正式 Mac 斷網連跑 10 次 Golden Case，無 OOM、crash、外部模型依賴或錯誤證據 ID）：
- --repeat N 連跑 N 次，每次都是新的案件；中途哪一次出錯（例外）也記下來、接著跑下一次，不會整個停掉。
- --start-delay 秒數：等一下才開始，讓人有時間關 Wi-Fi（AI 助手在雲端，斷網時不能操作，所以先在背景排好）。
- 每次跑之前、之後都試連外面（DNS、1.1.1.1:443），記「online／offline」；--require-offline 時連得上就算那次沒過。
- 每次記這個程式用到的最大記憶體；Gemma 記憶體不夠時 M4／M5 會退回規則版，「沒有退回」那兩項就會沒過。

要先準備：一個空的資料庫（不能用展示資料庫 rtu_platform）、跑過 migration＋seed、建好 M4 正式索引、開 Ollama。
這支程式會在那個資料庫建一個案件和它的紀錄；M2 的原圖存在暫存資料夾，跑完就刪。
"""

import argparse
import json
import platform
import resource
import socket
import subprocess
import sys
import tempfile
import time
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

with warnings.catch_warnings():  # 套件自己的過時提醒，跟結果無關
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from app.common import audit, db, llm

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = ROOT / "fixtures" / "golden_case_001"
REPORT_DIR = ROOT / "reports" / "golden_case"
DEMO_DATABASE = "rtu_platform"
TAIPEI = ZoneInfo("Asia/Taipei")
ANSWER_LABELS = {"site_code": "地點", "asset_id": "設備", "symptom_summary": "症狀", "observed_at": "什麼時候開始",
                 "impact_level": "影響", "safety_concern": "安全"}
COMPLETION = {"work_summary": "調整外氣風門致動器連桿並測試開關", "checklist_results": [{"item": "隔離電源後才施工", "passed": True}],
              "attachments": [], "technician_note": "風門可以正常開到 100%"}


class Run:
    """一次 Golden Case：記每一步花多久、每一項檢查有沒有過。"""

    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []

    def check(self, step: int, name: str, ok: bool, detail: Any = None) -> bool:
        self.checks.append({"step": step, "check": name, "passed": bool(ok), "detail": detail})
        print(f"  {'通過' if ok else '沒過'}｜步驟 {step}｜{name}" + (f"：{detail}" if detail not in (None, "") else ""))
        return bool(ok)

    def timed(self, step: int, name: str, call):
        started = time.perf_counter()
        response = call()
        seconds = round(time.perf_counter() - started, 3)
        try:
            body = response.json()
        except ValueError:  # 整合頁是網頁，不是 JSON
            body = None
        body = body if isinstance(body, dict) else {}
        # docs/08 G4 E2E 報告要列 trace ID：成功回應有 request_id（稽核紀錄記的也是它），錯誤回應另有 trace_id
        self.steps.append({"step": step, "name": name, "seconds": seconds, "status_code": response.status_code,
                           "request_id": body.get("request_id"), "trace_id": body.get("trace_id")})
        return response


def golden() -> dict[str, Any]:
    return json.loads((GOLDEN_DIR / "golden_case.json").read_text(encoding="utf-8"))


def _step(case: dict[str, Any], number: int) -> dict[str, Any]:
    return next(item for item in case["steps"] if item["step"] == number)


def _normalize(text: str) -> str:
    """跟 M2 評估一樣的正規化：轉大寫、空白合併（app/modules/evidence_ocr/evaluation.normalize）。"""
    return " ".join(str(text or "").upper().split())


def photo_checks(expected: dict[str, Any], ocr: dict[str, Any]) -> list[tuple[str, bool, Any]]:
    """
    步驟 3 辨識結果分兩項檢查（組長 10/16：設備、警報與讀數、STATUS FAULT 分開核對）：
    ① 警報碼和三個讀數（連單位，閔暄 10/16 在 #105 的建議）：M2 辨識的結構化欄位；
    ② 全文要包含 full_text_contains（STATUS FAULT 只在全文，M2 沒有面板狀態欄位）。
    設備 RTU-02 是上傳時帶的關聯資料，在上傳那一項檢查。回傳 [(檢查名稱, 有沒有過, 細節)]。
    """
    units = expected["reading_units"]
    got = {"alarm_code": ocr.get("alarm_code"),
           "readings": sorted((item["name"], item["value"], item.get("unit")) for item in ocr.get("readings") or [])}
    want = {"alarm_code": expected["alarm_code"],
            "readings": sorted((name, value, units[name]) for name, value in expected["readings"].items())}
    text = _normalize(ocr.get("recognized_text"))
    missing = [phrase for phrase in expected.get("full_text_contains", []) if _normalize(phrase) not in text]
    return [("辨識讀對警報碼和三個讀數（連單位，不用人工修正）", got == want, {"讀到": got}),
            ("辨識全文有 " + "、".join(expected.get("full_text_contains", [])) + "（全文比對，不是結構化欄位）",
             not missing, {"沒找到": missing, "全文": ocr.get("recognized_text")})]


def ocr_detail(values_detail: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """步驟 3 辨識那一項的細節：API 回應的 status 是「處理狀態」（success／needs_review／error），不是面板上的 STATUS FAULT。"""
    return {**values_detail, "處理狀態": body.get("status"), "model_version": body.get("model_version")}


def _key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())}


def _login(app, account_id: str) -> TestClient:
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def _message(text: str, number: int) -> dict[str, Any]:
    return {"schema_version": "1.0", "message_id": f"golden-run-{uuid4().hex[:8]}-{number:02d}", "reporter_id": "reporter_a",
            "text": text, "sent_at": datetime.now(TAIPEI).isoformat(timespec="seconds"), "channel": "internal_web"}


def walk(run: Run, app) -> str | None:
    """照劇本走一次，回傳 case_id（中途 API 失敗就停，回 None）。"""
    case = golden()
    reporter, supervisor, technician = _login(app, "reporter_a"), _login(app, "supervisor_a"), _login(app, "technician_a")

    # 步驟 1、2：M1 建案、照追問回答、送出
    created = run.timed(1, "M1 建立案件", lambda: reporter.post("/api/v1/cases", headers=_key()))
    if not run.check(1, "建立案件 201", created.status_code == 201, created.status_code):
        return None
    case_id, intake_id = created.json()["data"]["case_id"], created.json()["data"]["intake_id"]
    golden_input, expected = _step(case, 2)["input"], _step(case, 2)["expected"]
    reply = run.timed(2, "M1 第一句", lambda: reporter.post(f"/api/v1/cases/{case_id}/intake/messages",
                                                         json=_message(golden_input["first_message"], 1)))
    asked: list[str] = []
    while reply.status_code == 200 and reply.json()["data"]["next_question_field"]:
        field = reply.json()["data"]["next_question_field"]
        if field in asked:
            break
        asked.append(field)
        answer = golden_input["answers_to_follow_up"][ANSWER_LABELS[field]]
        reply = run.timed(2, f"M1 回答 {field}", lambda: reporter.post(f"/api/v1/cases/{case_id}/intake/messages",
                                                                     json=_message(answer, len(asked) + 1)))
    run.check(2, "追問沒有重複、症狀不再問", len(asked) == len(set(asked)) and "symptom_summary" not in asked, asked)
    fields = reply.json()["data"]["fields"] if reply.status_code == 200 else {}
    names = ("site_code", "asset_id", "impact_level", "safety_concern")
    run.check(2, "抽到的欄位跟劇本一樣", {n: fields.get(n) for n in names} == {n: expected["fields"][n] for n in names},
              {n: fields.get(n) for n in names})
    submitted = run.timed(2, "M1 送出", lambda: reporter.post(f"/api/v1/cases/{case_id}/intake/submit", headers=_key(),
                                                            json={"confirmed": True}))
    if not run.check(2, "送出後進入 PENDING_ANALYSIS", submitted.status_code == 200
                     and submitted.json()["data"]["case_state"] == "PENDING_ANALYSIS", submitted.status_code):
        return None

    # 步驟 3：M2 上傳 → 改良版辨識 → 對照原圖人工確認
    photo_expected = _step(case, 3)["expected"]
    image = GOLDEN_DIR / _step(case, 3)["input"]["image"]
    uploaded = run.timed(3, "M2 上傳", lambda: reporter.post(
        f"/api/v1/cases/{case_id}/evidence/images", headers=_key(),
        files={"file": (image.name, image.read_bytes(), "image/png")}, data={"asset_id": photo_expected["asset_id"]}))
    if not run.check(3, "上傳 201、設備是上傳時帶的關聯資料", uploaded.status_code == 201
                     and uploaded.json()["data"]["asset_id"] == photo_expected["asset_id"], uploaded.status_code):
        return None
    evidence_id = uploaded.json()["data"]["evidence_id"]
    recognized = run.timed(3, "M2 辨識", lambda: reporter.post(f"/api/v1/evidence/{evidence_id}/ocr", headers=_key()))
    ocr = recognized.json().get("data", {}) if recognized.status_code == 200 else {}
    (values_name, values_ok, values_detail), (text_name, text_ok, text_detail) = photo_checks(photo_expected, ocr)
    run.check(3, values_name, values_ok, ocr_detail(values_detail, recognized.json()))
    run.check(3, text_name, text_ok, text_detail)
    review = {"reviewer_id": "reporter_a", "reason": "對照原圖確認警報碼和讀數", "decision": "confirm"} if values_ok else {
        "reviewer_id": "reporter_a", "reason": "對照原圖修正", "decision": "correct",
        "corrections": {"alarm_code": photo_expected["alarm_code"],
                        "readings": [{"name": n, "value": v, "unit": photo_expected["reading_units"][n]}
                                     for n, v in photo_expected["readings"].items()]}}
    reviewed = run.timed(3, "M2 人工確認", lambda: reporter.patch(f"/api/v1/evidence/{evidence_id}/review",
                                                               headers=_key(), json=review))
    run.check(3, "人工覆核存好", reviewed.status_code == 200, review["decision"])

    # 步驟 4：M3 故障分析（主管）
    fragment = json.loads((GOLDEN_DIR / _step(case, 4)["input"]["sensor_fragment"]).read_text(encoding="utf-8"))
    analysis = run.timed(4, "M3 故障分析", lambda: supervisor.post(f"/api/v1/cases/{case_id}/fault-analyses",
                                                                headers=_key(), json=fragment))
    analysis_data = analysis.json().get("data", {}) if analysis.status_code == 201 else {}
    if not run.check(4, "M3 判外氣風門卡住", analysis_data.get("label") == _step(case, 4)["expected"]["label"],
                     {"label": analysis_data.get("label"), "method": analysis_data.get("method"),
                      "needs_human_review": analysis.json().get("needs_human_review")}):
        return None

    # 步驟 5：M4 查手冊（AI 版、正式索引；帶 M3 的分析，跟主管頁一樣）
    m4_expected = _step(case, 5)["expected"]
    knowledge = run.timed(5, "M4 查手冊", lambda: supervisor.post(
        f"/api/v1/cases/{case_id}/knowledge-queries", headers=_key(),
        json={"query": _step(case, 5)["input"]["question"], "fault_analysis_id": analysis_data["fault_analysis_id"]}))
    k_body = knowledge.json() if knowledge.status_code == 201 else {"data": {}, "evidence": []}
    pages = sorted({(item.get("document_id"), item.get("page")) for item in k_body.get("evidence") or []}, key=str)
    run.check(5, "M4 有依據（grounded）、沒有改用規則版", k_body["data"].get("answer_status") == m4_expected["answer_status"]
              and not k_body["data"].get("fallback_used"),
              {"answer_status": k_body["data"].get("answer_status"), "method": k_body["data"].get("method"),
               "fallback_used": k_body["data"].get("fallback_used")})
    run.check(5, "只引用核准文件、至少有第 64 頁", bool(pages) and all(doc in m4_expected["cite_documents"] for doc, _ in pages)
              and ("TRANE-RELIATEL-SERVICE-RT-SVD03N-EN", 64) in pages, pages)

    # 步驟 6：M5 用四筆紀錄產生建議（AI 版），照建議建草稿
    records = {"intake_id": intake_id, "evidence_ids": [evidence_id], "fault_analysis_id": analysis_data["fault_analysis_id"],
               "knowledge_answer_id": k_body["data"].get("knowledge_answer_id")}
    suggestion = run.timed(6, "M5 產生建議", lambda: supervisor.post(f"/api/v1/cases/{case_id}/decision-suggestions",
                                                                  json=records))
    suggested = suggestion.json().get("data", {}) if suggestion.status_code == 200 else {}
    run.check(6, "M5 用 AI 版產生建議（沒有改用模板）", suggested.get("method") == "llm" and not suggested.get("fallback_used"),
              {"method": suggested.get("method"), "fallback_used": suggested.get("fallback_used"),
               "warning_codes": suggested.get("warning_codes"), "model_version": suggestion.json().get("model_version")})
    run.check(6, "說明裡有人工確認過的照片結果", f"照片辨識：警報 {photo_expected['alarm_code']}" in (suggested.get("description") or ""))
    draft = run.timed(6, "M5 建立草稿", lambda: supervisor.post(
        f"/api/v1/cases/{case_id}/work-order-drafts", headers=_key(),
        json={"decision_suggestion_id": suggested.get("decision_suggestion_id"), "title": suggested.get("suggested_title"),
              "priority": suggested.get("suggested_priority"), "description": suggested.get("description"),
              "recommended_actions": suggested.get("suggested_actions"), "safety_notes": suggested.get("safety_notes")}))
    if not run.check(6, "草稿 201、等主管核准", draft.status_code == 201
                     and draft.json()["data"].get("status", "PENDING_SUPERVISOR_APPROVAL") == "PENDING_SUPERVISOR_APPROVAL",
                     draft.status_code):
        return None
    saved = draft.json()["data"]
    photo_line = f"照片辨識：警報 {photo_expected['alarm_code']}"
    # 照建議原樣建草稿：照片的有效值、安全提醒都要存進工單（組長 10/12：原本漏傳，草稿存成空白卻照樣判通過）
    run.check(6, "草稿照建議原樣存下說明（含照片結果）和安全提醒", photo_line in (saved.get("description") or "")
              and bool(saved.get("safety_notes")) and saved.get("safety_notes") == suggested.get("safety_notes")
              and (saved.get("origin") or {}).get("changed_fields") == [],
              {"safety_notes": saved.get("safety_notes"), "changed_fields": (saved.get("origin") or {}).get("changed_fields")})
    cited = {ref["record_type"]: ref["id"] for ref in draft.json()["evidence"]}
    run.check(6, "草稿引用的就是這個案件的四筆紀錄", cited == {"intake": intake_id, "evidence": evidence_id,
                                                         "fault_analysis": records["fault_analysis_id"],
                                                         "knowledge_answer": records["knowledge_answer_id"]}, cited)

    # 步驟 7～9：核准、指派、作業、送驗、結案
    work_order = draft.json()["data"]
    actions = [(7, supervisor, "approve", {"note": "已核對報修、照片、分析與手冊引用"}),
               (8, supervisor, "assign", {"assignee_id": "technician_a"}),
               (8, technician, "start_work", {}),
               (8, technician, "submit_for_verification", {"completion": COMPLETION}),
               (9, supervisor, "verify_and_close", {"note": "現場確認送風與通風恢復正常",
                                                    "verification_checklist": [{"item": "現場確認設備恢復正常", "passed": True}]})]
    for version, (number, browser, action, extra) in enumerate(actions, start=work_order["version"]):
        response = run.timed(number, f"M5 {action}", lambda: browser.post(
            f"/api/v1/work-orders/{work_order['work_order_id']}/actions", headers=_key(),
            json={"action": action, "expected_version": version, **extra}))
        if not run.check(number, f"{action} 成功", response.status_code == 200, response.status_code):
            return None

    expected_states: list[str] = []
    for item in case["steps"]:
        for state in item["expected"].get("case_states", []):
            if not expected_states or expected_states[-1] != state:
                expected_states.append(state)
    with db.connect() as conn:
        rows = conn.execute("SELECT from_state, to_state FROM state_transitions WHERE case_id = %s ORDER BY created_at",
                            (case_id,)).fetchall()
    run.check(9, "狀態照劇本的順序走到 CLOSED", [rows[0][0]] + [to for _, to in rows] == expected_states,
              [rows[0][0]] + [to for _, to in rows] if rows else [])
    with db.connect() as conn:
        closed = conn.execute("SELECT data FROM work_orders WHERE work_order_id = %s",
                              (work_order["work_order_id"],)).fetchone()[0]
    run.check(9, "結案後工單還有照片結果和安全提醒", photo_line in (closed.get("description") or "")
              and bool(closed.get("safety_notes")))
    events = audit.list_with_module(case_id)
    modules = sorted({module for module, _ in events})
    run.check(9, "同一條稽核鏈、驗證沒被竄改", audit.verify_chain([event for _, event in events]), modules)
    page = run.timed(9, "整合頁", lambda: supervisor.get(f"/demo/cases/{case_id}"))
    run.check(9, "整合頁看得到這個案件", page.status_code == 200 and case_id in page.text, page.status_code)
    return case_id


def external_network() -> str:
    """外面的網路連不連得上：查 DNS、連 1.1.1.1:443，任何一個成功就是 online，都失敗是 offline（只看連不連得上，不送資料）。"""
    try:
        socket.getaddrinfo("github.com", 443)
        return "online"
    except OSError:
        pass
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2).close()
        return "online"
    except OSError:
        return "offline"


def check_network(run: Run, before: str, after: str, require_offline: bool) -> None:
    """要求斷網時，跑之前、之後都要連不上外面，這次才算數。"""
    if require_offline:
        run.check(0, "跑之前、之後都連不上外面（斷網中）", before == after == "offline", {"之前": before, "之後": after})


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Golden Case 正式 Mac 完整流程（全部用真的）")
    parser.add_argument("--repeat", type=int, default=1, help="連跑幾次（每次都是新的案件）")
    parser.add_argument("--start-delay", type=int, default=0, help="等幾秒才開始（給人關 Wi-Fi 的時間）")
    parser.add_argument("--require-offline", action="store_true", help="跑的前後連得上外面就算沒過")
    return parser.parse_args(argv)


def _max_memory_mb() -> float:
    """這個程式到目前為止用到的最大記憶體（MB；macOS 單位是 bytes、Linux 是 KB）。"""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024, 1)


def run_once(app, number: int, require_offline: bool) -> dict[str, Any]:
    """跑一次：前後檢查網路，出錯（例外）也記下來，不讓連跑整個停掉。"""
    run, started, error, case_id = Run(), time.perf_counter(), None, None
    before = external_network()
    print(f"第 {number} 次｜外面網路：{before}")
    try:
        case_id = walk(run, app)
    except Exception as caught:  # 任何一步當掉都記下來，接著跑下一次（docs/09：不能 crash）
        error = f"{type(caught).__name__}: {caught}"
        print(f"  沒過｜第 {number} 次中途出錯：{error}")
    after = external_network()
    check_network(run, before, after, require_offline)
    passed = case_id is not None and error is None and all(item["passed"] for item in run.checks)
    return {"run": number, "case_id": case_id, "external_network": {"before": before, "after": after},
            "total_seconds": round(time.perf_counter() - started, 3), "max_memory_mb": _max_memory_mb(),
            "passed": passed, "error": error, "steps": run.steps, "checks": run.checks}


def _git_commit() -> str:
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    return done.stdout.strip() or "待補（讀不到 git）"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    url = db.database_url()
    name = urlsplit(url).path.lstrip("/") if url else None
    if not name:
        print("沒有完成：還沒設定 DATABASE_URL（要指到一個空的資料庫）", file=sys.stderr)
        return 1
    if name == DEMO_DATABASE:
        print(f"沒有完成：不能用展示資料庫 {DEMO_DATABASE} 跑，會留下測試案件；請另開一個空的資料庫", file=sys.stderr)
        return 1
    from app.main import app
    from app.modules.evidence_ocr import evidence_store
    from app.modules.knowledge import index

    with db.connect() as conn:
        index_version = index.active_version(conn)
    print(f"Golden Case 完整流程｜資料庫 {name}｜索引 {index_version or '（沒有）'}｜模型 {llm.ACTIVE_MODEL}｜"
          f"連跑 {args.repeat} 次" + ("｜要求斷網" if args.require_offline else ""))
    if args.start_delay > 0:
        print(f"等 {args.start_delay} 秒才開始（{datetime.now(TAIPEI).strftime('%H:%M:%S')} 起算），可以關 Wi-Fi 了", flush=True)
        time.sleep(args.start_delay)
    started_at, started = datetime.now(TAIPEI), time.perf_counter()
    runs = []
    with tempfile.TemporaryDirectory() as photos:
        evidence_store.EVIDENCE_DIR = Path(photos) / "evidence"   # 原圖不寫進真的 runtime/evidence/
        for number in range(1, args.repeat + 1):
            runs.append(run_once(app, number, args.require_offline))
    total = round(time.perf_counter() - started, 3)
    common = {"run_at": started_at.isoformat(timespec="seconds"), "host": socket.gethostname(),
              "platform": f"{platform.system()} {platform.mac_ver()[0] or platform.release()} {platform.machine()}",
              "git_commit": _git_commit(), "database": name, "index_version": index_version,
              "llm": {"model": llm.ACTIVE_MODEL, "digest": llm.ACTIVE_DIGEST}}
    if args.repeat == 1:
        report = {**common, **runs[0]}
        report.pop("run")
        suffix = ""
    else:
        report = {**common, "repeat": args.repeat, "require_offline": args.require_offline, "total_seconds": total,
                  "passed": all(run["passed"] for run in runs), "runs": runs}
        suffix = f"-x{args.repeat}"
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"{socket.gethostname()}-{started_at.strftime('%Y%m%dT%H%M%S')}{suffix}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    passed_runs = sum(run["passed"] for run in runs)
    print(f"{'全部通過' if passed_runs == len(runs) else f'{len(runs) - passed_runs} 次沒過'}｜{passed_runs}／{len(runs)} 次通過｜"
          f"總共 {total} 秒｜結果 {path.relative_to(ROOT)}")
    return 0 if passed_runs == len(runs) else 1

if __name__ == "__main__":
    raise SystemExit(main())

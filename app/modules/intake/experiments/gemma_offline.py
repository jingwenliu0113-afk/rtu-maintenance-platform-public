"""
M1 第 6 步：AI 方法離線比較（docs/01 第 7.2 節；tasks/M1 第 6 步）

**正式流程不用模型**（docs/11 第 8 節：選型時 M1 的 p95 24.8 秒，超過 20 秒門檻），API 和頁面都不會呼叫這支程式。
這裡只在「已確認、而且不是 holdout」的資料上，用選定的 gemma4:12b-it-q4_K_M 抽欄位，跟正式規則版比欄位指標和處理時間。

在正式 Mac 上執行（要先開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh）：
    python -m app.modules.intake.experiments.gemma_offline
    python -m app.modules.intake.experiments.gemma_offline --limit 3      先試 3 筆
結果存在 app/modules/intake/evaluation/（檔名有 _ai_），評估頁的「AI 方法」會顯示最新一份。

跟選型時一樣（結果才能跟 docs/11 比）：
- 提示詞、輸出格式照抄組長選型用的 evaluation/llm_bakeoff/prompts/m1.txt、schemas/m1.json（會核對 SHA-256）
- 模型、digest、呼叫設定照 app/common/llm.py（temperature 0、固定 seed、context 8192、不開 thinking）；M1 的
  num_predict 是選型時的 512。共用的 llm.generate_json 只開放 M4、M5，所以這裡用同一套設定自己呼叫本機 Ollama，
  只連 127.0.0.1，不給模型任何工具
- 輸入照選型的格式：trusted_context（現在時間、報修者、地點與設備名冊）＋ message（使用者文字，不受信任）

模型輸出要經過跟規則版一樣的檢查（docs/01 第 7.2 節第 3 點）才算分：
- 名冊裡沒有的地點、設備一律拒絕（改成 null），不猜最接近的
- 時間格式、枚舉值不對 → null
- 有值但 field_sources 的原文不在對話裡 → 沒有原文依據，改成 null（docs/01 第 5.3 節）
- reporter_id 一律用 trusted_context 的值
輸出不是 JSON 或不符合 schema：最多叫模型修一次，還是不行就記為失敗案例（docs/01 第 5.3 節）。
"""

import argparse
import hashlib
import json
import platform
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.common import llm
from app.modules.intake import evaluate
from app.modules.intake.draft import RULE_VERSION
from app.modules.intake.roster import ASSETS, SITES, STRONG_ALIASES, WEAK_ALIASES
from app.modules.intake.textnorm import normalize

ROOT = Path(__file__).resolve().parents[4]
BAKEOFF = ROOT / "evaluation" / "llm_bakeoff"
PROMPT_FILE = BAKEOFF / "prompts" / "m1.txt"
SCHEMA_FILE = BAKEOFF / "schemas" / "m1.json"
# docs：evaluation/llm_bakeoff/2026-09-23_M1提示詞與延遲Smoke紀錄.md（原版提示詞的 SHA-256）
PROMPT_SHA256 = "47f00c02b04cf70a8c994c09749b48503e3f3f9b9a855b81f93475182a311e93"
NUM_PREDICT = 512           # 選型時 M1 的上限（evaluation/llm_bakeoff/models.json）
TIMEOUT_SECONDS = 120       # 選型時 M1 最慢約 28 秒；Mac 以外的電腦會更慢
EXPERIMENT_VERSION = "m1-gemma-offline-v1"
FIELDS = ("site_code", "asset_id", "asset_description", "symptom_summary", "observed_at",
          "impact_level", "safety_concern")
IMPACT_LEVELS = {"none", "low", "medium", "high", "unknown"}


def load_prompt() -> str:
    raw = PROMPT_FILE.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != PROMPT_SHA256:
        raise SystemExit(f"選型用的 M1 提示詞被改過（SHA-256 {digest[:12]}…），不能拿來跟選型結果比")
    return raw.decode("utf-8")


def site_registry() -> dict[str, Any]:
    """trusted_context 的地點與設備名冊（跟規則版用同一份 roster.py）。"""
    return {code: {"aliases": list(dict.fromkeys([SITES[code], *STRONG_ALIASES[code][1:], *WEAK_ALIASES[code]])),
                   "assets": sorted(ASSETS[code])} for code in SITES}


def conversation_text(case: dict[str, Any]) -> str:
    """整段對話交給模型（規則版也是看完整段對話才算最後的欄位）。"""
    labels = {"reporter": "報修人", "assistant": "客服"}
    return "\n".join(f"{labels[turn['role']]}：{turn['text']}" for turn in case["generation"]["conversation"])


def model_input(case: dict[str, Any], text: str) -> str:
    sent_at = case.get("sent_at") or evaluate.DEFAULT_SENT_AT
    payload = {
        "trusted_context": {"now": sent_at, "timezone": "Asia/Taipei",
                            "reporter_id": case["ground_truth"]["fields"].get("reporter_id") or "evaluation",
                            "site_registry": site_registry()},
        "message": {"message_id": case["evaluation_case_id"], "text": text, "sent_at": sent_at},
    }
    return json.dumps(payload, ensure_ascii=False)


def check_model(transport: llm.Transport) -> None:
    """Ollama 開著、裝了選定的模型、digest 跟選型時一樣（跟 llm.py 一樣的檢查）。"""
    tags = transport.get("/api/tags", 5)
    installed = next((item for item in tags.get("models", [])
                      if llm.ACTIVE_MODEL in (item.get("name"), item.get("model"))), None)
    if installed is None:
        raise SystemExit(f"這台電腦沒有安裝 {llm.ACTIVE_MODEL}")
    if installed.get("digest") != llm.ACTIVE_DIGEST:
        raise SystemExit(f"{llm.ACTIVE_MODEL} 的 digest 跟選型時不一樣，不能比")


def call_model(transport: llm.Transport, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    """呼叫一次，回傳 {data, raw, problems, ms, repaired, attempts}。不合格最多叫模型修一次。"""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    started = time.perf_counter()
    result: dict[str, Any] = {"data": None, "raw": "", "problems": [], "repaired": False, "attempts": 0}
    for attempt in (1, 2):
        result["attempts"] = attempt
        response = transport.post("/api/chat", {
            "model": llm.ACTIVE_MODEL, "messages": messages, "stream": False, "think": False, "format": schema,
            "options": {**llm.OPTIONS, "num_predict": NUM_PREDICT}, "keep_alive": -1,
        }, TIMEOUT_SECONDS)
        message = response.get("message") or {}
        raw = message.get("content") or ""
        result["raw"] = raw
        if message.get("tool_calls"):
            result["problems"] = ["模型想呼叫工具"]
            break
        try:
            data = json.loads(raw)
            problems = llm.validate_schema(data, schema)
        except json.JSONDecodeError:
            data, problems = None, ["輸出不是 JSON"]
        if not problems:
            result.update(data=data, problems=[], repaired=attempt == 2)
            break
        result["problems"] = problems
        # 修一次：把問題告訴模型，請它照 schema 重寫（docs/01 第 5.3 節：最多自動修復一次）
        messages += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": "上一個輸出不符合 JSON Schema：" + "；".join(problems[:5])
                      + "。請只輸出修正後、符合 schema 的單一 JSON object。"}]
    result["ms"] = (time.perf_counter() - started) * 1000
    return result


def validate_output(data: dict[str, Any], text: str, reporter_id: str) -> tuple[dict[str, Any], list[str]]:
    """跟規則版一樣的檢查（docs/01 第 7.2 節第 3 點）。回傳 (檢查後的欄位, 被改成 null 的原因)。"""
    fields = dict(data.get("fields") or {})
    sources = data.get("field_sources") or {}
    whole = normalize(text).text
    notes: list[str] = []

    def reject(name: str, reason: str) -> None:
        if fields.get(name) is not None:
            notes.append(f"{name}: {reason}")
        fields[name] = None

    if fields.get("site_code") not in SITES:
        reject("site_code", "不在名冊")
    if fields.get("asset_id") is not None and not any(fields["asset_id"] in assets for assets in ASSETS.values()):
        reject("asset_id", "不在名冊")
    if fields.get("impact_level") not in IMPACT_LEVELS:
        reject("impact_level", "不是固定的等級")
    if fields.get("observed_at") is not None:
        try:
            if datetime.fromisoformat(fields["observed_at"]).tzinfo is None:
                reject("observed_at", "沒有時區")
        except (TypeError, ValueError):
            reject("observed_at", "不是 ISO 8601")
    for name in FIELDS:
        if fields.get(name) is None or name == "impact_level" and fields[name] == "unknown":
            continue
        quotes = [item.get("quote", "") for item in sources.get(name) or [] if isinstance(item, dict)]
        if not any(quote and normalize(quote).text in whole for quote in quotes):
            reject(name, "沒有原文依據")
    fields["observed_at_unknown"] = fields.get("observed_at") is None
    fields["reporter_id"] = reporter_id
    return fields, notes


def run(cases: list[dict[str, Any]], transport: llm.Transport | None = None) -> dict[str, Any]:
    transport = transport or llm.OllamaTransport()
    check_model(transport)
    system = load_prompt()
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    score = evaluate.FieldScore()
    latencies: list[float] = []
    per_case: list[dict[str, Any]] = []
    failures = repaired = rejected = 0
    for case in cases:
        text = conversation_text(case)
        truth = case["ground_truth"]["fields"]
        reporter_id = truth.get("reporter_id") or "evaluation"
        result = call_model(transport, system, model_input(case, text), schema)
        latencies.append(result["ms"])
        if result["data"] is None:
            failures += 1
            predicted, notes = {name: None for name in FIELDS}, []
        else:
            repaired += result["repaired"]
            predicted, notes = validate_output(result["data"], text, reporter_id)
            rejected += len(notes)
        precision = "hour"
        errors = score.add(truth, predicted, precision, case["ground_truth"].get("missing_fields") or [])
        per_case.append({"case_id": case["evaluation_case_id"], "split": case["split"], "errors": errors,
                         "failed": result["data"] is None, "schema_problems": result["problems"][:5],
                         "attempts": result["attempts"], "validator_rejections": notes,
                         "ms": round(result["ms"], 1), "raw_output": result["raw"][:2000]})
    rule = evaluate.evaluate(cases)
    return {
        "method": "ai",
        "cases": len(cases),
        "splits": sorted({case["split"] for case in cases}),
        "metrics": {
            **score.summary(),
            "schema_valid_rate": (len(cases) - failures) / len(cases) if cases else None,
            "failures": failures,
            "repaired": repaired,
            "validator_rejections": rejected,
            "latency_ms": {"p50": statistics.median(latencies) if latencies else None,
                           "p95": evaluate.p95(latencies)},
        },
        "rule_metrics": {key: rule["metrics"][key] for key in ("macro_f1", "unsupported_fill_rate", "field_f1",
                                                               "latency_ms")},
        "per_case": per_case,
        "versions": {"model": llm.MODEL_VERSION, "prompt_sha256": PROMPT_SHA256, "experiment": EXPERIMENT_VERSION,
                     "rule": RULE_VERSION, "dataset": evaluate.RELEASE_ID, "git_commit": evaluate._git_commit(),
                     "python": platform.python_version(), "machine": platform.platform()},
        "definitions": {
            "macro_f1": evaluate.DEFINITIONS["macro_f1"] + " AI 版看完整段對話一次抽出欄位，再經過規則版同樣的檢查。",
            "unsupported_fill_rate": evaluate.DEFINITIONS["unsupported_fill_rate"],
            "latency": "AI 版：一個案件呼叫一次模型（含修一次的時間），從送出到收到回應。規則版：每一則訊息的處理時間。",
        },
        "conclusion": "正式流程採用規則版：依 docs/11 第 8 節，M1 的模型延遲超過 20 秒門檻；"
                      "這裡的比較只是如實記錄 AI 方法的品質與速度，不改正式流程。",
        "limitations": evaluate.LIMITATIONS + [
            "AI 版一次看完整段對話；規則版是一句一句收，兩者的輸入方式不同。",
            "延遲要以正式 Mac 的數字為準；其他電腦（只用 CPU）跑出來的秒數沒有參考價值。",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="M1 AI 離線比較（Gemma 4）")
    parser.add_argument("--limit", type=int, help="只跑前幾筆（先試用）")
    parser.add_argument("--include-unreviewed", action="store_true", help="連還沒確認的資料一起跑（只能試用，不能當結果）")
    args = parser.parse_args()
    cases = evaluate.load_cases(include_unreviewed=args.include_unreviewed)[:args.limit]
    if not cases:
        print("沒有可以比的資料：development、validation 還沒有已確認的案件")
        return 1
    result = run(cases)
    result["reviewed_only"] = not args.include_unreviewed
    evaluate.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    path = evaluate.OUTPUT_DIR / f"{stamp}_ai_{'_'.join(result['splits'])}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    m, r = result["metrics"], result["rule_metrics"]
    print(f"{result['cases']} 筆；AI macro-F1 {m['macro_f1']}（規則版 {r['macro_f1']}）；"
          f"無依據填值率 {m['unsupported_fill_rate']}（規則版 {r['unsupported_fill_rate']}）；"
          f"AI p95 {m['latency_ms']['p95']:.0f} ms；失敗 {m['failures']} 筆")
    print(f"已存到 {path.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

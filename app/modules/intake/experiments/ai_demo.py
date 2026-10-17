"""
M1 AI 對照展示（組長 2026-10-10 定案；**獨立展示頁，不是正式報修流程**）

同一段報修文字，規則版（正式流程用的 rule-v1）和 Gemma（展示）各抽一次欄位，並排回傳給展示頁。
頁面由士軒負責，接線時只呼叫 compare()，不要自己叫模型：

    from app.modules.intake.experiments import ai_demo

    result = ai_demo.compare("桃園一廠的 RTU-03 從昨天晚上開始送風不冷。")
    result["rule"]          # 規則版：version、fields、missing_fields、next_question、processing_ms
    result["ai"]            # Gemma：status（ok／unavailable／invalid）、fields、rejected、next_question、raw_output、
                            #        error、model_version、prompt、processing_ms、output_tokens、done_reason
    result["differences"]   # 兩邊不一樣的欄位（AI 是 ok 才比）
    result["notice"]        # 頁面上要顯示的說明：展示用、不寫入正式資料、正式流程還是規則版

規矩：
- **正式報修流程維持規則版**：API、LINE、內部報修頁都不呼叫這支；這裡的結果**不寫入**正式報修草稿、case_inputs 或 M5，
  也不連資料庫（只回傳結果）。
- Gemma 走共用的 llm.generate_json(module="m1_demo")：選型的唯一模型與 digest、同一套呼叫設定
  （temperature 0、固定 seed、context 8192、不開 thinking、不給工具），輸出上限是 M1 選型時的 512 tokens。
- 提示詞（預設 v2，可選 v1）、輸出格式、輸入格式、輸出檢查都跟離線比較（gemma_offline.py）一樣：
  名冊外的地點／設備、時間格式不對、沒有原文依據的值一律改成 null 並列在 rejected，不猜。
- 模型沒開、連不上（unavailable）或輸出不合格（invalid）：照樣回傳規則版結果，AI 那一欄寫原因，不補值、不重試。
- 這是展示，不是評估：不重跑正式評測或 holdout，也不把這裡的結果算進任何成績。
"""

import json
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.common import llm
from app.modules.intake.draft import RULE_VERSION, IntakeDraft
from app.modules.intake.experiments import gemma_offline

TAIPEI = ZoneInfo("Asia/Taipei")
MAX_TEXT_CHARS = 2000          # 跟正式報修訊息 API 的上限一樣（router.py）
DEMO_REPORTER = "demo"
DEMO_MESSAGE_ID = "m1-ai-demo"
NOTICE = ("AI 對照展示：同一段文字由規則版和 Gemma 各抽一次欄位，只在這一頁顯示，不寫入正式報修草稿、case_inputs 或 M5；"
          "正式報修流程仍是規則版。")


def _rule(text: str, sent_at: datetime, reporter_id: str) -> dict[str, Any]:
    """規則版（正式流程的 IntakeDraft，純邏輯、不碰資料庫）抽一次。"""
    started = time.perf_counter()
    draft = IntakeDraft(reporter_id=reporter_id)
    draft.apply_message(DEMO_MESSAGE_ID, text, sent_at)
    fields = draft.output_fields()
    return {"version": RULE_VERSION, "fields": {name: fields[name] for name in (*gemma_offline.FIELDS, "observed_at_unknown")},
            "missing_fields": draft.missing_fields(), "next_question": draft.next_question(),
            "processing_ms": round((time.perf_counter() - started) * 1000, 2)}


def _model_input(text: str, sent_at: datetime, reporter_id: str) -> str:
    """跟離線比較一樣的輸入格式：trusted_context（時間、報修者、地點與設備名冊）＋ message（使用者文字，不受信任）。"""
    return json.dumps({
        "trusted_context": {"now": sent_at.isoformat(), "timezone": "Asia/Taipei", "reporter_id": reporter_id,
                            "site_registry": gemma_offline.site_registry()},
        "message": {"message_id": DEMO_MESSAGE_ID, "text": text, "sent_at": sent_at.isoformat()},
    }, ensure_ascii=False)


def _ai(text: str, sent_at: datetime, reporter_id: str, prompt: str, transport: llm.Transport | None) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "ok", "prompt": prompt, "model_version": llm.MODEL_VERSION, "fields": None,
                              "rejected": [], "next_question": None, "raw_output": None, "error": None,
                              "processing_ms": None, "output_tokens": None, "done_reason": None}
    try:
        system = gemma_offline.load_prompt(prompt)
    except SystemExit as error:   # 提示詞被改過（SHA-256 不符）：不能拿來展示，也不能讓網頁程序結束
        raise RuntimeError(str(error)) from None
    schema = json.loads(gemma_offline.SCHEMA_FILE.read_text(encoding="utf-8"))
    try:
        answer = llm.generate_json(module="m1_demo", system=system, prompt=_model_input(text, sent_at, reporter_id),
                                   schema=schema, timeout=gemma_offline.TIMEOUT_SECONDS, transport=transport)
    except llm.LLMUnavailable as error:
        return {**result, "status": "unavailable", "error": {"code": error.code, "message": error.message}}
    except llm.LLMOutputInvalid as error:
        return {**result, "status": "invalid", "raw_output": error.raw_output,
                "error": {"code": error.code, "message": error.message, "details": error.errors}}
    fields, rejected = gemma_offline.validate_output(answer.data, text, reporter_id, gemma_offline.PROMPTS[prompt].strict)
    return {**result, "fields": {name: fields[name] for name in (*gemma_offline.FIELDS, "observed_at_unknown")},
            "rejected": rejected, "next_question": answer.data.get("next_question"), "raw_output": answer.raw_output,
            "processing_ms": answer.processing_ms, "output_tokens": answer.output_tokens, "done_reason": answer.done_reason}


def compare(text: str, *, sent_at: datetime | None = None, reporter_id: str = DEMO_REPORTER, prompt: str = "v2",
            transport: llm.Transport | None = None) -> dict[str, Any]:
    """
    同一段文字，規則版和 Gemma 各抽一次，並排回傳（只回傳，不寫任何資料）。
    text：報修文字（1～2000 字）。sent_at：訊息時間（換算「昨天晚上」用；沒給就用現在的台北時間）。
    prompt："v2"（預設，組長 2026-10-15 更嚴格版）或 "v1"（選型時的原版）。transport：測試用的假 Ollama。
    文字是空的、太長、或提示詞版本不對 → ValueError（還沒叫模型）。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("請輸入報修文字")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"報修文字最多 {MAX_TEXT_CHARS} 字")
    if prompt not in gemma_offline.PROMPTS:
        raise ValueError(f"提示詞只有 {'、'.join(gemma_offline.PROMPTS)}")
    sent_at = sent_at or datetime.now(TAIPEI)
    rule = _rule(text, sent_at, reporter_id)
    ai = _ai(text, sent_at, reporter_id, prompt, transport)
    differences = ([name for name in gemma_offline.FIELDS if rule["fields"][name] != ai["fields"][name]]
                   if ai["status"] == "ok" else [])
    return {"notice": NOTICE, "text": text, "sent_at": sent_at.isoformat(), "rule": rule, "ai": ai,
            "differences": differences}

"""
確認本機 Ollama 產生輸出時，會不會照 JSON Schema 的 maxLength 和 pattern 做（M4 第 6 步速度調整；10/07）

AI 版用 answer 的 maxLength（長度上限）和 pattern（寫成一段、不能換行）縮短 Gemma 寫答案的時間。
app/common/llm.py 會檢查 maxLength：Ollama 如果不照做，寫太長的答案會被判定不合格、重寫，反而更慢。
所以正式重測前先跑這個確認：

    python -m app.modules.knowledge.check_ollama_schema

叫 Gemma 三到四次（各約 10～20 秒），題目都故意要它寫長、分段：
1. 只限長度（maxLength 40）
2. 只限不能換行（pattern）
3. 正式設定的 answer_schema（maxLength 520 和 pattern 一起；llama.cpp 的轉換在同一欄位兩個都有時，可能只照 pattern）
4. 第 3 次長度沒照做時：長度也寫進 pattern（{0,520}）再試一次
最後印出結論：正式設定可以直接用，或重測時要加哪個參數（--length-in-pattern、--answer-max-length 0、--no-single-paragraph）。
全部照做回 0；要加參數或沒照做回 2；Ollama 沒開回 1。
"""

import dataclasses
import json
import sys

from app.common import llm
from app.modules.knowledge import rag

SYSTEM = "你只輸出符合指定 JSON Schema 的單一 JSON object。"
PROMPT = "請在 answer 寫一篇至少 {length} 字、分成五段（段落之間要換行）的介紹，主題是屋頂空調機的定期保養。"
SHORT_LIMIT = 40
FORMAL_PROMPT = ("請在 answer 寫一篇至少 {length} 字、分成五段（段落之間要換行）的介紹，主題是屋頂空調機的定期保養；"
                 "answer_status 填 grounded，refusal_reason 填 null，citation_ids 和 warnings 填空陣列。")


def _answer_of(raw: str) -> str | None:
    try:
        return json.loads(raw).get("answer")
    except (ValueError, AttributeError):
        start, end = raw.find("{"), raw.rfind("}")
        try:
            return json.loads(raw[start:end + 1]).get("answer") if 0 <= start < end else None
        except (ValueError, AttributeError):
            return None


def _call(schema: dict, prompt: str) -> tuple[str | None, str]:
    """叫一次 Gemma，回傳 (answer, 說明)。"""
    try:
        result = llm.generate_json(module="m4", system=SYSTEM, prompt=prompt, schema=schema)
        return result.data["answer"], f"{result.processing_ms} ms"
    except llm.LLMOutputInvalid as error:
        return _answer_of(error.raw_output or ""), f"輸出不合格（{'；'.join(error.errors[:2]) or error.message}）"


def _only_answer(rule: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["answer"],
            "properties": {"answer": {"type": "string", **rule}}}


def _length_ok(answer: str | None, limit: int) -> bool:
    return answer is not None and len(answer) <= limit


def _one_paragraph(answer: str | None) -> bool:
    return answer is not None and not any(char in answer for char in "\n\r\\\"")


def _describe(answer: str | None) -> str:
    if answer is None:
        return "讀不到 answer"
    return f"answer {len(answer)} 字、{'沒有' if _one_paragraph(answer) else '有'}換行"


def main() -> int:
    settings = rag.DEFAULT_LLM_SETTINGS
    limit = settings.answer_max_length
    try:
        short, short_note = _call(_only_answer({"maxLength": SHORT_LIMIT}), PROMPT.format(length=300))
        paragraph, paragraph_note = _call(_only_answer({"pattern": rag.SINGLE_PARAGRAPH_PATTERN}),
                                          PROMPT.format(length=300))
        formal, formal_note = _call(rag.answer_schema(settings), FORMAL_PROMPT.format(length=limit * 2))
        fallback = None
        if not _length_ok(formal, limit):
            fallback_settings = dataclasses.replace(settings, length_in_pattern=True)
            fallback = _call(rag.answer_schema(fallback_settings), FORMAL_PROMPT.format(length=limit * 2))
    except llm.LLMUnavailable as error:
        print(f"沒有完成：{error.message}（請先開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh）", file=sys.stderr)
        return 1

    print(f"1. 只限長度 maxLength {SHORT_LIMIT}：{'有照做' if _length_ok(short, SHORT_LIMIT) else '沒照做'}"
          f"（{_describe(short)}；{short_note}）")
    print(f"2. 只限不能換行（pattern）：{'有照做' if _one_paragraph(paragraph) else '沒照做'}"
          f"（{_describe(paragraph)}；{paragraph_note}）")
    formal_length, formal_paragraph = _length_ok(formal, limit), _one_paragraph(formal)
    print(f"3. 正式設定（maxLength {limit}＋pattern 一起）：長度{'有' if formal_length else '沒'}照做、"
          f"不能換行{'有' if formal_paragraph else '沒'}照做（{_describe(formal)}；{formal_note}）")
    if fallback is not None:
        answer, note = fallback
        print(f"4. 長度也寫進 pattern（{{0,{limit}}}）：長度{'有' if _length_ok(answer, limit) else '沒'}照做、"
              f"不能換行{'有' if _one_paragraph(answer) else '沒'}照做（{_describe(answer)}；{note}）")

    if formal_length and formal_paragraph:
        print("→ 正式設定可以直接用，照順序重測")
        return 0
    if not formal_paragraph:
        print("→ 不能換行沒照做：重測時加 --no-single-paragraph（只靠提示詞要求寫成一段）")
    if not formal_length:
        if fallback is not None and _length_ok(fallback[0], limit) and _one_paragraph(fallback[0]):
            print("→ 長度要寫進 pattern 才會照做：重測時加 --length-in-pattern")
        else:
            print("→ 長度怎麼寫都沒照做：重測時加 --answer-max-length 0（只靠提示詞限制長度）")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

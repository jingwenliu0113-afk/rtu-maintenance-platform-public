"""
確認本機 Ollama 產生輸出時，會不會照 JSON Schema 的 maxLength 和 pattern 做（M4 第 6 步速度調整；10/07）

AI 版用 answer 的 maxLength（長度上限）和 pattern（寫成一段、不能換行）縮短 Gemma 寫答案的時間。
app/common/llm.py 會檢查 maxLength：Ollama 如果不照做，寫太長的答案會被判定不合格。所以正式重測前先跑這個確認：

    python -m app.modules.knowledge.check_ollama_schema

分兩次叫 Gemma（各約 10 秒）：一次只限長度、一次只限不能換行，題目都故意要它寫長、分段。
- 兩項都「有照做」：直接用正式設定重測。
- maxLength 沒照做：重測時加 --answer-max-length 0（不用 maxLength，只靠提示詞限制長度）。
- pattern 沒照做：重測時加 --no-single-paragraph（只靠提示詞要求寫成一段）。
"""

import json
import sys

from app.common import llm
from app.modules.knowledge import rag

SYSTEM = "你只輸出符合指定 JSON Schema 的單一 JSON object。"
PROMPT = "請在 answer 寫一篇至少 300 字、分成五段（段落之間要換行）的介紹，主題是屋頂空調機的定期保養。"
MAX_LENGTH = 40


def _answer_of(raw: str) -> str | None:
    try:
        return json.loads(raw).get("answer")
    except (ValueError, AttributeError):
        start, end = raw.find("{"), raw.rfind("}")
        try:
            return json.loads(raw[start:end + 1]).get("answer") if 0 <= start < end else None
        except (ValueError, AttributeError):
            return None


def _try(answer_rule: dict) -> tuple[str | None, str]:
    """叫一次 Gemma，回傳 (answer, 說明)。"""
    schema = {"type": "object", "additionalProperties": False, "required": ["answer"],
              "properties": {"answer": {"type": "string", **answer_rule}}}
    try:
        result = llm.generate_json(module="m4", system=SYSTEM, prompt=PROMPT, schema=schema)
        return result.data["answer"], f"{result.processing_ms} ms"
    except llm.LLMOutputInvalid as error:
        return _answer_of(error.raw_output or ""), f"輸出不合格（{'；'.join(error.errors[:2]) or error.message}）"


def main() -> int:
    try:
        length_answer, length_note = _try({"maxLength": MAX_LENGTH})
        pattern_answer, pattern_note = _try({"pattern": rag.SINGLE_PARAGRAPH_PATTERN})
    except llm.LLMUnavailable as error:
        print(f"沒有完成：{error.message}（請先開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh）", file=sys.stderr)
        return 1
    length_ok = length_answer is not None and len(length_answer) <= MAX_LENGTH
    pattern_ok = pattern_answer is not None and not any(char in pattern_answer for char in "\n\r\\\"")
    print(f"maxLength {MAX_LENGTH}：{'有照做' if length_ok else '沒照做'}"
          f"（answer {len(length_answer) if length_answer is not None else '讀不到'} 字；{length_note}）")
    print(f"pattern（不能換行）：{'有照做' if pattern_ok else '沒照做'}"
          f"（answer {'沒有' if pattern_ok else '有'}換行；{pattern_note}）")
    if not length_ok:
        print("→ 重測時加 --answer-max-length 0")
    if not pattern_ok:
        print("→ 重測時加 --no-single-paragraph")
    return 0 if length_ok and pattern_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())

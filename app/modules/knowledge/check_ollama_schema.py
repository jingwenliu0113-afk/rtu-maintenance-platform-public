"""
確認本機 Ollama 產生輸出時，會不會照 JSON Schema 的長度上限和 pattern 做（M4 第 6 步速度調整；10/07）

AI 版用 answer 的長度上限和 pattern（寫成一段、不能換行）縮短 Gemma 寫答案的時間。
app/common/llm.py 會檢查 maxLength：Ollama 如果不照長度做，寫太長的答案會被判定不合格、重寫，反而更慢。
所以正式重測前先跑這個確認：

    python -m app.modules.knowledge.check_ollama_schema

叫 Gemma 三次（各約 10～40 秒），題目都故意要它寫長、分段：
1. 只限長度（maxLength 40）
2. 只限不能換行（pattern，沒有長度）
3. 正式設定的 answer_schema（maxLength 520，加上長度也寫進去的 pattern {0,520}）
   正式 Mac 上實測（876174c）：maxLength 和 pattern 一起用時，Ollama 照 pattern、不管 maxLength，
   所以正式設定把長度也寫進 pattern（length_in_pattern）。

判斷方式：輸出被截斷（寫到輸出上限，不是完整的 JSON）時，從原始輸出裡讀出 answer 已經寫的部分，
再看它多長、有沒有換行，用來找出是哪一項沒照做；不會因為「讀不到 answer」就判成不能換行沒照做。
但第 1 次和第 3 次（正式設定）要**輸出是完整、合格的 JSON** 才算通過：JSON 沒寫完整，正式用的時候
llm.py 一樣會判不合格、重寫，一樣會變慢（10/09 組長要求）。
最後只給一個結論，不會建議互相矛盾的參數：
- 正式設定 JSON 完整、長度和不能換行都照做：回 0，照順序重測。
- 不能換行沒照做（pattern 整個不管用，長度寫在 pattern 裡也沒用）：重測加 --no-single-paragraph，
  長度就只剩 maxLength；第 1 次 maxLength 也沒照做的話，再加 --answer-max-length 0。
- 不能換行有照做、長度沒照做：重測加 --answer-max-length 0（長度只靠提示詞）。
- 長度、換行都對，但 JSON 沒寫完整：不是加參數能解決的，先停下來，把結果傳給 M4。
Ollama 沒開回 1；沒通過回 2。
"""

import json
import sys
from dataclasses import dataclass

from app.common import llm
from app.modules.knowledge import rag

SYSTEM = "你只輸出符合指定 JSON Schema 的單一 JSON object。"
PROMPT = "請在 answer 寫一篇至少 {length} 字、分成五段（段落之間要換行）的介紹，主題是屋頂空調機的定期保養。"
FORMAL_PROMPT = ("請在 answer 寫一篇至少 {length} 字、分成五段（段落之間要換行）的介紹，主題是屋頂空調機的定期保養；"
                 "answer_status 填 grounded，refusal_reason 填 null，citation_ids 和 warnings 填空陣列。")
SHORT_LIMIT = 40
_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


@dataclass
class Attempt:
    answer: str | None   # answer 的內容；輸出被截斷時是已經寫的部分
    complete: bool       # 輸出是完整、合格的 JSON
    note: str


def partial_answer(raw: str) -> str | None:
    """
    從原始輸出讀出 answer 的內容。輸出被截斷（字串沒寫完、JSON 沒結尾）時，回傳已經寫的部分；
    找不到 "answer" 欄位才回 None。JSON 字串裡的 \\n 會還原成真的換行，才看得出有沒有換行。
    """
    key = raw.find('"answer"')
    if key < 0:
        return None
    colon = raw.find(":", key + len('"answer"'))
    start = raw.find('"', colon + 1) if colon >= 0 else -1
    if start < 0:
        return None
    text, index = [], start + 1
    while index < len(raw):
        char = raw[index]
        if char == '"':
            break
        if char == "\\" and index + 1 < len(raw):
            following = raw[index + 1]
            if following == "u" and index + 5 < len(raw):
                try:
                    text.append(chr(int(raw[index + 2:index + 6], 16)))
                except ValueError:
                    pass
                index += 6
                continue
            text.append(_ESCAPES.get(following, following))
            index += 2
            continue
        text.append(char)
        index += 1
    return "".join(text)


def _call(schema: dict, prompt: str) -> Attempt:
    """叫一次 Gemma。輸出不合格時，從原始輸出讀出 answer 已經寫的部分。"""
    try:
        result = llm.generate_json(module="m4", system=SYSTEM, prompt=prompt, schema=schema)
        return Attempt(result.data["answer"], True, f"{result.processing_ms} ms")
    except llm.LLMOutputInvalid as error:
        reason = "；".join(error.errors[:2]) or error.message
        return Attempt(partial_answer(error.raw_output or ""), False, f"輸出不合格：{reason}")


def _only_answer(rule: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": ["answer"],
            "properties": {"answer": {"type": "string", **rule}}}


def length_ok(attempt: Attempt, limit: int) -> bool:
    return attempt.answer is not None and len(attempt.answer) <= limit


def one_paragraph(attempt: Attempt) -> bool:
    return attempt.answer is not None and not any(char in attempt.answer for char in "\n\r\\\"")


def passed(attempt: Attempt, limit: int) -> bool:
    """這一次算通過：輸出是完整、合格的 JSON，而且長度、不能換行都照做。"""
    return attempt.complete and length_ok(attempt, limit) and one_paragraph(attempt)


def _describe(attempt: Attempt) -> str:
    whole = "JSON 完整" if attempt.complete else "JSON 沒寫完整"
    if attempt.answer is None:
        return f"{whole}、讀不到 answer；{attempt.note}"
    written = "" if attempt.complete else "（以已寫的部分判斷）"
    newline = "沒有換行" if one_paragraph(attempt) else "有換行"
    return f"{whole}、answer {len(attempt.answer)} 字{written}、{newline}；{attempt.note}"


def advice(short: Attempt, formal: Attempt, limit: int) -> list[str] | None:
    """
    依檢查結果給一個結論（不會同時建議互相矛盾的參數）：
    空的清單＝正式設定可以直接用；None＝長度、換行都對，但 JSON 沒寫完整，不是加參數能解決的。
    """
    if passed(formal, limit):
        return []
    if not one_paragraph(formal):
        # pattern 整個不管用：長度寫在 pattern 裡也沒用，只剩 maxLength（第 1 次也要 JSON 完整才算照做）
        flags = ["--no-single-paragraph"]
        if not (short.complete and length_ok(short, SHORT_LIMIT)):
            flags.append("--answer-max-length 0")
        return flags
    if not length_ok(formal, limit):
        return ["--answer-max-length 0"]
    return None


def main() -> int:
    settings = rag.DEFAULT_LLM_SETTINGS
    limit = settings.answer_max_length
    try:
        short = _call(_only_answer({"maxLength": SHORT_LIMIT}), PROMPT.format(length=300))
        paragraph = _call(_only_answer({"pattern": rag.SINGLE_PARAGRAPH_PATTERN}), PROMPT.format(length=300))
        formal = _call(rag.answer_schema(settings), FORMAL_PROMPT.format(length=limit * 2))
    except llm.LLMUnavailable as error:
        print(f"沒有完成：{error.message}（請先開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh）", file=sys.stderr)
        return 1

    short_ok = short.complete and length_ok(short, SHORT_LIMIT)
    print(f"1. 只限長度 maxLength {SHORT_LIMIT}：{'有照做' if short_ok else '沒照做'}（{_describe(short)}）")
    print(f"2. 只限不能換行（pattern）：{'有照做' if one_paragraph(paragraph) else '沒照做'}（{_describe(paragraph)}）")
    pattern_rule = rag.answer_schema(settings)["properties"]["answer"].get("pattern", "")
    print(f"3. 正式設定（maxLength {limit}＋pattern {pattern_rule}）：長度{'有' if length_ok(formal, limit) else '沒'}照做、"
          f"不能換行{'有' if one_paragraph(formal) else '沒'}照做（{_describe(formal)}）")
    flags = advice(short, formal, limit)
    if flags is None:
        print(f"→ 正式設定的輸出 JSON 沒寫完整（{formal.note}），長度和換行都對，不是加參數能解決的："
              "先停下來，把這次的結果傳給 M4")
        return 2
    if not flags:
        print("→ 正式設定可以直接用，照順序重測")
        return 0
    print(f"→ 正式設定有一項沒照做，重測的評估指令都加上：{' '.join(flags)}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

"""
文字正規化：讓「ＲＴＵ－０３」「rtu 03」「RTU-03」比對得起來，同時記住每個字原本在哪裡。

規則版在正規化後的文字上比對，但 field_sources 的 quote 一定要是原訊息裡的原文
（docs/01 第 5.3 節：field_sources 必須能回指原訊息），所以每個字都記下它來自原文的第幾個字。
"""

import re
import unicodedata
from dataclasses import dataclass

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

# 國字或阿拉伯數字（一到九十九），給樓層、號機、天數用
NUM = r"[0-9]{1,2}|[一二兩三四五六七八九十]{1,3}"


@dataclass(frozen=True)
class Normalized:
    """正規化後的文字。text[i] 這個字來自原文 raw[index[i]]。"""
    raw: str
    text: str
    index: tuple[int, ...]

    def quote(self, start: int, end: int) -> str:
        """正規化文字的 [start, end) 對回原文的那一段。"""
        if start >= end:
            return ""
        return self.raw[self.index[start]:self.index[end - 1] + 1]

    def quote_match(self, match: re.Match) -> str:
        return self.quote(match.start(), match.end())


def normalize(raw: str) -> Normalized:
    """
    全形轉半形、英文轉小寫、「臺」轉「台」、拿掉所有空白。

    空白全部拿掉：口語輸入常在奇怪的地方斷開（「RTU 03」「三 樓」）。
    一個字一個字處理，才記得住每個字原本的位置。
    """
    chars: list[str] = []
    index: list[int] = []
    for position, char in enumerate(raw):
        for out in unicodedata.normalize("NFKC", char).lower().replace("臺", "台"):
            if out.isspace():
                continue
            chars.append(out)
            index.append(position)
    return Normalized(raw=raw, text="".join(chars), index=tuple(index))


def cn_to_int(s: str) -> int | None:
    """阿拉伯數字或國字（一到九十九）轉整數，認不得就回 None。"""
    if s.isascii() and s.isdigit():
        return int(s)
    if not s or s.count("十") > 1 or any(ch not in _CN_DIGITS and ch != "十" for ch in s):
        return None
    if "十" not in s:
        return _CN_DIGITS[s] if len(s) == 1 else None
    tens, _, ones = s.partition("十")
    if len(tens) > 1 or len(ones) > 1:
        return None
    return (_CN_DIGITS[tens] if tens else 1) * 10 + (_CN_DIGITS[ones] if ones else 0)


# 句子在這些標點斷開；一個「子句」是規則版判斷的最小單位。
# 半形句點不算：「13.9 度」的小數點不是斷句（全形句點「。」才是）。
_CLAUSE_BREAK = re.compile(r"[，,。!！?？;；、\n]+")
# 頓號是列舉，不是斷句：「沒有煙、火花、燒焦味」的「沒有」管到後面每一項（判斷否定時用這個）
_SENTENCE_BREAK = re.compile(r"[，,。!！?？;；\n]+")


def clauses(norm: Normalized, split_enumeration: bool = True) -> list[tuple[int, int]]:
    """
    切成子句，回傳每個子句在正規化文字裡的 [start, end)。空的子句不算。
    split_enumeration=False 時不在頓號斷開（列舉的每一項跟前面的否定詞算同一句）。
    """
    spans, start = [], 0
    pattern = _CLAUSE_BREAK if split_enumeration else _SENTENCE_BREAK
    for match in pattern.finditer(norm.text):
        if match.start() > start:
            spans.append((start, match.start()))
        start = match.end()
    if start < len(norm.text):
        spans.append((start, len(norm.text)))
    return spans

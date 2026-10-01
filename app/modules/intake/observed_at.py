"""
時間說法換算成開始時間 observed_at（docs/01 第 4.2 節：ISO 8601 datetime；無法確認時保留 null）。

從舊 repo（hvac-repair-intake）的 onset 解析搬過來，多做兩件事：
1. 換算到「幾點」：契約範例「今天早上」→ 08:00。只講到日期時，時間填 00:00 並標 precision="day"，
   評估時只比日期，不假裝知道幾點。
2. 「現在」由呼叫端傳入（訊息的 sent_at），測試才能重現。

一句話裡有好幾個時間詞時取最早的：「昨天開始，今天更嚴重」問的是什麼時候開始，答案是昨天。
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal

from app.modules.intake.textnorm import NUM, Normalized, cn_to_int

Precision = Literal["hour", "day", "approx"]

_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

# (樣式, 幾天前, 預設幾點)。「現在」刻意不放：「現在還是不冷」講的是現況，不是開始時間。
_RELATIVE_WORDS: list[tuple[re.Pattern, int, int | None]] = [
    (re.compile(r"大前天"), 3, None),
    (re.compile(r"前天"), 2, None),
    (re.compile(r"昨晚|昨夜"), 1, 19),
    (re.compile(r"昨天|昨日"), 1, None),
    (re.compile(r"今早|一早"), 0, 8),
    (re.compile(r"今晚"), 0, 19),
    (re.compile(r"今天|今日"), 0, None),
]
# 只講時段、沒講哪一天，當作今天（「早上開始不冷」）
_PART_OF_DAY: list[tuple[re.Pattern, int]] = [
    (re.compile(r"凌晨|半夜"), 2),
    (re.compile(r"早上|上午|早晨"), 8),
    (re.compile(r"中午"), 12),
    (re.compile(r"下午"), 14),
    (re.compile(r"傍晚"), 17),
    (re.compile(r"晚上"), 19),
]
_JUST_NOW = re.compile(r"剛剛|剛才|剛開始|剛(?:發現|聽到)")
_CLOCK = re.compile(rf"(?P<h>{NUM})(?:點|時)(?P<half>半)?")
# 沒講哪一天、只講幾點（「大概是八點吧」「九點的時候」）：只認「點」不認「時」（「一時之間」），
# 前面是「有、差、快、早」的「一點」是程度（「有一點悶」），「一點點」也不是
_BARE_CLOCK = re.compile(rf"(?<![有差快慢多少早晚好])(?P<h>{NUM})點(?!點)(?P<half>半)?")
_HHMM = re.compile(r"(?<![0-9:])(?P<h>[0-9]{1,2}):(?P<m>[0-5][0-9])(?![0-9])")
# 講到年份的日期：「2026-9-18」「2026/09/18」「2026年9月18日」
_YMD_DATE = re.compile(r"(?P<y>20[0-9]{2})[-/年](?P<m>[0-9]{1,2})[-/月](?P<d>[0-9]{1,2})(?:日|號)?")
# 「早晚過冷、中午又降不下來」：時段講的是每天的狀況，不是開始時間
_HABITUAL_AFTER = re.compile(r".{0,3}?(?:又|會|都|總是|老是|就會)")
_HABITUAL_BEFORE = re.compile(r"(?:到了|一到|每到|每天|每次)$")
# 「現在是下午四點」講的是現在幾點；後面接「看到、發現」才是在說什麼時候發現的
_NOW_BEFORE = re.compile(r"現在(?:是|就是|大概|大約|差不多)?$")
_OBSERVED_AFTER = re.compile(r".{0,6}?(?:看到|發現|聽到|注意到|開始)")
_DAYS_AGO = re.compile(rf"(?P<n>{NUM})天(?:前|了)")
_WEEKS_AGO = re.compile(rf"(?P<n>{NUM})個?(?:禮拜|星期|週|周)(?:前|了)")
_LAST_WEEK = re.compile(r"上個?(?:禮拜|星期|週|周)(?P<d>[一二三四五六日天])")
_SLASH_DATE = re.compile(r"(?<![0-9])(?P<m>[0-9]{1,2})/(?P<d>[0-9]{1,2})(?![0-9])")
_CN_DATE = re.compile(r"(?P<m>[0-9]{1,2}|[一二三四五六七八九十]{1,3})月(?P<d>[0-9]{1,2}|[一二三四五六七八九十]{1,3})(?:日|號|号)")

# 講的是未來（例如約修理時間），不是開始時間 —— 換算前先整段遮掉，
# 否則「明天下午來修」裡的「下午」會被當成今天。用同樣長度的分隔符號遮，位置才不會跑掉。
_FUTURE = re.compile(
    r"(?:大後天|後天|明天|明早|明晚|隔天|改天|下個?(?:禮拜|星期|週|周)[一二三四五六日天]?)"
    r"(?:早上|上午|中午|下午|傍晚|晚上)?(?:" + NUM + r")?(?:點|時)?半?"
)
# 報修人說不知道什麼時候開始的
UNCERTAIN = re.compile(r"不確定|不知道|不清楚|不記得|忘了|沒注意|沒印象|說不準")


@dataclass(frozen=True)
class ObservedAt:
    value: datetime
    precision: Precision
    quote: str


def _mask_future(text: str) -> str:
    return _FUTURE.sub(lambda m: "|" * len(m.group(0)), text)


def _month_day(month: int, day: int, today: date) -> date | None:
    """只講月日時預設今年；算出來在未來就當作去年（十月講「12/25」是去年聖誕節）。"""
    for year in (today.year, today.year - 1):
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        if d <= today:
            return d
    return None


def _clock_hour(text: str, start: int, end: int) -> tuple[int, int, int] | None:
    """日期詞後面緊跟著的「幾點」，回傳 (小時, 分, 結束位置)。下午、晚上的「三點」是 15 點。"""
    match = _CLOCK.search(text, start, min(len(text), end + 8))
    if match is None or match.start() - end > 4:
        return None
    hour = cn_to_int(match.group("h"))
    if hour is None or hour > 23:
        return None
    between = text[start:match.start()]
    if hour < 12 and re.search(r"下午|傍晚|晚上|昨晚|今晚", between):
        hour += 12
    return hour, 30 if match.group("half") else 0, match.end()


def _habitual(text: str, m: re.Match) -> bool:
    """「中午又降不下來」「到了中午」「早上跟晚上會過冷」：講的是每天的狀況。後面接「開始」就是開始時間。"""
    if text.startswith("開始", m.end()):
        return False
    return bool(_HABITUAL_AFTER.match(text, m.end()) or _HABITUAL_BEFORE.search(text[max(0, m.start() - 3):m.start()]))


def _is_current_time(text: str, start: int, end: int) -> bool:
    """「現在是下午四點」是現在幾點，不是開始時間；「現在就是……看到的」是在說什麼時候發現的。"""
    return bool(_NOW_BEFORE.search(text[max(0, start - 6):start])) and not _OBSERVED_AFTER.match(text, end)


def _bare_clock(text: str, now: datetime) -> tuple[datetime, Precision, int, int] | None:
    """
    沒講哪一天的「幾點」，當作今天。「九點」沒說上午下午：取已經過去、離現在最近的那個
    （傍晚六點講「九點」是早上九點，講「五點」是下午五點）。「10:00」照寫的算。
    """
    for m in _HHMM.finditer(text):
        hour, minute = int(m.group("h")), int(m.group("m"))
        if hour <= 23:
            return datetime.combine(now.date(), time(hour, minute), tzinfo=now.tzinfo), "hour", m.start(), m.end()
    for m in _BARE_CLOCK.finditer(text):
        hour = cn_to_int(m.group("h"))
        if hour is None or hour > 23:
            continue
        minute = 30 if m.group("half") else 0
        candidates = [h for h in ({hour, hour + 12} if hour < 12 else {hour})
                      if datetime.combine(now.date(), time(h, minute), tzinfo=now.tzinfo) <= now]
        hour = max(candidates) if candidates else hour
        return datetime.combine(now.date(), time(hour, minute), tzinfo=now.tzinfo), "hour", m.start(), m.end()
    return None


def parse_observed_at(norm: Normalized, now: datetime) -> ObservedAt | None:
    """
    從一則訊息找出開始時間。now 是訊息的 sent_at（要帶時區）。
    找不到、或只有未來的時間，回 None。
    """
    text = _mask_future(norm.text)
    today = now.date()
    found: list[tuple[datetime, Precision, int, int]] = []

    def add(day: date, default_hour: int | None, start: int, end: int) -> None:
        clock = _clock_hour(text, start, end)
        part = next(((h, m) for p, h in _PART_OF_DAY if (m := p.search(text, end, min(len(text), end + 3)))), None)
        if clock is not None:
            hour, minute, end = clock
            precision: Precision = "hour"
        elif part is not None:
            hour, minute, end, precision = part[0], 0, part[1].end(), "hour"
        elif default_hour is not None:
            hour, minute, precision = default_hour, 0, "hour"
        else:
            hour, minute, precision = 0, 0, "day"
        found.append((datetime.combine(day, time(hour, minute), tzinfo=now.tzinfo), precision, start, end))

    for pattern, days, hour in _RELATIVE_WORDS:
        for m in pattern.finditer(text):
            add(today - timedelta(days=days), hour, m.start(), m.end())
    for m in _DAYS_AGO.finditer(text):
        if (n := cn_to_int(m.group("n"))) is not None:
            add(today - timedelta(days=n), None, m.start(), m.end())
    for m in _WEEKS_AGO.finditer(text):
        if (n := cn_to_int(m.group("n"))) is not None:
            add(today - timedelta(weeks=n), None, m.start(), m.end())
    for m in _LAST_WEEK.finditer(text):
        last_monday = today - timedelta(days=today.weekday() + 7)
        add(last_monday + timedelta(days=_WEEKDAYS[m.group("d")]), None, m.start(), m.end())
    for pattern in (_SLASH_DATE, _CN_DATE):
        for m in pattern.finditer(text):
            month, day = cn_to_int(m.group("m")), cn_to_int(m.group("d"))
            if month and day and (d := _month_day(month, day, today)) is not None:
                add(d, None, m.start(), m.end())
    for m in _YMD_DATE.finditer(text):
        try:
            d = date(int(m.group("y")), int(m.group("m")), int(m.group("d")))
        except ValueError:
            continue
        if d <= today:
            add(d, None, m.start(), m.end())

    if not found:
        # 沒講哪一天：時段（「早上開始不冷」）、幾點（「大概是八點吧」），都沒有才看「剛剛」
        part = next(((m, hour) for pattern, hour in _PART_OF_DAY for m in pattern.finditer(text)
                     if not _habitual(text, m)), None)
        if part is not None:
            add(today, part[1], part[0].start(), part[0].end())
        elif clock := _bare_clock(text, now):
            found.append(clock)
        elif m := _JUST_NOW.search(text):
            found.append((now.replace(second=0, microsecond=0), "approx", m.start(), m.end()))

    found = [item for item in found if item[0] <= now and not _is_current_time(text, item[2], item[3])]
    if not found:
        return None
    value, precision, start, end = min(found, key=lambda item: item[0])
    return ObservedAt(value=value, precision=precision, quote=norm.quote(start, end))

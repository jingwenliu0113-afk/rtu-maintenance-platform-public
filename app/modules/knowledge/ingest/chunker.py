"""
把擷取好的文字切成段落（chunk）（docs/04 第 5 節）

規則：
- 段落不跨頁（Precedent 不跨格），頁碼才不會錯。
- 碰到標題就換一段；同一個小節太長時，在行與行之間切開，下一段開頭重疊前一段的最後幾行（overlap）。
- 每一段記下它屬於哪個標題（section）和完整的標題路徑（heading_path）；標題會延續到下一頁。
- 連續幾行一樣大的標題（例如 ReliaTel 的「Economizer Fault Detection and」「Diagnostics」）接成一個標題。
- chunk_id = {document_id}-p{PDF 頁碼:03d}-c{同一頁的順序:02d}，跟契約範例（…-p42-c03）一樣；
  同樣的 PDF 和切法，在 Windows 和 Mac 切出來的 ID 一模一樣，引用才不會漂移。
"""

import hashlib
import re
from dataclasses import asdict, dataclass

from app.modules.knowledge.ingest.extract import PageText, TextLine

CHUNKER_VERSION = "chunker-v1"
MAX_CHARS = 1200      # 一段最多約 1200 字元（英文約 300 個 token）
OVERLAP_CHARS = 150   # 同一小節切開時，下一段重疊前一段最後約 150 字元（以整行為單位）
MIN_CHARS = 200       # 比這個短的尾巴，併進同一頁、同一小節的前一段
MIN_WORDS = 3         # 英文單字（3 個字母以上）少於這個數目的不算一段：單獨的 WARNING、版權行、漏掉的頁碼
_WORD = re.compile(r"[A-Za-z]{3,}")
# 目錄底下的內容不收：只有被截斷的標題，沒有實際資訊，搜尋時卻到處都會命中
SKIP_SECTIONS = {"table of contents", "contents"}


@dataclass
class Chunk:
    chunk_id: str
    document_id: str
    page: int                  # PDF 實際頁碼
    printed_page: int | None   # 手冊上印的頁碼（封面這類沒有頁碼的是 None）
    ordinal: int               # 同一頁裡的順序，從 1 開始
    section: str | None        # 最接近的標題
    heading_path: list[str]    # 從大到小的標題
    chapter: str | None        # 頁首的章名（ReliaTel 才有）
    locator: str               # 怎麼擷取的：raw，或 panel x,y,寬,高
    text: str                  # 手冊原文（保留換行）
    char_count: int
    sha256: str                # 原文的雜湊：之後重建索引時，用來確認段落內容沒變

    def to_dict(self) -> dict:
        return asdict(self)


def _merge_headings(lines: list[TextLine]) -> list[TextLine]:
    """連續、同一層級的標題行接成一行。"""
    merged: list[TextLine] = []
    for line in lines:
        if line.level and merged and merged[-1].level == line.level:
            merged[-1] = TextLine(f"{merged[-1].text} {line.text}", line.level)
        else:
            merged.append(line)
    return merged


def _overlap(lines: list[str]) -> list[str]:
    """前一段最後幾行，加起來不超過 OVERLAP_CHARS（至少留一行時才重疊，整行為單位）。"""
    kept: list[str] = []
    size = 0
    for line in reversed(lines):
        if size + len(line) > OVERLAP_CHARS:
            break
        kept.insert(0, line)
        size += len(line) + 1
    return kept if len(kept) < len(lines) else []


def chunk_document(document_id: str, units: list[PageText]) -> list[Chunk]:
    """切一份文件。units 要照頁碼順序（extract_document 回傳的就是）。"""
    chunks: list[Chunk] = []
    levels: list[str | None] = [None, None, None]  # 目前第 1～3 層的標題，延續到下一頁
    per_page: dict[int, int] = {}                   # 每一頁已經切了幾段

    def current_path() -> list[str]:
        return [title for title in levels if title]

    def emit(unit: PageText, lines: list[str], heading_path: list[str]) -> None:
        text = "\n".join(lines).strip()
        if len(_WORD.findall(text)) < MIN_WORDS:
            return
        if heading_path and heading_path[-1].lower() in SKIP_SECTIONS:
            return
        previous = chunks[-1] if chunks else None
        same_place = (previous is not None and previous.page == unit.page and previous.locator == unit.locator
                      and previous.heading_path == heading_path)
        if len(text) < MIN_CHARS and same_place and previous.char_count + len(text) <= MAX_CHARS * 1.25:
            # 短尾巴開頭可能是跟前一段重疊的幾行（overlap），併回去時拿掉，才不會重複
            before, tail = previous.text.split("\n"), text.split("\n")
            shared = next((size for size in range(min(len(before), len(tail)), 0, -1)
                           if before[-size:] == tail[:size]), 0)
            if not tail[shared:]:
                return
            previous.text = "\n".join(before + tail[shared:])
            previous.char_count = len(previous.text)
            previous.sha256 = hashlib.sha256(previous.text.encode("utf-8")).hexdigest()
            return
        per_page[unit.page] = per_page.get(unit.page, 0) + 1
        ordinal = per_page[unit.page]
        chunks.append(Chunk(
            chunk_id=f"{document_id}-p{unit.page:03d}-c{ordinal:02d}",
            document_id=document_id,
            page=unit.page,
            printed_page=unit.printed_page,
            ordinal=ordinal,
            section=heading_path[-1] if heading_path else None,
            heading_path=list(heading_path),
            chapter=unit.chapter,
            locator=unit.locator,
            text=text,
            char_count=len(text),
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        ))

    for unit in units:
        buffer: list[str] = []           # 這一段目前的行
        has_body = False                 # 這一段有沒有正文（只有標題的不算一段）
        buffer_path = current_path()     # 這一段屬於哪個標題（頁首沒有標題時，延續上一頁的）
        for line in _merge_headings(unit.lines):
            if line.level:
                if has_body:
                    emit(unit, buffer, buffer_path)
                    buffer, has_body = [], False
                levels[line.level - 1] = line.text
                levels[line.level:] = [None] * (3 - line.level)  # 換了大標題，底下的小標題就不算了
                buffer_path = current_path()
                buffer.append(line.text)
                continue
            if has_body and sum(len(text) + 1 for text in buffer) + len(line.text) > MAX_CHARS:
                emit(unit, buffer, buffer_path)
                buffer = _overlap(buffer)
            buffer.append(line.text)
            has_body = True
        if has_body:
            emit(unit, buffer, buffer_path)
    return chunks

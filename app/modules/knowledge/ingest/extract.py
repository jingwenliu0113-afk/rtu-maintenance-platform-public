"""
把手冊 PDF 轉成「一頁一頁、每行標好是標題還是正文」的文字（docs/04 第 5 節）

三份手冊的版面不一樣，規則寫在 LAYOUTS（每份文件一組）：
- ReliaTel（兩欄）、LBNL（單欄）：文字順序用 pdftotext -raw（左右欄不會混在同一行），
  每一行是不是標題，看 -bbox-layout 量到的字高（標題字比較大）。
- Precedent：每一頁是 4 欄 × 2 列、8 格的大折頁，每格是手冊的一頁（左上角的大數字是印刷頁碼）。
  照格子裁切，每格各自擷取；同一頁有兩個「Safety Hazards!」區塊也不會混在一起。
  格子的座標跟組長選型時用的一樣（evaluation/llm_bakeoff/verify_m4_evidence.py）。

頁碼一律用 PDF 的實際頁碼（第幾頁），點引用時直接開 #page=N；手冊上印的頁碼另外記在 printed_page。
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from app.modules.knowledge.ingest import poppler
from app.modules.knowledge.ingest.poppler import BoxLine

# 字高差多少以內算同一種字（pdftotext 量到的字高會有一點誤差）
HEIGHT_TOLERANCE = 0.15
# 目錄那種「標題 . . . . . . 12」的行：不是內容，會干擾搜尋
TOC_LEADER = re.compile(r"(?:\.\s?){5,}\s*\d+$")
# 沒有點點的目錄項目：「E2 Data point summary 5」（文字，最後是頁碼）。LBNL 的目錄長這樣
TOC_ENTRY = re.compile(r"\D.*[A-Za-z]{2,}.*\s\d{1,3}")
TOC_TITLES = {"table of contents", "contents"}
TOC_MIN_SHARE = 0.5  # 一頁裡至少一半的行像目錄項目，才算目錄頁


@dataclass(frozen=True)
class TextLine:
    """一行字。level：0 是正文，1～3 是標題（1 最大）。"""
    text: str
    level: int = 0


@dataclass
class PageText:
    """
    一個擷取單位：一般文件是一頁；Precedent 是一頁裡的一格。段落不會跨單位切。
    locator：怎麼擷取的（raw，或 panel x,y,寬,高），檢查程式用它重新擷取、核對原文。
    """
    page: int
    printed_page: int | None
    locator: str
    lines: list[TextLine] = field(default_factory=list)
    chapter: str | None = None
    toc_title: bool = False    # 這頁有「Table of Contents」「Contents」這種標題
    toc_share: float = 0.0     # 這頁有多少比例的行像目錄項目（結尾是頁碼，或有點點引線）
    is_toc: bool = False       # 目錄頁：整頁不切段落（mark_table_of_contents 判斷）


@dataclass(frozen=True)
class Layout:
    """一份文件的版面規則。字高單位是點；y 從頁面上緣往下算。"""
    heading_heights: dict[float, int]          # 字高 → 標題層級
    min_height: float = 6.0                    # 比這個小的字是圖裡的標籤（接線圖的 T、Y2……），略過
    header_max_y: float | None = None          # 這條線以上是頁首（ReliaTel 的章名）
    footer_min_y: float | None = None          # 這條線以下是頁尾（頁碼）
    heading_max_x: float | None = None         # 標題一定從左邊界開始（LBNL：擋掉表格的欄位名稱）
    numbered_heading: re.Pattern | None = None  # 跟正文一樣大、但有編號的標題（LBNL 的 E1.1）
    page_label: re.Pattern | None = None       # -raw 裡的頁碼行（ReliaTel 的「64 RT-SVD03N-EN」）
    label_height: float | None = None          # 印刷頁碼的字高（Precedent 每格左上角的數字）
    panels: tuple[tuple[int, int, int, int], ...] = ()  # 大折頁每一格的 (x, y, 寬, 高)，照印刷頁碼的順序
    min_panel_chars: int = 150                 # 格子裡的字少於這個數目就略過（Precedent 有兩格只有零星字母）


# Precedent：1224 × 792 點的頁面，每格 306 × 396
_PANELS = tuple((col * 306, row * 396, 306, 396) for row in (0, 1) for col in range(4))

LAYOUTS: dict[str, Layout] = {
    "TRANE-RELIATEL-SERVICE-RT-SVD03N-EN": Layout(
        heading_heights={17.8: 1, 14.0: 2, 11.2: 3},
        header_max_y=50,
        page_label=re.compile(r"(?:(\d+) RT-SVD03N-EN|RT-SVD03N-EN (\d+))"),
    ),
    "LBNL-RTU-DATASET-GUIDE-2022": Layout(
        heading_heights={14.0: 1, 12.0: 2},
        footer_min_y=735,
        heading_max_x=80,
        numbered_heading=re.compile(r"([ES]\d+(?:\.\d+)*)\s+(?:[-–]\s+)?[A-Z]\S*.*"),
    ),
    "TRANE-PRECEDENT-OWNER-RT-SVU03L-EN": Layout(
        heading_heights={12.8: 1, 10.1: 2, 8.7: 3},
        min_height=0,
        label_height=12.1,
        panels=_PANELS,
    ),
}


def normalize(text: str) -> str:
    """空白都變成一個空格（-raw、-layout、-bbox-layout 的空白不一樣，比對前先統一）。"""
    return " ".join(text.split())


def _same_height(height: float, expected: float) -> bool:
    return abs(height - expected) <= HEIGHT_TOLERANCE


def _box_kind(line: BoxLine, layout: Layout) -> str | int:
    """一行字是什麼：header、footer、label、small、body，或標題層級（1～3）。"""
    if layout.header_max_y is not None and line.y < layout.header_max_y:
        return "header"
    if layout.footer_min_y is not None and line.y >= layout.footer_min_y:
        return "footer"
    if layout.label_height is not None and _same_height(line.height, layout.label_height) and line.text.isdigit():
        return "label"
    if line.height < layout.min_height:
        return "small"
    at_margin = layout.heading_max_x is None or line.x <= layout.heading_max_x
    for height, level in layout.heading_heights.items():
        if _same_height(line.height, height) and at_margin:
            return level
    if layout.numbered_heading and at_margin:
        found = layout.numbered_heading.fullmatch(line.text)
        if found:
            return 2 + found.group(1).count(".")  # E1 → 2、E1.1 → 3
    return "body"


def classify_lines(text: str, boxes: list[BoxLine], layout: Layout, page: int, locator: str) -> PageText:
    """
    合併兩種擷取結果：文字和順序用 text（-raw 或裁切的 -layout），每一行的種類用 boxes（-bbox-layout 的字高和位置）。
    同一行字在兩邊的空白可能不同，所以用 normalize 後的文字對應。
    """
    kinds: dict[str, set] = {}
    for box in boxes:
        kinds.setdefault(normalize(box.text), set()).add(_box_kind(box, layout))

    result = PageText(page=page, printed_page=None, locator=locator)
    headers = [normalize(box.text) for box in boxes if _box_kind(box, layout) == "header"]
    result.chapter = " ".join(headers) or None
    for box in boxes:
        kind = _box_kind(box, layout)
        if kind in ("footer", "label") and box.text.isdigit():
            result.printed_page = int(box.text)

    total = entries = 0
    for raw in text.splitlines():
        line = normalize(raw)
        if not line:
            continue
        total += 1
        result.toc_title = result.toc_title or line.lower() in TOC_TITLES
        if TOC_LEADER.search(line) or TOC_ENTRY.fullmatch(line):
            entries += 1
        if TOC_LEADER.search(line):
            continue
        if layout.page_label and (found := layout.page_label.fullmatch(line)):
            result.printed_page = int(found.group(1) or found.group(2))
            continue
        line_kinds = kinds.get(line, set())
        if line_kinds and line_kinds <= {"header", "footer", "label", "small"}:
            continue  # 頁首、頁尾、頁碼、圖裡的小標籤：不是內容
        levels = [kind for kind in line_kinds if isinstance(kind, int)]
        level = min(levels) if levels and "body" not in line_kinds else 0
        result.lines.append(TextLine(text=line, level=level))
    result.toc_share = entries / total if total else 0.0
    return result


def mark_table_of_contents(units: list[PageText]) -> None:
    """
    標出目錄頁（units 要照頁碼順序）。目錄只有被截斷的標題和頁碼，沒有實際資訊，搜尋時卻到處都會命中。

    用整頁的內容判斷，不看章節：LBNL 的「Table of Contents」字比較小又置中，不會被認成標題；
    而且目錄後面那頁（LBNL 第 4 頁的導言）前面沒有標題，如果靠「目錄標題延續到下一個標題」來排除，導言也會一起被刪掉。
    - 有「Table of Contents」「Contents」標題、而且至少一半的行像目錄項目 → 目錄頁
    - 緊接在目錄頁後面、至少一半的行也像目錄項目 → 目錄的續頁（ReliaTel 的目錄有 6 頁）
    """
    previous_is_toc = False
    for unit in units:
        unit.is_toc = unit.toc_share >= TOC_MIN_SHARE and (unit.toc_title or previous_is_toc)
        previous_is_toc = unit.is_toc


def extract_document(pdf: Path, document_id: str, pdftotext: str | None = None) -> list[PageText]:
    """擷取一份文件，回傳每個擷取單位（一頁，或 Precedent 的一格）。"""
    layout = LAYOUTS[document_id]
    pdftotext = pdftotext or poppler.find_pdftotext()
    pages = poppler.bbox_pages(pdftotext, pdf)
    units = []
    for page_no, boxes in enumerate(pages, start=1):
        if not layout.panels:
            units.append(classify_lines(poppler.raw_page(pdftotext, pdf, page_no), boxes, layout, page_no, "raw"))
            continue
        for box in layout.panels:
            x, y, width, height = box
            inside = [line for line in boxes if x <= line.x < x + width and y <= line.y < y + height]
            unit = classify_lines(poppler.cropped_page(pdftotext, pdf, page_no, box), inside, layout, page_no,
                                  "panel " + ",".join(map(str, box)))
            if sum(len(line.text) for line in unit.lines if line.level == 0) >= layout.min_panel_chars:
                units.append(unit)
    units.sort(key=lambda unit: (unit.page, unit.printed_page or 0))
    mark_table_of_contents(units)
    return units

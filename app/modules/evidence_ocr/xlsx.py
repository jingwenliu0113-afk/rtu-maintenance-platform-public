"""
最小的 Excel（.xlsx）讀寫，只用 Python 內建的 zipfile 和 xml，不用另外裝套件（requirements.txt 不變）。

給 label_sheet.py 的核對表用：
- 寫：一個工作表、第一列是標題（凍結、可篩選）、文字自動換行、下拉選單、「開圖」超連結。
  超連結寫相對於這個 Excel 檔的路徑，Excel 會照檔案所在的資料夾去找圖，換電腦、Mac 也能開；
  存檔後連結還在（CSV 存不了連結，這是改用 .xlsx 的原因）。
- 圖片：可以把 PNG 直接嵌進表格（iPad 上沒有原圖資料夾也看得到）。
- 讀：第一個工作表，第一列當欄位名稱，回傳每一列 {欄位名稱: 文字}。
  Excel 存檔後文字會放在 sharedStrings，數字放在 <v>，兩種都讀得懂。
"""

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape, quoteattr

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"m": MAIN}

# 樣式編號（styles.xml 的 cellXfs 順序）
HEADER, LINK, WRAP = 1, 2, 3

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Default Extension="png" ContentType="image/png"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
{drawing}</Types>"""
DRAWING_TYPE = ('<Override PartName="/xl/drawings/drawing1.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>')
XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
EMU_PER_PIXEL = 9525

ROOT_RELS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{PKG_REL}">
<Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

WORKBOOK_RELS = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{PKG_REL}">
<Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="{REL}/styles" Target="styles.xml"/>
</Relationships>"""

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{MAIN}">
<fonts count="3">
<font><sz val="11"/><name val="Calibri"/><family val="2"/></font>
<font><b/><sz val="11"/><name val="Calibri"/><family val="2"/></font>
<font><u/><sz val="11"/><color rgb="FF0563C1"/><name val="Calibri"/><family val="2"/></font>
</fonts>
<fills count="3">
<fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFDDEBF7"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="4">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>
<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def column_letter(index: int) -> str:
    """0 → A、25 → Z、26 → AA。"""
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _column_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref).group(0)
    index = 0
    for char in letters:
        index = index * 26 + ord(char) - 64
    return index - 1


def _cell(ref: str, text: str, style: int) -> str:
    return (f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{escape(text)}</t></is></c>')


def png_size(data: bytes) -> tuple[int, int]:
    """PNG 的寬高（IHDR 區塊）。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG")
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def _drawing(anchors: list[tuple[int, int, int, int]]) -> str:
    """每張圖一個 oneCellAnchor：(欄, 列（0 起算，含標題）, 寬 px, 高 px)。圖跟著儲存格移動。"""
    parts = []
    for n, (col, row, width, height) in enumerate(anchors, start=1):
        parts.append(
            f'<xdr:oneCellAnchor><xdr:from><xdr:col>{col}</xdr:col><xdr:colOff>{4 * EMU_PER_PIXEL}</xdr:colOff>'
            f'<xdr:row>{row}</xdr:row><xdr:rowOff>{4 * EMU_PER_PIXEL}</xdr:rowOff></xdr:from>'
            f'<xdr:ext cx="{width * EMU_PER_PIXEL}" cy="{height * EMU_PER_PIXEL}"/>'
            f'<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="{n + 1}" name="圖 {n}"/>'
            f'<xdr:cNvPicPr><a:picLocks noChangeAspect="1"/></xdr:cNvPicPr></xdr:nvPicPr>'
            f'<xdr:blipFill><a:blip r:embed="rId{n}"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
            f'<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width * EMU_PER_PIXEL}" cy="{height * EMU_PER_PIXEL}"/>'
            f'</a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:pic>'
            f'<xdr:clientData/></xdr:oneCellAnchor>')
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<xdr:wsDr xmlns:xdr="{XDR}" xmlns:a="{A}" xmlns:r="{REL}">{"".join(parts)}</xdr:wsDr>')


def write_workbook(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]], *, sheet_name: str = "核對表",
                   widths: dict[str, float] | None = None, choices: dict[str, tuple[str, ...]] | None = None,
                   links: dict[tuple[int, str], str] | None = None, hidden: tuple[str, ...] = (),
                   images: dict[int, bytes] | None = None, image_column: str | None = None,
                   image_width: int = 320) -> None:
    """
    寫一個 .xlsx。
    widths：欄寬；choices：下拉選單（欄位 → 選項）；links：{(第幾列（0 起算，不含標題）, 欄位): 連結目標}；
    hidden：要藏起來的欄位；images：{第幾列: PNG}，嵌在 image_column 那一欄，寬 image_width px、等比例縮放。
    """
    widths, choices, links, images = widths or {}, choices or {}, links or {}, images or {}
    letters = {column: column_letter(i) for i, column in enumerate(columns)}
    last_row = len(rows) + 1
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{widths.get(column, 12)}" customWidth="1"'
                   + (' hidden="1"' if column in hidden else "") + "/>"
                   for i, column in enumerate(columns))
    anchors, heights = [], {}
    for index, data in sorted(images.items()):
        width, height = png_size(data)
        shown = (image_width, round(height * image_width / width))
        anchors.append((columns.index(image_column), index + 1, *shown))
        heights[index] = (shown[1] + 8) * 0.75      # 列高的單位是點（1 px = 0.75 點），上下各留 4 px
    lines = ['<row r="1">' + "".join(_cell(f"{letters[c]}1", c, HEADER) for c in columns) + "</row>"]
    for number, row in enumerate(rows, start=2):
        cells = []
        for column in columns:
            text = str(row.get(column) or "")
            style = LINK if (number - 2, column) in links else WRAP
            cells.append(_cell(f"{letters[column]}{number}", text, style))
        height = f' ht="{heights[number - 2]}" customHeight="1"' if number - 2 in heights else ""
        lines.append(f'<row r="{number}"{height}>' + "".join(cells) + "</row>")
    validations = "".join(
        f'<dataValidation type="list" allowBlank="1" showErrorMessage="1" sqref="{letters[column]}2:{letters[column]}{last_row}">'
        f'<formula1>"{escape(",".join(options))}"</formula1></dataValidation>'
        for column, options in choices.items() if column in letters)
    link_items = sorted(links.items())
    hyperlinks = "".join(f'<hyperlink ref="{letters[column]}{index + 2}" r:id="rId{n + 1}"/>'
                         for n, ((index, column), _) in enumerate(link_items))
    sheet = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}">'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        '<sheetFormatPr defaultRowHeight="15"/>'
        f"<cols>{cols}</cols><sheetData>{''.join(lines)}</sheetData>"
        f'<autoFilter ref="A1:{column_letter(len(columns) - 1)}{last_row}"/>'
        + (f'<dataValidations count="{len(choices)}">{validations}</dataValidations>' if validations else "")
        + (f"<hyperlinks>{hyperlinks}</hyperlinks>" if hyperlinks else "")
        + (f'<drawing r:id="rId{len(link_items) + 1}"/>' if anchors else "")
        + "</worksheet>"
    )
    sheet_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{PKG_REL}">'
        + "".join(f'<Relationship Id="rId{n + 1}" Type="{REL}/hyperlink" Target={quoteattr(target)} '
                  f'TargetMode="External"/>' for n, (_, target) in enumerate(link_items))
        + (f'<Relationship Id="rId{len(link_items) + 1}" Type="{REL}/drawing" Target="../drawings/drawing1.xml"/>'
           if anchors else "")
        + "</Relationships>"
    )
    workbook = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
        f'<sheet name={quoteattr(sheet_name)} sheetId="1" r:id="rId1"/></sheets>'
        f'<definedNames><definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">'
        f"{escape(repr(sheet_name).replace(chr(34), chr(39)))}!$A$1:${column_letter(len(columns) - 1)}${last_row}"
        f"</definedName></definedNames></workbook>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES.format(drawing=DRAWING_TYPE if anchors else ""))
        archive.writestr("_rels/.rels", ROOT_RELS)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", WORKBOOK_RELS)
        archive.writestr("xl/styles.xml", STYLES)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
        if link_items or anchors:
            archive.writestr("xl/worksheets/_rels/sheet1.xml.rels", sheet_rels)
        if anchors:
            archive.writestr("xl/drawings/drawing1.xml", _drawing(anchors))
            archive.writestr("xl/drawings/_rels/drawing1.xml.rels", (
                f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{PKG_REL}">'
                + "".join(f'<Relationship Id="rId{n}" Type="{REL}/image" Target="../media/image{n}.png"/>'
                          for n in range(1, len(anchors) + 1))
                + "</Relationships>"))
            for n, (_, data) in enumerate(sorted(images.items()), start=1):
                archive.writestr(f"xl/media/image{n}.png", data)


def _text(node: ElementTree.Element | None) -> str:
    """一格裡所有 <t> 的字串起來（Excel 有時候把一格拆成好幾段格式不同的字）。"""
    if node is None:
        return ""
    return "".join(t.text or "" for t in node.iter(f"{{{MAIN}}}t"))


def read_rows(path: Path) -> list[dict[str, str]]:
    """讀第一個工作表：第一列是欄位名稱，回傳每一列 {欄位名稱: 文字}。全空白的列略過。"""
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        first = workbook.find("m:sheets/m:sheet", NS)
        rel_id = first.get(f"{{{REL}}}id")
        rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels if r.get("Id") == rel_id)
        sheet_path = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = [_text(si) for si in ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))]
        sheet = ElementTree.fromstring(archive.read(sheet_path))

    table: list[dict[int, str]] = []
    for row in sheet.iter(f"{{{MAIN}}}row"):
        values: dict[int, str] = {}
        for cell in row.iter(f"{{{MAIN}}}c"):
            kind = cell.get("t")
            value = cell.find("m:v", NS)
            if kind == "s":
                text = shared[int(value.text)] if value is not None else ""
            elif kind == "inlineStr":
                text = _text(cell.find("m:is", NS))
            else:
                text = value.text if value is not None and value.text else ""
            values[_column_index(cell.get("r"))] = text
        table.append(values)
    if not table:
        return []
    header = table[0]
    result = []
    for values in table[1:]:
        if not any(v.strip() for v in values.values()):
            continue
        result.append({name: values.get(index, "") for index, name in header.items() if name})
    return result

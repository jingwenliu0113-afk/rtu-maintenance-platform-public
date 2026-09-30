"""
M4 第 2 步｜擷取與切段落的測試

不需要 PDF、poppler 和資料庫：用自己編的小例子測規則（GitHub 自動檢查上沒有手冊）。
真的手冊切得對不對，用檢查程式看：python -m app.modules.knowledge.ingest.check_chunks --all

在本機執行（在 rtu-maintenance-platform 資料夾裡）：
    pytest app/modules/knowledge -q
"""

import hashlib
import re

import pytest

from app.modules.knowledge.index import index_version_for
from app.modules.knowledge.ingest import build_chunks, chunker, poppler
from app.modules.knowledge.ingest.check_chunks import glued_words, lines_in_order
from app.modules.knowledge.ingest.chunker import chunk_document
from app.modules.knowledge.ingest.extract import (LAYOUTS, Layout, PageText, TextLine, classify_lines,
                                                  mark_table_of_contents)
from app.modules.knowledge.ingest.poppler import BoxLine, PopplerError

POPPLER_VERSION = ("pdftotext version 25.07.0\n"
                   "Copyright 2005-2025 The Poppler Developers - http://poppler.freedesktop.org\n"
                   "Copyright 1996-2011, 2022 Glyph & Cog, LLC")
XPDF_VERSION = "pdftotext version 4.06 [www.xpdfreader.com]\nCopyright 1996-2025 Glyph & Cog, LLC"


# ---------- poppler ----------

def test_poppler_version_is_accepted():
    assert poppler.check_is_poppler(POPPLER_VERSION) == "25.07.0"


def test_xpdf_is_rejected():
    """Git 附的 xpdf 切出來的文字跟 Mac 的 poppler 不一樣，換機器引用會對不上，所以直接擋下。"""
    with pytest.raises(PopplerError, match="不是 poppler"):
        poppler.check_is_poppler(XPDF_VERSION)


def test_missing_pdftotext_explains_how_to_install(monkeypatch):
    monkeypatch.delenv("PDFTOTEXT", raising=False)
    monkeypatch.setattr(poppler.shutil, "which", lambda name: None)
    with pytest.raises(PopplerError, match="winget install oschwartz10612.Poppler"):
        poppler.find_pdftotext()


def test_wrong_pdftotext_path_explains_what_to_fix(monkeypatch, tmp_path):
    monkeypatch.setenv("PDFTOTEXT", str(tmp_path / "no-such-pdftotext.exe"))
    with pytest.raises(PopplerError, match="PDFTOTEXT"):
        poppler.find_pdftotext()


def test_parse_bbox_keeps_pages_heights_and_positions():
    html = """<html><body><doc>
    <page width="612" height="792"><flow><block>
      <line><word xMin="54" yMin="100" xMax="90" yMax="114.0">Big</word>
            <word xMin="95" yMin="100" xMax="140" yMax="114.0">Heading</word></line>
      <line><word xMin="54" yMin="130" xMax="80" yMax="138.4">R&amp;D</word></line>
    </block></flow></page>
    <page width="612" height="792"></page>
    </doc></body></html>"""
    pages = poppler.parse_bbox(html)
    assert len(pages) == 2
    assert pages[0] == [BoxLine("Big Heading", 14.0, 54.0, 100.0), BoxLine("R&D", 8.4, 54.0, 130.0)]
    assert pages[1] == []


# ---------- 每一行是標題還是正文 ----------

COLUMNS = Layout(
    heading_heights={14.0: 1, 11.2: 2},
    header_max_y=50,
    page_label=re.compile(r"(?:(\d+) DOC-1|DOC-1 (\d+))"),
)


def test_raw_lines_get_heading_levels_from_font_height():
    boxes = [
        BoxLine("Chapter Name", 10.3, 300, 36),            # 頁首的章名
        BoxLine("Big Heading", 14.0, 54, 100),
        BoxLine("Sub Heading Part One", 11.2, 54, 120),
        BoxLine("Part Two", 11.2, 54, 134),
        BoxLine("Body text line one.", 8.4, 54, 150),
        BoxLine("T", 1.8, 200, 300),                        # 接線圖裡的小標籤
    ]
    raw = ("64 DOC-1\nBig Heading\nSub Heading   Part One\nPart Two\nBody text line one.\nT\n"
           "Introduction . . . . . . . . 12\nChapter Name\n")
    result = classify_lines(raw, boxes, COLUMNS, page=64, locator="raw")
    assert result.printed_page == 64
    assert result.chapter == "Chapter Name"
    assert result.lines == [
        TextLine("Big Heading", 1),
        TextLine("Sub Heading Part One", 2),   # 空白不同也對得上
        TextLine("Part Two", 2),
        TextLine("Body text line one.", 0),
    ]


def test_numbered_headings_and_footer_page_number():
    """LBNL：編號標題跟正文一樣大；表格的欄位名稱跟標題一樣大，但不在左邊界；頁尾數字是印刷頁碼。"""
    layout = LAYOUTS["LBNL-RTU-DATASET-GUIDE-2022"]
    boxes = [
        BoxLine("E1 - Building and system information", 11.0, 72, 167),
        BoxLine("E1.1 System type and diagram", 11.0, 72, 190),
        BoxLine("The RTU is a packaged unit.", 11.0, 72, 204),
        BoxLine("Items", 12.0, 200, 300),
        BoxLine("3", 10.0, 535, 744),
    ]
    raw = "E1 - Building and system information\nE1.1 System type and diagram\nThe RTU is a packaged unit.\nItems\n3\n"
    result = classify_lines(raw, boxes, layout, page=4, locator="raw")
    assert result.printed_page == 3
    assert [(line.text, line.level) for line in result.lines] == [
        ("E1 - Building and system information", 2),
        ("E1.1 System type and diagram", 3),
        ("The RTU is a packaged unit.", 0),
        ("Items", 0),
    ]


def test_panel_label_is_printed_page_not_content():
    """Precedent：每格左上角的大數字是印刷頁碼，不是內容。"""
    layout = LAYOUTS["TRANE-PRECEDENT-OWNER-RT-SVU03L-EN"]
    boxes = [BoxLine("6", 12.1, 612, 400), BoxLine("Air Filters", 10.1, 612, 420),
             BoxLine("Filters are to be used with this unit.", 7.3, 612, 440)]
    text = "6\n    Air Filters\n    Filters are to be used with this unit.\n"
    result = classify_lines(text, boxes, layout, page=1, locator="panel 612,396,306,396")
    assert result.printed_page == 6
    assert result.lines == [TextLine("Air Filters", 2), TextLine("Filters are to be used with this unit.", 0)]


def test_every_primary_document_has_a_layout():
    assert set(LAYOUTS) == {"TRANE-RELIATEL-SERVICE-RT-SVD03N-EN", "LBNL-RTU-DATASET-GUIDE-2022",
                            "TRANE-PRECEDENT-OWNER-RT-SVU03L-EN"}


# ---------- 切段落 ----------

def body(text):
    return TextLine(text, 0)


def heading(text, level=2):
    return TextLine(text, level)


def unit(page, lines, printed_page=None, locator="raw"):
    return PageText(page=page, printed_page=printed_page, locator=locator, lines=lines)


SENTENCE = "Check the damper actuator linkage and the command signal."


def test_each_heading_starts_a_new_chunk():
    chunks = chunk_document("DOC", [unit(42, [heading("Damper"), body(SENTENCE), heading("Filters"),
                                              body("Replace the filters every three months.")], printed_page=42)])
    assert [chunk.chunk_id for chunk in chunks] == ["DOC-p042-c01", "DOC-p042-c02"]
    assert [chunk.section for chunk in chunks] == ["Damper", "Filters"]
    assert chunks[0].text == f"Damper\n{SENTENCE}"
    assert chunks[0].printed_page == 42


def test_heading_continues_on_next_page():
    chunks = chunk_document("DOC", [unit(1, [heading("Chapter", 1), heading("Damper"), body(SENTENCE)]),
                                    unit(2, [body("Then check the feedback signal from the actuator.")])])
    assert chunks[1].page == 2
    assert chunks[1].section == "Damper"
    assert chunks[1].heading_path == ["Chapter", "Damper"]


def test_bigger_heading_clears_smaller_ones():
    chunks = chunk_document("DOC", [unit(1, [heading("Chapter", 1), heading("Damper"), body(SENTENCE),
                                             heading("Next Chapter", 1), body(SENTENCE)])])
    assert chunks[1].heading_path == ["Next Chapter"]


def test_consecutive_heading_lines_are_joined():
    """ReliaTel 的標題常常斷成兩行：Economizer Fault Detection and／Diagnostics。"""
    chunks = chunk_document("DOC", [unit(64, [heading("Economizer Fault Detection and", 3),
                                              heading("Diagnostics", 3), body(SENTENCE)])])
    assert chunks[0].section == "Economizer Fault Detection and Diagnostics"


def test_chunks_never_cross_pages():
    chunks = chunk_document("DOC", [unit(1, [heading("Damper"), body(SENTENCE)]), unit(2, [body(SENTENCE)])])
    assert [(chunk.page, chunk.ordinal) for chunk in chunks] == [(1, 1), (2, 1)]


def test_long_section_is_split_with_overlap():
    lines = [body((f"Line {number:02d}: " + "x " * 45).strip()) for number in range(30)]
    chunks = chunk_document("DOC", [unit(1, [heading("Long Section")] + lines)])
    assert len(chunks) > 1
    assert all(chunk.section == "Long Section" for chunk in chunks)
    assert all(chunk.char_count <= chunker.MAX_CHARS + 100 for chunk in chunks)
    for before, after in zip(chunks, chunks[1:]):
        assert after.text.split("\n")[0] in before.text.split("\n")  # 下一段開頭重疊前一段的最後幾行


def test_short_tail_is_merged_without_repeating_overlap_lines():
    """切開後剩下的短尾巴併回前一段時，重疊的那幾行不能重複出現（重複了，頁碼檢查會對不上）。"""
    lines = [body((f"Line {number:02d} " + "y " * 40).strip()) for number in range(13)]
    chunks = chunk_document("DOC", [unit(1, [heading("Section")] + lines)])
    for chunk in chunks:
        chunk_lines = chunk.text.split("\n")
        assert len(chunk_lines) == len(set(chunk_lines)), chunk.text
    assert chunks[-1].text.endswith(lines[-1].text)


def test_noise_is_not_a_chunk():
    chunks = chunk_document("DOC", [
        unit(3, [heading("Warnings"), body("WARNING")]),   # 單獨一個字
        unit(6, [heading("Only A Heading")]),              # 只有標題
    ])
    assert chunks == []


# ---------- 目錄頁 ----------

LBNL_TOC_PAGE = ("Table of Contents\nExperimental rooftop unit datasets 3\nE1 - Building and system information 3\n"
                 "E2 Data point summary 5\nE3 Faulty and fault-free scenarios 8\nSimulated rooftop unit data set 15\n")
LBNL_INTRO_PAGE = ("This documentation describes three curated rooftop unit (RTU) fault detection and diagnostics\n"
                   "data sets. In this documentation, the system information and input scenarios are detailed.\n")


def test_lbnl_style_table_of_contents_is_detected_without_dot_leaders():
    """LBNL 的目錄沒有點點引線（E2 Data point summary 5），標題字又小又置中，不會被認成標題。"""
    toc = classify_lines(LBNL_TOC_PAGE, [], COLUMNS, page=3, locator="raw")
    intro = classify_lines(LBNL_INTRO_PAGE, [], COLUMNS, page=4, locator="raw")
    assert toc.toc_title and toc.toc_share > 0.8
    assert not intro.toc_title and intro.toc_share == 0


def test_table_of_contents_page_is_skipped_but_following_intro_is_kept():
    """LBNL 第 3 頁是目錄；第 4 頁的導言前面沒有標題，不能被當成目錄的延續一起刪掉。"""
    units = [classify_lines(LBNL_TOC_PAGE, [], COLUMNS, page=3, locator="raw"),
             classify_lines(LBNL_INTRO_PAGE, [], COLUMNS, page=4, locator="raw")]
    mark_table_of_contents(units)
    assert [page.is_toc for page in units] == [True, False]
    chunks = chunk_document("DOC", units)
    assert [chunk.page for chunk in chunks] == [4]
    assert chunks[0].text.startswith("This documentation describes")
    assert chunks[0].section is None


def test_multi_page_table_of_contents_is_skipped():
    """ReliaTel 的目錄有 6 頁：續頁沒有目錄標題，但緊接在目錄後面、大部分是目錄項目。"""
    leaders = "\n".join(f"Section {number} . . . . . . . . {number + 10}" for number in range(8))
    first = classify_lines("Table of Contents\n" + leaders, [], COLUMNS, page=4, locator="raw")
    second = classify_lines("Potentiometer R13 Input Static\n" + leaders, [], COLUMNS, page=5, locator="raw")
    body_page = classify_lines("General Information\nReliaTel is an overall control system.\n", [], COLUMNS,
                               page=10, locator="raw")
    units = [first, second, body_page]
    mark_table_of_contents(units)
    assert [page.is_toc for page in units] == [True, True, False]
    assert [chunk.page for chunk in chunk_document("DOC", units)] == [10]


def test_table_with_numbers_is_not_mistaken_for_table_of_contents():
    """ReliaTel 第 195 頁有一半的行結尾是數字（表格），但前面沒有目錄，不能被刪掉。"""
    table = "\n".join(f"Setpoint input step {number} 1{number}" for number in range(6))
    page = classify_lines(table, [], COLUMNS, page=195, locator="raw")
    assert page.toc_share >= 0.5 and not page.toc_title
    mark_table_of_contents([page])
    assert not page.is_toc


def test_toc_headings_do_not_carry_over_to_next_page():
    """目錄頁整頁跳過，裡面的標題不會變成下一頁段落的章節。"""
    toc = unit(4, [heading("Table of Contents", 1), body("Damper Inspection 12")])
    toc.is_toc = True
    chunks = chunk_document("DOC", [toc, unit(5, [body(SENTENCE)])])
    assert [(chunk.page, chunk.section) for chunk in chunks] == [(5, None)]


def test_chunk_hash_and_size_match_text():
    chunk = chunk_document("DOC", [unit(1, [heading("Damper"), body(SENTENCE)])])[0]
    assert chunk.sha256 == hashlib.sha256(chunk.text.encode("utf-8")).hexdigest()
    assert chunk.char_count == len(chunk.text)


# ---------- 檢查程式 ----------

def test_glued_words_are_detected():
    """pypdf 讀 ReliaTel 會把字黏在一起；網址不算。"""
    assert glued_words("Thispublicationcoversinstallationandservice of units") == [
        "Thispublicationcoversinstallationandservice"]
    assert glued_words("See https://support.trane.com/hc/en-us/articleattachmentsverylongname") == []
    assert glued_words(SENTENCE) == []


def test_lines_must_appear_in_order_on_the_page():
    page = "Damper\nCheck the damper actuator\nlinkage and the command signal.\nFilters"
    assert lines_in_order("Damper\nlinkage and the command signal.", page) is None
    assert lines_in_order("linkage and the command signal.\nDamper", page) == "Damper"


# ---------- 只比對、不寫檔（build_chunks --check） ----------

def cut_result(pages):
    """假裝切好的結果：pages 是 {頁碼: 內文}；rag_manifest 只放比對會用到的欄位。"""
    chunks = chunk_document("DOC", [unit(page, [heading("Damper"), body(text)]) for page, text in pages.items()])
    set_sha = build_chunks.chunk_set_sha256(chunks)
    return chunks, {"chunk_set_sha256": set_sha, "extractor": {"version": "26.09.0"},
                    "documents": [{"document_id": "DOC", "chunks": len(chunks)}],
                    "index_version": index_version_for(set_sha)}


def committed(tmp_path, pages):
    """repo 裡已經提交的段落清單（寫進暫存資料夾）。"""
    chunks, manifest = cut_result(pages)
    build_chunks.write_outputs(chunks, manifest, tmp_path / "work" / "chunks.jsonl", tmp_path)
    return tmp_path


def test_check_same_chunks_has_no_differences(tmp_path):
    release = committed(tmp_path, {1: SENTENCE, 2: SENTENCE})
    chunks, manifest = cut_result({1: SENTENCE, 2: SENTENCE})
    assert build_chunks.compare(release, build_chunks.manifest_rows(chunks), manifest) == []


def test_check_lists_added_removed_and_changed_chunks(tmp_path):
    release = committed(tmp_path, {1: SENTENCE, 2: SENTENCE})
    chunks, manifest = cut_result({1: SENTENCE + " Replace the actuator.", 3: SENTENCE})
    manifest["extractor"]["version"] = "25.07.0"
    differences = build_chunks.compare(release, build_chunks.manifest_rows(chunks), manifest)
    assert "rag_manifest extractor.version：'26.09.0' → '25.07.0'" in differences
    assert any(line.startswith("rag_manifest index_version") for line in differences)
    assert "少了段落 DOC-p002-c01" in differences and "多了段落 DOC-p003-c01" in differences
    assert any(line.startswith("段落 DOC-p001-c01 變了：char_count") for line in differences)


def test_check_mode_writes_nothing(tmp_path, monkeypatch):
    """--check 只比對：repo 裡的兩個清單檔和段落檔都不會被蓋掉。"""
    release = committed(tmp_path, {1: SENTENCE})
    before = {path.name: path.read_bytes() for path in [*release.glob("*.*"), *(release / "work").glob("*")]}
    monkeypatch.setattr(build_chunks, "cut", lambda source_dir, manifest_csv: cut_result({1: SENTENCE, 2: SENTENCE}))
    _, differences = build_chunks.check(tmp_path / "pdfs", tmp_path / "document_manifest.csv", release)
    assert "多了段落 DOC-p002-c01" in differences
    assert {path.name: path.read_bytes() for path in [*release.glob("*.*"), *(release / "work").glob("*")]} == before

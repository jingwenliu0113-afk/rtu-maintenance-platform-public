"""
呼叫 poppler 的 pdftotext 讀 PDF 文字（docs/04 第 5 節：解析後不得失去頁碼）

為什麼一定要 poppler：
- 不用 pypdf：它讀 ReliaTel 手冊會把字黏在一起（Thispublicationcovers…），搜尋和模型都會壞掉。
- 不用 xpdf：Windows 的 Git 附了一個 xpdf 版的 pdftotext，參數和輸出都跟 poppler 不一樣；
  Windows 和 Mac 切出來的段落文字一不同，換到 Mac 引用就對不上。所以找到 xpdf 會直接停下來。

pdftotext 在哪裡：
1. 環境變數 PDFTOTEXT（完整路徑），有設定就用它；
2. 否則用 PATH 上找到的 pdftotext。
安裝：Windows 用 winget install oschwartz10612.Poppler；Mac 用 brew install poppler。
"""

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from html import unescape
from pathlib import Path


class PopplerError(RuntimeError):
    """找不到 poppler、找到的不是 poppler，或是 pdftotext 執行失敗。"""


@dataclass(frozen=True)
class BoxLine:
    """PDF 上的一行字：內容、字高（用來分辨標題和正文）、左上角位置（點，72 點 = 1 英吋）。"""
    text: str
    height: float
    x: float
    y: float


def find_pdftotext() -> str:
    """找到 poppler 的 pdftotext，回傳路徑。找不到或不是 poppler 就丟 PopplerError（訊息寫怎麼修）。"""
    path = os.environ.get("PDFTOTEXT") or shutil.which("pdftotext")
    if not path:
        raise PopplerError("找不到 pdftotext：請安裝 poppler（Windows：winget install oschwartz10612.Poppler；"
                           "Mac：brew install poppler），或用環境變數 PDFTOTEXT 指定完整路徑")
    check_is_poppler(version_text(path), path)
    return path


def version_text(path: str) -> str:
    """pdftotext -v 印出的版本資訊（poppler 和 xpdf 都印在 stderr）。"""
    try:
        result = subprocess.run([path, "-v"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise PopplerError(f"執行不了 {path}：請確認 poppler 已安裝，或環境變數 PDFTOTEXT 的路徑正確") from error
    return (result.stderr or result.stdout).strip()


def check_is_poppler(text: str, path: str = "pdftotext") -> str:
    """確認版本資訊是 poppler，回傳版本號（例如 25.07.0）；是 xpdf 或認不得就丟 PopplerError。"""
    if "poppler" not in text.lower():
        raise PopplerError(f"{path} 不是 poppler（{text.splitlines()[0] if text else '沒有版本資訊'}）。"
                           "Windows 的 Git Bash 會先找到 Git 附的 xpdf：請改用 Command Prompt，"
                           "或用環境變數 PDFTOTEXT 指定 poppler 的 pdftotext.exe")
    found = re.search(r"pdftotext version (\S+)", text)
    return found.group(1) if found else "unknown"


def _run(pdftotext: str, args: list[str], pdf: Path) -> str:
    result = subprocess.run([pdftotext, *args, str(pdf), "-"], capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        raise PopplerError(f"pdftotext 讀 {pdf.name} 失敗（代碼 {result.returncode}）")
    return result.stdout


def raw_page(pdftotext: str, pdf: Path, page: int) -> str:
    """一頁的文字，照 PDF 內部的順序（-raw）：兩欄排版的左右欄不會混在同一行。"""
    return _run(pdftotext, ["-f", str(page), "-l", str(page), "-raw"], pdf)


def cropped_page(pdftotext: str, pdf: Path, page: int, box: tuple[int, int, int, int]) -> str:
    """一頁裡指定方框（x, y, 寬, 高）的文字，照版面排（-layout）。Precedent 大折頁的每一格用這個。"""
    x, y, width, height = box
    return _run(pdftotext, ["-f", str(page), "-l", str(page), "-x", str(x), "-y", str(y), "-W", str(width),
                            "-H", str(height), "-r", "72", "-layout"], pdf)


_PAGE = re.compile(r"<page\b[^>]*>(.*?)</page>", re.S)
_LINE = re.compile(r"<line\b[^>]*>(.*?)</line>", re.S)
_WORD = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', re.S)


def parse_bbox(html: str) -> list[list[BoxLine]]:
    """把 pdftotext -bbox-layout 的輸出轉成「每一頁的每一行」。字高取那一行最高的字。"""
    pages = []
    for page in _PAGE.findall(html):
        lines = []
        for line in _LINE.findall(page):
            words = _WORD.findall(line)
            if not words:
                continue
            lines.append(BoxLine(
                text=" ".join(unescape(word[4]) for word in words),
                height=round(max(float(word[3]) - float(word[1]) for word in words), 1),
                x=float(words[0][0]),
                y=float(words[0][1]),
            ))
        pages.append(lines)
    return pages


def bbox_pages(pdftotext: str, pdf: Path) -> list[list[BoxLine]]:
    """整份文件每一頁的每一行（含字高和位置）。"""
    return parse_bbox(_run(pdftotext, ["-bbox-layout"], pdf))

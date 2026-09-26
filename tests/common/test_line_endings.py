"""
換行符號｜測試（docs/08 第 1 週：另一位組員能依 README 在自己的電腦重現）

Windows 的 Git 預設會把文字檔的換行改成 CRLF；檔案內容一變，雜湊檢查（Bootstrap、Golden Case、資料清單）就對不上。
所以 .gitattributes 規定：文字檔在每台電腦（Windows、Mac、GitHub 自動檢查）一律用 LF，大家拿到的檔案一模一樣。
另外，繁中 Windows 的 Python 沒指定編碼時會用 Big5 存檔，在 Mac 和自動檢查打開會變亂碼；所以文字檔一律要是 UTF-8。

不需要資料庫；不是 git 資料夾（例如下載 zip）時略過。
    pytest tests/common/test_line_endings.py -q
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_gitattributes_keeps_lf_on_every_computer():
    """.gitattributes 規定文字檔一律用 LF（Windows 的 Git 就不會改換行）。"""
    rules = [line.strip() for line in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()]
    assert "* text=auto eol=lf" in rules


@pytest.mark.skipif(not (ROOT / ".git").exists() or shutil.which("git") is None, reason="不是 git 資料夾")
def test_no_file_is_stored_with_crlf():
    """repo 裡沒有用 CRLF 存的文字檔（有的話，不同電腦拿到的內容會不一樣）。"""
    listing = subprocess.run(["git", "ls-files", "--eol"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    crlf = [line.split("\t")[-1] for line in listing.splitlines() if line.startswith(("i/crlf", "i/mixed"))]
    assert not crlf, f"這些檔案用 CRLF 存：{crlf}"


def is_utf8(data):
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def test_big5_file_is_caught():
    """檢查方法本身沒問題：用 Big5（繁中 Windows 的預設）存的中文會被認出來。"""
    assert is_utf8("報修受理".encode("utf-8"))
    assert not is_utf8("報修受理".encode("cp950"))


@pytest.mark.skipif(not (ROOT / ".git").exists() or shutil.which("git") is None, reason="不是 git 資料夾")
def test_every_text_file_is_utf8():
    """repo 裡的文字檔都是 UTF-8（圖片等二進位檔不算）。"""
    listing = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files", "--eol", "-z"], cwd=ROOT,
                             capture_output=True, encoding="utf-8", check=True).stdout
    entries = [entry for entry in listing.split("\0") if entry]
    text_files = [entry.split("\t", 1)[1] for entry in entries if not entry.startswith("i/-text")]
    assert text_files
    wrong = [path for path in text_files if (ROOT / path).is_file() and not is_utf8((ROOT / path).read_bytes())]
    assert not wrong, f"這些檔案不是 UTF-8（可能是在 Windows 用 Big5 存的）：{wrong}"

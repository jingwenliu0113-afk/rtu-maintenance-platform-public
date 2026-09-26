"""
換行符號｜測試（docs/08 第 1 週：另一位組員能依 README 在自己的電腦重現）

Windows 的 Git 預設會把文字檔的換行改成 CRLF；檔案內容一變，雜湊檢查（Bootstrap、Golden Case、資料清單）就對不上。
所以 .gitattributes 規定：文字檔在每台電腦（Windows、Mac、GitHub 自動檢查）一律用 LF，大家拿到的檔案一模一樣。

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

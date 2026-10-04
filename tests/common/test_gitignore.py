"""
不上傳 GitHub 的檔案｜測試（組長 2026-10-01：工作紀錄、個人筆記只留在自己電腦）

- 上傳之後就算刪掉，git 歷史裡還是看得到；之後專案公開，別人也看得到
- 用 git check-ignore 確認：任何資料夾裡的 WORKLOG.md、底線開頭 notes 結尾的筆記資料夾（例如 _m3_notes/）都不會被加進 git
- 密鑰檔 .env 也一起確認；專案本來就要提交的檔案（.env.example、程式）不能被誤擋

需要 git（自動檢查有）；不需要資料庫。
    pytest tests/common/test_gitignore.py -q
"""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def ignored(path: str) -> bool:
    """git 會不會擋下這個路徑（檔案不用真的存在；--no-index：不管它是不是已經在 git 裡）。"""
    return subprocess.run(["git", "check-ignore", "--no-index", "-q", path], cwd=ROOT).returncode == 0


@pytest.mark.parametrize("path", [
    "WORKLOG.md",
    "app/modules/fault_analysis/WORKLOG.md",
    "_m3_notes/08_步驟過程紀錄.md",
    "app/modules/evidence_ocr/_m2_notes/草稿.md",
    ".env",
    "runtime/evidence/案件照片.jpg",
    "runtime/evidence/nested/ocr_preview.png",
])
def test_private_files_are_not_committed(path):
    assert ignored(path), f"{path} 應該被 .gitignore 擋下（只留在自己電腦）"


@pytest.mark.parametrize("path", [
    ".env.example", "app/modules/intake/router.py", "README.md",
    "data_factory/releases/draft-v001/m2/images/phone/m2_phone_001.jpeg",
    "data_factory/releases/draft-v001/m2/labels.jsonl",
])
def test_project_files_are_still_committed(path):
    assert not ignored(path), f"{path} 不應該被 .gitignore 擋下"

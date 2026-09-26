"""
套件版本鎖定｜測試（docs/06 第 10 節：release manifest 要有 Python lockfile；組員、GitHub 自動檢查、正式 Mac 裝到一樣的版本）

- requirements.txt 列「要裝什麼」；constraints.txt 寫死每個套件的版本
- requirements.txt 裡有 -c constraints.txt，所以大家還是只要打 pip install -r requirements.txt
- constraints.txt 每一行都是「名稱==版本」；requirements.txt 的每個套件都寫死了
- 這台電腦裝的版本要跟 constraints.txt 一樣（不一樣就重新執行 pip install -r requirements.txt）

不需要資料庫。
    pytest tests/common/test_dependencies.py -q
"""

import re
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]


def lines(name):
    """檔案裡有內容的行（去掉註解和空白）。"""
    text = (ROOT / name).read_text(encoding="utf-8")
    return [line.split("#")[0].strip() for line in text.splitlines() if line.split("#")[0].strip()]


def pinned():
    return {canonicalize_name(line.split("==")[0]): line.split("==")[1] for line in lines("constraints.txt")}


def test_requirements_use_the_lock():
    """requirements.txt 會自動套用 constraints.txt，安裝指令不用改。"""
    assert "-c constraints.txt" in lines("requirements.txt")


def test_every_package_has_an_exact_version():
    """constraints.txt 每一行都是「名稱==版本」，不能是 >=、~= 這種會跑掉的寫法。"""
    for line in lines("constraints.txt"):
        assert re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9.+!-]+", line), line


def test_direct_requirements_are_pinned():
    """requirements.txt 列的每個套件，constraints.txt 都寫死了版本。"""
    direct = [Requirement(line) for line in lines("requirements.txt") if not line.startswith("-")]
    assert direct
    missing = [req.name for req in direct if canonicalize_name(req.name) not in pinned()]
    assert not missing, f"constraints.txt 少了：{missing}"


def test_installed_versions_match_the_lock():
    """這台電腦裝的版本跟 constraints.txt 一樣（這台電腦用不到的套件，例如 Windows 上的 uvloop，不用裝）。"""
    wrong = []
    for name, version in pinned().items():
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
        if installed != version:
            wrong.append(f"{name}：裝的是 {installed}，應該是 {version}")
    assert not wrong, "版本跟 constraints.txt 不一樣，請重新執行 pip install -r requirements.txt：\n" + "\n".join(wrong)

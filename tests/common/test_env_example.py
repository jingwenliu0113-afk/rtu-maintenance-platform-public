"""
環境變數範本｜測試（README：把 .env.example 複製成 .env 再填；.env 不上傳 GitHub）

- 程式會讀的設定都列在 .env.example，照範本複製就知道有哪些可以設
- 密鑰只放在 .env：範本裡 LINE 的兩個設定只有名稱、沒有值（tasks/M1 第 5 步）

不需要資料庫。
    pytest tests/common/test_env_example.py -q
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# 不放 .env 的設定：PDFTOTEXT 是 M4 切段落的命令列工具找 pdftotext 用的，設在系統的環境變數（找不到時的錯誤訊息有教）
NOT_IN_ENV_FILE = {"PDFTOTEXT"}
# 讀取：os.environ.get("X")、os.getenv("X")、os.environ["X"]（後面接單一個 = 是程式自己設定，不算；== 是比較，算讀取）
READS = re.compile(r"""os\.(?:environ\.get|getenv)\(\s*["']([A-Z0-9_]+)["']"""
                   r"""|os\.environ\[\s*["']([A-Z0-9_]+)["']\s*\](?!\s*=(?!=))""")


def example_settings() -> dict[str, str]:
    """.env.example 裡的設定：名稱 → 範本的值（# 開頭的是說明）。"""
    settings = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, _, value = line.partition("=")
            settings[name.strip()] = value.strip()
    return settings


def names_read_in(code: str) -> set[str]:
    """一段程式讀了哪些環境變數。"""
    return {match.group(1) or match.group(2) for match in READS.finditer(code)}


def settings_read_by_the_app() -> set[str]:
    """app/ 的程式（不含測試）讀了哪些環境變數。"""
    names = set()
    for path in (ROOT / "app").rglob("*.py"):
        if "tests" in path.parts:
            continue
        names |= names_read_in(path.read_text(encoding="utf-8"))
    return names


def test_only_reads_count():
    """程式自己設定的（os.environ["X"] = "1"）不是要人填的設定，不用列進範本；讀取才算（10/1 PR #26 被誤擋）。"""
    code = ('os.environ["SET_BY_CODE"] = "1"\n'
            'a = os.environ.get("READ_A")\n'
            'b = os.getenv("READ_B")\n'
            'c = os.environ["READ_C"] == "1"\n')
    assert names_read_in(code) == {"READ_A", "READ_B", "READ_C"}


def test_settings_read_by_the_app_are_listed():
    """程式讀的環境變數都在 .env.example；模組要新增設定，請在 PR 說明請組長加進範本。"""
    missing = sorted(settings_read_by_the_app() - set(example_settings()) - NOT_IN_ENV_FILE)
    assert not missing, f".env.example 少了這些設定：{missing}"


def test_line_settings_have_names_but_no_values():
    """LINE 的密鑰只能放在 .env、不能推上 GitHub：範本裡只有名稱，值是空的。"""
    settings = example_settings()
    for name in ("LINE_CHANNEL_SECRET", "LINE_CHANNEL_ACCESS_TOKEN"):
        assert name in settings, f".env.example 少了 {name}"
        assert settings[name] == "", f".env.example 的 {name} 不能填值（密鑰只放 .env）"

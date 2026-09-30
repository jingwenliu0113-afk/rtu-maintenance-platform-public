"""
展示要用的檔案（資產）在不在（docs/06 第 5.1 節：健康檢查回報資產狀態；docs/08 G2：Mac 資產路徑檢查；共用，組長）

現在檢查兩類：
- Golden Case 已經放進來的素材（fixtures/golden_case_001，進 git）；Golden Case 的手冊素材沒有檔案，算在下一類
- M4 清冊裡核准、已下載的手冊 PDF（data_factory/work/m4_sources；PDF 不進 git，每台電腦自己下載）

每個檔案：在、雜湊對 → ok；不在 → missing；內容跟記的雜湊不一樣 → hash_mismatch。
各模組的模型檔、索引定好位置後，在 expected() 加上去（要先跟組長說）。
"""

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_CASE_DIR = ROOT / "fixtures" / "golden_case_001"
M4_MANIFEST = ROOT / "data_factory" / "releases" / "draft-v001" / "m4" / "document_manifest.csv"
M4_SOURCES = ROOT / "data_factory" / "work" / "m4_sources"

# 整體狀態：取最嚴重的
_SEVERITY = {"ok": 0, "missing": 1, "hash_mismatch": 2}
# 算過的雜湊記起來（同一個檔案沒改過就不重算；手冊 PDF 有 11 MB）
_hash_cache: dict[tuple[str, int, int], str] = {}


def expected() -> list[dict[str, Any]]:
    """應該要有的檔案：{"name", "path", "sha256"}。"""
    items = []
    golden = json.loads((GOLDEN_CASE_DIR / "golden_case.json").read_text(encoding="utf-8"))
    for entry in golden["assets"]:
        if entry["status"] == "ready" and entry.get("path"):  # 手冊素材的 PDF 由下面 M4 清冊那一項檢查
            items.append({"name": f"Golden Case：{entry['asset_id']}", "path": GOLDEN_CASE_DIR / entry["path"],
                          "sha256": entry["sha256"]})
    with M4_MANIFEST.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["approved_for_poc"] == "true" and row["sha256"]:
                items.append({"name": f"M4 手冊：{row['document_id']}", "path": M4_SOURCES / row["local_filename"],
                              "sha256": row["sha256"]})
    return items


def _sha256(path: Path) -> str:
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _hash_cache:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        _hash_cache[key] = digest.hexdigest()
    return _hash_cache[key]


def check() -> list[dict[str, Any]]:
    """逐一檢查，每個檔案多一個 status：ok、missing 或 hash_mismatch。"""
    results = []
    for item in expected():
        path = Path(item["path"])
        if not path.is_file():
            status = "missing"
        else:
            status = "ok" if _sha256(path) == item["sha256"] else "hash_mismatch"
        results.append({**item, "status": status})
    return results


def status() -> str:
    """給健康檢查用：全部 ok 才是 ok，否則回最嚴重的那一種。"""
    return max((item["status"] for item in check()), key=_SEVERITY.__getitem__, default="ok")

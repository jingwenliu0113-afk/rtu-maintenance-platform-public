"""資料切分不可洩漏（docs/03 第 5 節）：同一個 case file 只能出現在一組。"""

import csv
import json
from collections import Counter
from pathlib import Path

import pytest

RELEASE_DIR = Path(__file__).resolve().parents[4] / "data_factory" / "releases" / "draft-v001" / "m3"
JSONL = RELEASE_DIR / "data_manifest.jsonl"
CSV = RELEASE_DIR / "data_manifest.csv"
LABELS = {"normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"}

pytestmark = pytest.mark.skipif(not JSONL.exists(), reason="還沒執行 prepare_m3，沒有 data_manifest.jsonl")


def manifest() -> list[dict]:
    return [json.loads(line) for line in JSONL.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_each_case_file_is_in_exactly_one_split():
    rows = manifest()
    by_file: dict[str, set[str]] = {}
    for row in rows:
        by_file.setdefault(row["archive_member"], set()).add(row["split"])
    leaked = {name: splits for name, splits in by_file.items() if len(splits) > 1}
    assert not leaked, f"同一個 case file 出現在多組：{leaked}"
    duplicated = [name for name, count in Counter(r["archive_member"] for r in rows).items() if count > 1]
    assert not duplicated, f"manifest 裡有重複的 case file：{duplicated}"


def test_no_shared_file_hash_across_splits():
    """同一份內容（sha256 相同）不能換個檔名出現在另一組。"""
    splits_by_hash: dict[str, set[str]] = {}
    for row in manifest():
        splits_by_hash.setdefault(row["sha256"], set()).add(row["split"])
    assert all(len(s) == 1 for s in splits_by_hash.values())


def test_group_id_is_the_case_file():
    for row in manifest():
        assert row["group_id"] == f"lbnl-file:{row['archive_member']}"
        assert row["row_or_window_random_split_forbidden"] is True


def test_every_label_has_train_validation_and_test():
    present = {(row["label"], row["split"]) for row in manifest()}
    for label in LABELS:
        for split in ("train", "validation", "test"):
            assert (label, split) in present, f"{label} 在 {split} 沒有任何 case file"


@pytest.mark.skipif(not CSV.exists(), reason="還沒產生 data_manifest.csv")
def test_csv_manifest_matches_jsonl():
    with CSV.open(encoding="utf-8") as handle:
        csv_rows = {row["archive_member"]: row for row in csv.DictReader(handle)}
    for row in manifest():
        assert csv_rows[row["archive_member"]]["split"] == row["split"]
        assert csv_rows[row["archive_member"]]["sha256"] == row["sha256"]


def test_feature_tables_do_not_share_windows_or_files():
    """已建好的特徵表（train／validation）之間不可有相同的 case file 或時窗。"""
    pytest.importorskip("pandas")
    cache = RELEASE_DIR.parents[2] / "work" / "m3" / "feature_cache"
    tables = {}
    for path in sorted(cache.glob("*_stride*.csv")) if cache.exists() else []:
        tables.setdefault(path.stem.split("_")[0], path)
    if len(tables) < 2:
        pytest.skip("還沒建特徵表")
    import pandas as pd
    files = {split: set(pd.read_csv(path)["archive_member"]) for split, path in tables.items()}
    names = list(files)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            assert not files[a] & files[b], f"{a} 與 {b} 共用 case file：{files[a] & files[b]}"

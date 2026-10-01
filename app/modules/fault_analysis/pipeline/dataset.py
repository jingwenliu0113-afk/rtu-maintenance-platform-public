"""
把 case files 切成時窗並算出特徵表。

每個時窗都走和 API 相同的「品質檢查 → 特徵計算」，訓練與推論的算法完全一致。
split 一律由 data_manifest.jsonl 決定（以整個 case file 為單位），這裡不做任何隨機切分。
"""

import hashlib

import pandas as pd

from app.modules.fault_analysis.features import FEATURE_NAMES, FEATURE_VERSION, NotEnoughOperation, compute_features
from app.modules.fault_analysis.pipeline.adapter import (
    EVAL_STRIDE_MINUTES,
    MANIFEST_PATH,
    RELEASE_DIR,
    TRAIN_STRIDE_MINUTES,
    iter_windows,
    load_case_file,
    manifest_rows,
    to_observations,
    window_id,
)
from app.modules.fault_analysis.quality import QUALITY_RULES, check_quality

CACHE_DIR = RELEASE_DIR.parents[2] / "work" / "m3" / "feature_cache"


def manifest_digest() -> str:
    return hashlib.sha256(MANIFEST_PATH.read_bytes()).hexdigest()[:12]


def build_feature_table(split: str, stride_minutes: int | None = None, use_cache: bool = True) -> pd.DataFrame:
    """
    回傳一列一個時窗：group_id（case file）、window_id、label、各特徵。
    train 預設用重疊時窗（stride 30 分鐘）；validation／test 預設不重疊。
    """
    if stride_minutes is None:
        stride_minutes = TRAIN_STRIDE_MINUTES if split == "train" else EVAL_STRIDE_MINUTES
    # 快取檔名帶上特徵版本、品質規則版本與資料清冊雜湊：程式或資料一改就自動重算，不會讀到舊表
    version = f"{FEATURE_VERSION}_{QUALITY_RULES['version']}_{manifest_digest()}"
    cache = CACHE_DIR / f"{split}_stride{stride_minutes}_{version}.csv"
    if use_cache and cache.exists():
        return pd.read_csv(cache)

    records = []
    for row in manifest_rows({split}):
        frame = load_case_file(RELEASE_DIR / row["local_path"])
        for start, piece in iter_windows(frame, stride_minutes):
            report = check_quality(to_observations(piece))
            if not report.passed:
                continue
            try:
                features = compute_features(report.series)
            except NotEnoughOperation:
                continue
            records.append({
                "group_id": row["group_id"],
                "archive_member": row["archive_member"],
                "window_id": window_id(row["archive_member"], start),
                "label": row["label"],
                **features,
            })
    table = pd.DataFrame.from_records(records, columns=["group_id", "archive_member", "window_id", "label", *FEATURE_NAMES])
    cache.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(cache, index=False, lineterminator="\n")
    return table


def load_window(archive_member: str, window: str) -> list[dict]:
    """取回某個時窗的 observations（展示頁範例、失敗案例分析用）。"""
    for row in manifest_rows({"train", "validation", "test"}):
        if row["archive_member"] != archive_member:
            continue
        frame = load_case_file(RELEASE_DIR / row["local_path"])
        for start, piece in iter_windows(frame, EVAL_STRIDE_MINUTES, operating_only=False):
            if window_id(archive_member, start) == window:
                return to_observations(piece)
    raise KeyError(window)

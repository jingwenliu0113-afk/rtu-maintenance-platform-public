"""
第三輪：拆清「校準」與「訓練資料量」＋ OOF 校準（計畫 v2＋v3＋v4 補充，組長 10/6 核定）。

只讀 train＋validation 39 個檔，絕不讀 test；不改 repo 的任何檔案（特徵常數只在本程式內暫時代換）。
每一個「從資料決定的常數」（Economizer 切換點、最小開度、混合空氣容許值）都只用當次模型的訓練檔估計：
外層每一組、每個 OOF 內層模型各自估；評估檔、被留出的檔、A1 的校準檔都不參與。

程式與測試在組長 10/6 要求下放進 repo，讓 REPORT 寫的「等價」「重跑相同」可以驗證：
  - 等價：tests/test_round3_oof.py 的等價測試（不需要真實資料，CI 會跑）
  - 重跑：python -m app.modules.fault_analysis.pipeline.round3_oof stage1 OUT_DIR
          python -m app.modules.fault_analysis.pipeline.round3_oof stage2 OUT_DIR
          python -m app.modules.fault_analysis.pipeline.round3_oof fixed3 OUT_DIR   # 固定 3°C 敏感度
          python -m app.modules.fault_analysis.pipeline.round3_summarize OUT_DIR
    stage1.jsonl 接上 stage2.jsonl 應與 reports/validation/round3_folds.jsonl 逐位元組相同
    （需要 LBNL 原始 case files 與相同的套件版本，見 constraints.txt）；OUT_DIR 建議放在 data_factory/work/m3/（不進 Git）
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import sys
import time
import warnings
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd


from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import RandomForestClassifier
from sklearn.frozen import FrozenEstimator
from sklearn.metrics import average_precision_score, f1_score
from sklearn.model_selection import StratifiedGroupKFold

from app.modules.fault_analysis import baseline
from app.modules.fault_analysis import features as feat_mod
from app.modules.fault_analysis import quality as quality_mod
from app.modules.fault_analysis.domain import KNOWN_LABELS
from app.modules.fault_analysis.features import FEATURE_NAMES, NotEnoughOperation, compute_features
from app.modules.fault_analysis.pipeline import fit_baseline
from app.modules.fault_analysis.pipeline import train as train_pipeline
from app.modules.fault_analysis.pipeline.adapter import (
    RELEASE_DIR, TRAIN_STRIDE_MINUTES, WINDOW_MINUTES, iter_windows, load_case_file, manifest_rows, to_observations)
from app.modules.fault_analysis.pipeline.evaluate import expected_calibration_error
from app.modules.fault_analysis.quality import QUALITY_RULES, check_quality
from app.modules.fault_analysis.service import unobservable_reason

LABELS = list(KNOWN_LABELS)
FAULTS = [x for x in LABELS if x != "normal"]
ECON = "incorrect_economizer_setpoint"
UNKNOWN = "unknown"
SEED = train_pipeline.SEED
RF_PARAMS = {"max_depth": None, "min_samples_leaf": 5, "max_features": "sqrt"}   # 凍結版（validation 選的）
SPLIT_SEEDS = [1, 2, 3, 4, 5]
N_SPLITS = 3
EVAL_STRIDE = 120

# 官方值（LBNL 說明文件 E1.2，ORNL 實驗 RTU 本身的設定；只在估計失敗時當備援）
OFFICIAL = {"changeover_c": 10.0, "min_position_pct": 10.0}
DOC_MA_ENABLE_C = (45 - 32) * 5 / 9
# v3 固定的估計規則
MINPOS_WARM_C, MINPOS_MIN_MINUTES = 15.0, 60
OPEN_ABOVE_MIN = 5.0
BIN_C, MIN_BIN_MINUTES, NEAR_C, NEAR_MIN_MINUTES = 0.5, 30, 3.0, 60
TOL_STEP_C, TOL_MIN_MINUTES = 0.5, 1000
FIXED_TOLERANCE_C = 3.0   # 敏感度對照用的原固定值


_TOLERANCE_OVERRIDE: float | None = None   # 只在「固定 3°C 敏感度」時設定


class EstimationFailed(Exception):
    pass


# ---------------------------------------------------------------------------
# 資料：39 個檔（train＋validation）
# ---------------------------------------------------------------------------

def load_files() -> list[dict]:
    rows = manifest_rows({"train", "validation"})
    assert len(rows) == 39 and all(r["split"] in ("train", "validation") for r in rows)
    files = []
    for i, row in enumerate(rows):
        path = RELEASE_DIR / row["local_path"]
        frame = load_case_file(path)
        raw = pd.read_csv(path, na_values=["NAN", "NaN", ""], usecols=["Datetime", "OCCU_MOD"])
        raw["timestamp"] = pd.to_datetime(raw["Datetime"]).dt.tz_localize(
            "America/New_York", ambiguous="NaT", nonexistent="NaT")
        frame = frame.merge(raw[["timestamp", "OCCU_MOD"]].dropna(subset=["timestamp"]), on="timestamp", how="left")
        name = Path(row["archive_member"]).stem
        m = re.search(r"Inc_Eco_SP_(-?\d+)_", name)
        files.append({"idx": i, "name": name, "label": row["label"], "split": row["split"], "frame": frame,
                      "eco_offset": float(m.group(1)) if m else None})
    return files


def raw_slots(frame: pd.DataFrame):
    """全部原始 2 小時時窗（每 120 分鐘一格）：不先排除風機停轉或筆數不足（組長 10/6）。"""
    if frame.empty:
        return
    window = pd.Timedelta(minutes=WINDOW_MINUTES)
    start = frame["timestamp"].iloc[0].floor("h")
    end = frame["timestamp"].iloc[-1]
    while start + window <= end + pd.Timedelta(minutes=1):
        yield start, frame[(frame["timestamp"] >= start) & (frame["timestamp"] < start + window)]
        start += pd.Timedelta(minutes=EVAL_STRIDE)


def mixing_deviation(oat, rat, mat) -> np.ndarray:
    """混合空氣超出 [min(外氣,回風), max(外氣,回風)] 的量（在區間內為 0）；與 quality.py 的判斷等價：
    違規 ⇔ deviation > 容許值。"""
    lo, hi = np.minimum(oat, rat), np.maximum(oat, rat)
    return np.maximum(np.maximum(lo - mat, mat - hi), 0.0)


@contextlib.contextmanager
def quality_rules(**overrides):
    """check_quality 讀模組層級的 QUALITY_RULES；這裡暫時代換，結束後還原（不改 repo 檔案）。"""
    old = quality_mod.QUALITY_RULES
    quality_mod.QUALITY_RULES = dict(old, **overrides)
    try:
        yield
    finally:
        quality_mod.QUALITY_RULES = old


class Window:
    """一個時窗：品質檢查中與容許值無關的部分先算好；容許值、特徵常數之後依當次模型代入。"""

    def __init__(self, file: dict, start, piece: pd.DataFrame, kind: str):
        self.file_idx, self.label, self.kind = file["idx"], file["label"], kind
        self.key = (file["idx"], kind, str(start))
        self.rows = len(piece)
        self.fan_on_minutes = int((piece["fan_status"] == 1).sum())
        obs = to_observations(piece.drop(columns=["OCCU_MOD"]))
        with quality_rules(mixing_tolerance_c=1e9):              # 先不算混合空氣那一條
            report = check_quality(obs) if obs else None
        self.passes_other = bool(report and report.passed)
        self.series = report.series if report else None
        if report and report.series:
            s = report.series
            trip = [(o, r, m) for o, r, m in zip(s["outdoor_air_temp_c"], s["return_air_temp_c"], s["mixed_air_temp_c"])
                    if o is not None and r is not None and m is not None]
            arr = np.array(trip, dtype=float).reshape(-1, 3)
            self.mix_dev = np.sort(mixing_deviation(arr[:, 0], arr[:, 1], arr[:, 2]))
        else:
            self.mix_dev = np.array([])
        self.econ_observable = None
        if file["eco_offset"] is not None:   # 第二節更正後的可觀測定義（只用來拆 recall，不參與任何決定）
            off = file["eco_offset"]
            lo, hi = sorted((OFFICIAL["changeover_c"], OFFICIAL["changeover_c"] - off))
            oat = piece["outdoor_air_temp_c"]
            ok = ((piece["fan_status"] == 1) & (piece["OCCU_MOD"] == 1) & (piece["mixed_air_temp_c"] > DOC_MA_ENABLE_C)
                  & (oat > lo) & (oat < hi))
            self.econ_observable = bool(ok.sum() >= 15)

    def passes(self, tolerance: float) -> bool:
        if not self.passes_other:
            return False
        checked = self.mix_dev.size
        violated = checked - np.searchsorted(self.mix_dev, tolerance, side="right")
        return not (checked and violated / checked > QUALITY_RULES["max_mixing_violation_ratio"])


def build_windows(files: list[dict]) -> dict[str, list[Window]]:
    train, evals = [], []
    for f in files:
        for start, piece in iter_windows(f["frame"], TRAIN_STRIDE_MINUTES):   # 訓練：照正式訓練流程（運轉中的重疊時窗）
            train.append(Window(f, start, piece, "train30"))
        for start, piece in raw_slots(f["frame"]):                          # 評估／校準：全部原始時窗
            evals.append(Window(f, start, piece, "raw120"))
    return {"train30": train, "raw120": evals}


# ---------------------------------------------------------------------------
# 常數估計（v3 第一節第 2 點；v4 補充第 1、2 點；分鐘按檔＋時間戳去重）
# ---------------------------------------------------------------------------

def _normal_minutes(files: list[dict], file_ids) -> pd.DataFrame:
    parts = []
    for i in file_ids:
        f = files[i]
        if f["label"] != "normal":
            continue
        d = f["frame"]
        d = d[(d["fan_status"] == 1) & d["outdoor_air_temp_c"].notna() & d["oa_damper_command_pct"].notna()]
        parts.append(d.assign(file_idx=i)[["file_idx", "timestamp", "outdoor_air_temp_c", "oa_damper_command_pct"]])
    if not parts:
        return pd.DataFrame(columns=["file_idx", "timestamp", "outdoor_air_temp_c", "oa_damper_command_pct"])
    return pd.concat(parts).drop_duplicates(["file_idx", "timestamp"])


def estimate_min_position(minutes: pd.DataFrame) -> dict:
    warm = minutes[minutes["outdoor_air_temp_c"] >= MINPOS_WARM_C]["oa_damper_command_pct"]
    if len(warm) < MINPOS_MIN_MINUTES:
        return {"ok": False, "reason": f"外氣 ≥ {MINPOS_WARM_C}°C 的分鐘只有 {len(warm)}（需 ≥ {MINPOS_MIN_MINUTES}）"}
    return {"ok": True, "value": float(round(float(np.median(warm)))), "minutes": int(len(warm))}


def estimate_changeover(minutes: pd.DataFrame, min_position: float) -> dict:
    oat = minutes["outdoor_air_temp_c"].to_numpy(float)
    is_open = (minutes["oa_damper_command_pct"].to_numpy(float) >= min_position + OPEN_ABOVE_MIN)
    bins = np.floor(oat / BIN_C) * BIN_C
    counts = pd.Series(bins).value_counts()
    valid_bins = np.sort(counts[counts >= MIN_BIN_MINUTES].index.to_numpy(float))
    if valid_bins.size < 2:
        return {"ok": False, "reason": "有效格子少於 2 個"}
    keep = np.isin(bins, valid_bins)
    o, y = oat[keep], is_open[keep]
    edges = np.append(valid_bins, valid_bins[-1] + BIN_C)
    errors = np.array([int(((o < t) != y).sum()) for t in edges])
    t = float(edges[int(np.argmin(errors))])          # argmin 取第一個 → 同分取較低的 t
    below, above = y[o < t], y[o >= t]
    near_below = int(((o < t) & (o >= t - NEAR_C)).sum())
    near_above = int(((o >= t) & (o < t + NEAR_C)).sum())
    info = {"t": t, "open_below": float(below.mean()) if below.size else None,
            "open_above": float(above.mean()) if above.size else None,
            "near_below": near_below, "near_above": near_above, "minutes": int(o.size)}
    if not (below.size and above.size and below.mean() >= 0.5 and above.mean() < 0.5):
        return {"ok": False, "reason": "t 兩側打開比例不符（下 ≥ 0.5、上 < 0.5）", **info}
    if near_below < NEAR_MIN_MINUTES or near_above < NEAR_MIN_MINUTES:
        return {"ok": False, "reason": f"t 兩側 {NEAR_C}°C 內分鐘不足（{near_below}／{near_above}，各需 ≥ {NEAR_MIN_MINUTES}）", **info}
    return {"ok": True, "value": t, **info}


def estimate_tolerance(files: list[dict], file_ids) -> dict:
    parts = []
    for i in file_ids:
        for start, piece in raw_slots(files[i]["frame"]):
            d = piece[(piece["fan_status"] == 1) & piece["outdoor_air_temp_c"].notna()
                      & piece["return_air_temp_c"].notna() & piece["mixed_air_temp_c"].notna()]
            parts.append(d.assign(file_idx=i))
    d = pd.concat(parts).drop_duplicates(["file_idx", "timestamp"]) if parts else pd.DataFrame()
    if len(d) < TOL_MIN_MINUTES:
        return {"ok": False, "reason": f"可用分鐘只有 {len(d)}（需 ≥ {TOL_MIN_MINUTES}）"}
    # 與 quality.py 相同：先四捨五入到 0.01（to_observations）再比較
    dev = mixing_deviation(d["outdoor_air_temp_c"].round(2).to_numpy(), d["return_air_temp_c"].round(2).to_numpy(),
                           d["mixed_air_temp_c"].round(2).to_numpy())
    value = math.ceil(round(float(dev.max()) / TOL_STEP_C, 9)) * TOL_STEP_C
    return {"ok": True, "value": float(value), "max_deviation": float(dev.max()), "minutes": int(len(d))}


def estimate_constants(files: list[dict], file_ids) -> dict:
    """回傳 {changeover_c, min_position_pct, tolerance_c, sources, details}；容許值估不出來 → EstimationFailed。"""
    file_ids = sorted(int(i) for i in file_ids)
    minutes = _normal_minutes(files, file_ids)
    mp = estimate_min_position(minutes)
    min_position = mp["value"] if mp["ok"] else OFFICIAL["min_position_pct"]
    co = estimate_changeover(minutes, min_position)
    tol = (estimate_tolerance(files, file_ids) if _TOLERANCE_OVERRIDE is None
           else {"ok": True, "value": _TOLERANCE_OVERRIDE, "fixed_for_sensitivity": True})
    if not tol["ok"]:
        raise EstimationFailed(f"混合空氣容許值：{tol['reason']}")
    return {
        "changeover_c": co["value"] if co["ok"] else OFFICIAL["changeover_c"],
        "min_position_pct": min_position,
        "tolerance_c": tol["value"],
        "sources": {"changeover_c": "estimated" if co["ok"] else "official_fallback",
                    "min_position_pct": "estimated" if mp["ok"] else "official_fallback",
                    "tolerance_c": "estimated" if _TOLERANCE_OVERRIDE is None else "fixed_sensitivity"},
        "details": {"min_position": mp, "changeover": co, "tolerance": tol,
                    "normal_files": [files[i]["name"] for i in file_ids if files[i]["label"] == "normal"]},
        "file_ids": file_ids,
    }


@contextlib.contextmanager
def feature_constants(changeover_c: float, min_position_pct: float):
    old = feat_mod.ECONOMIZER_CHANGEOVER_C, feat_mod.MIN_POSITION_PCT
    feat_mod.ECONOMIZER_CHANGEOVER_C, feat_mod.MIN_POSITION_PCT = changeover_c, min_position_pct
    try:
        yield
    finally:
        feat_mod.ECONOMIZER_CHANGEOVER_C, feat_mod.MIN_POSITION_PCT = old


_FEATURE_CACHE: dict = {}


def window_features(w: Window, changeover_c: float, min_position_pct: float) -> dict | None:
    """訓練時窗用正式訓練的 compute_features 預設（min_rows=30）；評估時窗照 API（min_rows=114）。"""
    key = (w.key, changeover_c, min_position_pct)
    if key not in _FEATURE_CACHE:
        min_rows = 30 if w.kind == "train30" else QUALITY_RULES["min_rows"]
        with feature_constants(changeover_c, min_position_pct):
            try:
                _FEATURE_CACHE[key] = compute_features(w.series, min_rows=min_rows)
            except NotEnoughOperation:
                _FEATURE_CACHE[key] = None
    return _FEATURE_CACHE[key]


def process(windows: list[Window], consts: dict, tolerance: float | None = None) -> dict:
    """依常數處理一批時窗：status（ok／quality／not_operating）、特徵矩陣（只有 ok 的）。"""
    tol = consts["tolerance_c"] if tolerance is None else tolerance
    status, feats = [], []
    for w in windows:
        if not w.passes(tol):
            status.append("quality")
            continue
        f = window_features(w, consts["changeover_c"], consts["min_position_pct"])
        if f is None:
            status.append("not_operating")
            continue
        status.append("ok")
        feats.append(f)
    status = np.array(status)
    x = np.array([[f[n] for n in FEATURE_NAMES] for f in feats], dtype=np.float32).reshape(-1, len(FEATURE_NAMES))
    return {"status": status, "x": x, "feats": feats, "y": np.array([w.label for w in windows]),
            "y_ok": np.array([w.label for w, s in zip(windows, status) if s == "ok"])}


# ---------------------------------------------------------------------------
# 模型與校準
# ---------------------------------------------------------------------------

def fit_forest(x: np.ndarray, y: np.ndarray) -> RandomForestClassifier:
    assert x.shape[1] == len(FEATURE_NAMES) == 23, "Random Forest 的輸入只能是 features-v2 的 23 個特徵"
    assert set(y) == set(LABELS), f"訓練資料必須四類齊全：{Counter(y)}"
    forest = RandomForestClassifier(n_estimators=300, class_weight="balanced", random_state=SEED, n_jobs=-1, **RF_PARAMS)
    forest.fit(x, y)
    forest.set_params(n_jobs=1)     # 推論單執行緒，結果逐位可重現（同 train.py）
    return forest


class OOFLookup(ClassifierMixin, BaseEstimator):
    """只回傳事先算好的留出機率（輸入是列號）。用來讓 CalibratedClassifierCV 在 OOF 機率上擬合校準器。"""

    def __init__(self, proba=None, classes=None):
        self.proba = proba
        self.classes = classes

    def fit(self, X=None, y=None):
        self.classes_ = np.array(self.classes)
        return self

    def predict_proba(self, X):
        return self.proba[np.asarray(X, dtype=int).ravel()]

    def predict(self, X):
        return self.classes_[self.predict_proba(X).argmax(axis=1)]


def fit_oof_calibrator(oof_proba: np.ndarray, oof_y: np.ndarray, classes, method: str,
                       final_forest) -> CalibratedClassifierCV:
    """在 OOF 機率上擬合一個校準器（只擬合一次，不重訓任何模型），再接到用完整訓練資料訓練的最終分類器。
    語意同 CalibratedClassifierCV(ensemble=False)；等價性由 test_r3.py 驗證。"""
    lookup = OOFLookup(oof_proba, list(classes)).fit()
    index = np.arange(len(oof_y)).reshape(-1, 1)
    cal = CalibratedClassifierCV(FrozenEstimator(lookup), method=method).fit(index, oof_y)
    assert len(cal.calibrated_classifiers_) == 1
    cal.calibrated_classifiers_[0].estimator = final_forest
    cal.estimator = FrozenEstimator(final_forest)
    if hasattr(cal, "n_features_in_"):
        cal.n_features_in_ = final_forest.n_features_in_
    return cal


def select_method(candidates: list[dict]) -> dict:
    """train.py 的規則：selective accuracy ≥ 0.85 且 coverage 最大的方法（同 train.main）。"""
    target = train_pipeline.TARGET_SELECTIVE_ACCURACY
    return max(candidates, key=lambda c: (c["thresholds"]["selective_accuracy"] >= target, c["thresholds"]["coverage"]))


def calibrate_on_holdout(forest, x_cal: np.ndarray, y_cal: np.ndarray) -> dict:
    """A1：現行做法（校準集 = 另外的檔；同 train.py，只是校準集換成內層 9 檔）。"""
    cands = []
    for method in train_pipeline.CALIBRATION_METHODS:
        cal = CalibratedClassifierCV(FrozenEstimator(forest), method=method).fit(x_cal, y_cal)
        th = train_pipeline.choose_thresholds(cal.predict_proba(x_cal), y_cal, cal.classes_)
        cands.append({"method": method, "calibrator": cal, "thresholds": th})
    return {"chosen": select_method(cands), "candidates": cands}


def calibrate_oof(oof_proba, oof_y, classes, final_forest) -> dict:
    cands = []
    index = np.arange(len(oof_y)).reshape(-1, 1)
    for method in train_pipeline.CALIBRATION_METHODS:
        lookup_cal = CalibratedClassifierCV(FrozenEstimator(OOFLookup(oof_proba, list(classes)).fit()),
                                            method=method).fit(index, oof_y)
        th = train_pipeline.choose_thresholds(lookup_cal.predict_proba(index), oof_y, lookup_cal.classes_)
        cands.append({"method": method, "calibrator": fit_oof_calibrator(oof_proba, oof_y, classes, method, final_forest),
                      "thresholds": th})
    return {"chosen": select_method(cands), "candidates": cands}


def inner_split(files: list[dict], tr: np.ndarray, s: int, k: int):
    """第二輪的內層切法原樣沿用（校準集剛好 1 個 normal、每種故障兩邊都有）。"""
    y = np.array([files[i]["label"] for i in tr])
    for attempt in range(50):
        rs = 10 * s + k + 1000 * attempt
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            splits = list(StratifiedGroupKFold(n_splits=N_SPLITS, shuffle=True, random_state=rs)
                          .split(np.zeros(len(tr)), y, np.arange(len(tr))))
        for fit_i, cal_i in splits:
            if ((y[cal_i] == "normal").sum() == 1 and (y[fit_i] == "normal").sum() == 1
                    and all((y[cal_i] == lab).any() and (y[fit_i] == lab).any() for lab in FAULTS)):
                return tr[fit_i], tr[cal_i], attempt
    raise SystemExit(f"找不到合格的內部切法 (seed={s}, fold={k})")


def a3s_groups(files: list[dict], tr: np.ndarray, s: int, k: int):
    """A3s：訓練折內 3 組分組留出；每個內層訓練集都要四類齊全，否則照固定順序換 seed。"""
    y = np.array([files[i]["label"] for i in tr])
    for attempt in range(50):
        rs = 10 * s + k + 1000 * attempt
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            splits = list(StratifiedGroupKFold(n_splits=N_SPLITS, shuffle=True, random_state=rs)
                          .split(np.zeros(len(tr)), y, np.arange(len(tr))))
        if all(set(y[fit_i]) == set(LABELS) for fit_i, _ in splits):
            return [(tr[fit_i], tr[out_i]) for fit_i, out_i in splits], attempt
    raise SystemExit(f"A3s 找不到四類齊全的分組 (seed={s}, fold={k})")


def outer_folds(files: list[dict]):
    y = np.array([f["label"] for f in files])
    for s in SPLIT_SEEDS:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            splits = list(StratifiedGroupKFold(n_splits=N_SPLITS, shuffle=True, random_state=s)
                          .split(np.zeros(len(files)), y, np.arange(len(files))))
        for k, (tr, va) in enumerate(splits):
            comp = Counter(y[va])
            assert comp["normal"] == 1 and all(comp[x] == 4 for x in FAULTS) and len(va) == 13, comp
            yield s, k, tr, va


# ---------------------------------------------------------------------------
# 評估（v4 補充第 1 點；組長 10/6 追加第 2、3 點）
# ---------------------------------------------------------------------------

def evaluate_arm(eval_windows, proc: dict, proba: np.ndarray | None, classes, thresholds: dict | None) -> dict:
    """proba：只對 status == ok 的時窗。拒答門檻 thresholds 為 None 時（未校準組）不套信心門檻與看不出來規則。"""
    y = proc["y"]
    n = len(y)
    status = proc["status"]
    ok = status == "ok"
    pred = np.array([UNKNOWN] * n, dtype=object)
    kept = np.zeros(n, bool)
    reason = np.array(["", ] * n, dtype=object)
    reason[status == "quality"] = "quality"
    reason[status == "not_operating"] = "not_operating"
    out: dict = {"n_raw": int(n), "n_with_proba": int(ok.sum())}
    if ok.any():
        classes = list(classes)
        p_ok = np.array(classes)[proba.argmax(axis=1)]
        pred[ok] = p_ok
        if thresholds is not None:
            conf_ok = ~train_pipeline.abstain_mask(proba, thresholds["confidence"], thresholds["margin"])
            unobs = np.array([unobservable_reason(f, lab) is not None for f, lab in zip(proc["feats"], p_ok)])
            k_ok = conf_ok & ~unobs
            r_ok = np.where(~conf_ok, "confidence", np.where(unobs, "unobservable", ""))
        else:
            k_ok = np.ones(ok.sum(), bool)
            r_ok = np.array([""] * int(ok.sum()), dtype=object)
        kept[ok] = k_ok
        reason[ok] = r_ok
        y_ok = proc["y_ok"]
        ece, _ = expected_calibration_error(proba, y_ok, classes)
        out["ece"] = ece
        out["ece_n"] = int(ok.sum())
        out["macro_pr_auc"] = float(np.mean([average_precision_score((y_ok == c).astype(int), proba[:, i])
                                             for i, c in enumerate(classes) if (y_ok == c).any()]))
        out["macro_f1_quality_passed_only"] = float(f1_score(y_ok, p_ok, labels=LABELS, average="macro", zero_division=0))
    else:
        out.update(ece=None, ece_n=0, macro_pr_auc=None, macro_f1_quality_passed_only=None)
    out["macro_f1"] = float(f1_score(y, pred.astype(str), labels=LABELS, average="macro", zero_division=0))
    out["recall"] = {c: float((pred[y == c] == c).mean()) for c in LABELS}
    normal = y == "normal"
    faults = np.isin(y, FAULTS)
    out["false_alarms"] = {"normal_windows": int(normal.sum()), "called_fault": int(np.isin(pred[normal], FAULTS).sum())}
    out["false_alarm_rate"] = out["false_alarms"]["called_fault"] / max(1, out["false_alarms"]["normal_windows"])
    out["missed_faults"] = {"fault_windows": int(faults.sum()), "called_normal": int((pred[faults] == "normal").sum())}
    out["missed_rate"] = out["missed_faults"]["called_normal"] / max(1, out["missed_faults"]["fault_windows"])
    out["confusion"] = {t: {p: int(((y == t) & (pred == p)).sum()) for p in LABELS + [UNKNOWN]} for t in LABELS}
    fan_short = np.array([w.fan_on_minutes < QUALITY_RULES["min_rows"] for w in eval_windows])
    out["blocked"] = {c: {"raw": int((y == c).sum()), "quality": int(((y == c) & (status == "quality")).sum()),
                          "not_operating": int(((y == c) & (status == "not_operating")).sum()),
                          # 另列：風機運轉不到 114 分鐘的時窗（多半是夜間停機），不論被哪一關擋下
                          "fan_off_or_short": int(((y == c) & (status != "ok") & fan_short).sum()),
                          "blocked_with_fan_running": int(((y == c) & (status != "ok") & ~fan_short).sum())}
                      for c in LABELS}
    out["coverage"] = float(kept.mean()) if thresholds is not None else float(ok.mean())
    out["selective_accuracy"] = float((pred[kept] == y[kept]).mean()) if kept.any() else None
    out["abstain"] = {r: int((reason == r).sum()) for r in ("quality", "not_operating", "confidence", "unobservable")}
    econ = np.array([w.econ_observable for w in eval_windows], dtype=object)
    is_econ = y == ECON
    for tag, mask in (("observable", is_econ & (econ == True)), ("not_observable", is_econ & (econ == False))):  # noqa: E712
        out[f"econ_recall_{tag}"] = {"windows": int(mask.sum()), "hit": int((pred[mask] == ECON).sum())}
    return out


def summarize_constants(c: dict) -> dict:
    return {k: c[k] for k in ("changeover_c", "min_position_pct", "tolerance_c", "sources")} | {
        "normal_files": c["details"]["normal_files"],
        "changeover_detail": {k: v for k, v in c["details"]["changeover"].items() if k != "ok"},
        "min_position_detail": c["details"]["min_position"], "tolerance_detail": c["details"]["tolerance"]}


def class_counts(files, ids, windows_y=None) -> dict:
    out = {"files": dict(Counter(files[i]["label"] for i in ids)), "n_files": int(len(ids))}
    if windows_y is not None:
        out["windows"] = dict(Counter(windows_y))
    return out


def train_set(files, windows, ids, consts):
    ws = [w for w in windows["train30"] if w.file_idx in set(int(i) for i in ids)]
    proc = process(ws, consts)
    ok = proc["status"] == "ok"
    return proc["x"], proc["y"][ok]


def eval_set(windows, ids):
    ids = set(int(i) for i in ids)
    return [w for w in windows["raw120"] if w.file_idx in ids]


def run_stage1(files, windows, s, k, tr, va) -> dict:
    rec = {"split_seed": s, "fold": k, "eval_files": [files[i]["name"] for i in va],
           "train_files": [files[i]["name"] for i in tr], "arms": {}, "evaluable": True}
    ev = eval_set(windows, va)
    fit_idx, cal_idx, attempt = inner_split(files, tr, s, k)
    cal_normal = [i for i in cal_idx if files[i]["label"] == "normal"]
    a0n_idx = np.array([i for i in tr if i not in cal_normal])
    rec["inner"] = {"attempt": attempt, "fit_files": [files[i]["name"] for i in fit_idx],
                    "cal_files": [files[i]["name"] for i in cal_idx],
                    "a0n_dropped_normal": [files[i]["name"] for i in cal_normal]}
    try:
        c_tr = estimate_constants(files, tr)
        c_fit = estimate_constants(files, fit_idx)
        c_a0n = estimate_constants(files, a0n_idx)
    except EstimationFailed as exc:
        rec.update(evaluable=False, reason=str(exc))
        return rec
    rec["constants"] = {"A0_tr26": summarize_constants(c_tr), "A1A2_fit17": summarize_constants(c_fit),
                        "A0n_25": summarize_constants(c_a0n)}

    for arm, ids, consts in (("A0", tr, c_tr), ("A0n", a0n_idx, c_a0n)):
        x, y = train_set(files, windows, ids, consts)
        forest = fit_forest(x, y)
        proc = process(ev, consts)
        proba = forest.predict_proba(proc["x"]) if len(proc["x"]) else None
        rec["arms"][arm] = {"training": class_counts(files, ids, y), **evaluate_arm(ev, proc, proba, forest.classes_, None)}
        if arm == "A0":
            # R-exp：同一組常數、規則門檻只用訓練折決定（實驗對照規則版，不是凍結的 rule-baseline-v1）
            tw = [w for w in windows["train30"] if w.file_idx in set(int(i) for i in tr)]
            tproc = process(tw, consts)
            rules, train_f1, tried = fit_rules(tproc["feats"], tproc["y_ok"])
            pred_ok = np.array([baseline.classify(f, rules).label for f in proc["feats"]])
            onehot = np.array([[1.0 if p == c else 0.0 for c in LABELS] for p in pred_ok]).reshape(-1, len(LABELS))
            r = evaluate_arm(ev, proc, onehot if len(pred_ok) else None, LABELS, None)
            for key in ("ece", "ece_n", "macro_pr_auc"):     # 規則版沒有機率，不填假的
                r[key] = None
            rec["arms"]["R_exp"] = {"rules": {k: v for k, v in rules.items() if k != "version"},
                                    "train_macro_f1": train_f1, **r}

    # A1／A2：同一個 17 檔模型
    x, y = train_set(files, windows, fit_idx, c_fit)
    m17 = fit_forest(x, y)
    proc = process(ev, c_fit)
    proba_raw = m17.predict_proba(proc["x"])
    rec["arms"]["A2"] = {"training": class_counts(files, fit_idx, y),
                         **evaluate_arm(ev, proc, proba_raw, m17.classes_, None)}
    calp = process(eval_set(windows, cal_idx), c_fit)
    sel = calibrate_on_holdout(m17, calp["x"], calp["y_ok"])
    ch = sel["chosen"]
    rec["arms"]["A1"] = {"training": class_counts(files, fit_idx, y),
                         "calibration": {"files": [files[i]["name"] for i in cal_idx], "windows": int(len(calp["y_ok"])),
                                         "method": ch["method"], "thresholds": _th(ch["thresholds"]),
                                         "candidates": [{"method": c["method"], **_th(c["thresholds"])} for c in sel["candidates"]]},
                         **evaluate_arm(ev, proc, ch["calibrator"].predict_proba(proc["x"]), ch["calibrator"].classes_,
                                        ch["thresholds"])}
    return rec


def _th(t: dict) -> dict:
    return {k: v for k, v in t.items() if k != "rule"} | {"rule": t.get("rule")}


def fit_rules(feats: list[dict], y: np.ndarray):
    """規則版門檻網格搜尋（與 fit_baseline 相同的網格、迭代順序與嚴格大於的 tie-break）。"""
    best, best_score, tried = None, -np.inf, 0
    import itertools
    for values in itertools.product(*fit_baseline.GRID.values()):
        rules = dict(zip(fit_baseline.GRID, values), version=fit_baseline.VERSION)
        if rules["bias_low_c"] >= rules["bias_high_c"]:
            continue
        tried += 1
        pred = [baseline.classify(f, rules).label for f in feats]
        score = f1_score(y, pred, labels=LABELS, average="macro", zero_division=0)
        if score > best_score:
            best, best_score = rules, score
    return best, float(best_score), tried


def oof_predictions(files, windows, tr, groups) -> dict:
    """groups：[(內層訓練檔, 留出檔)]。每個留出檔的預測來自沒看過它的模型；常數只用內層訓練檔估。"""
    probas, ys, sources, inner_consts = [], [], [], []
    classes = None
    for fit_ids, out_ids in groups:
        consts = estimate_constants(files, fit_ids)     # EstimationFailed 由呼叫端處理（A3 無法完成）
        x, y = train_set(files, windows, fit_ids, consts)
        assert set(y) == set(LABELS)
        forest = fit_forest(x, y)
        classes = list(forest.classes_) if classes is None else classes
        assert list(forest.classes_) == classes
        proc = process(eval_set(windows, out_ids), consts)
        if len(proc["x"]):
            probas.append(forest.predict_proba(proc["x"]))
            ys.append(proc["y_ok"])
            sources += [tuple(sorted(int(i) for i in out_ids))] * len(proc["y_ok"])
        inner_consts.append({"held_out": [files[i]["name"] for i in out_ids], "n_train_files": int(len(fit_ids)),
                             "changeover_c": consts["changeover_c"], "min_position_pct": consts["min_position_pct"],
                             "tolerance_c": consts["tolerance_c"], "sources": consts["sources"],
                             "oof_windows": int(len(proc["y_ok"]))})
    all_out = sorted(int(i) for _, o in groups for i in o)
    assert all_out == sorted(int(i) for i in tr), "每個訓練檔都要剛好被留出一次"
    return {"proba": np.vstack(probas), "y": np.concatenate(ys), "classes": classes, "inner": inner_consts}


def run_a3_like(files, windows, tr, va, groups, tolerance_override=None) -> dict:
    ev = eval_set(windows, va)
    try:
        oof = oof_predictions(files, windows, tr, groups)
        c_tr = estimate_constants(files, tr)
    except EstimationFailed as exc:
        return {"completed": False, "reason": str(exc)}
    if set(oof["y"]) != set(LABELS):
        return {"completed": False, "reason": f"OOF 預測缺類別：{Counter(oof['y'])}"}
    x, y = train_set(files, windows, tr, c_tr)
    final = fit_forest(x, y)
    assert list(final.classes_) == oof["classes"]
    sel = calibrate_oof(oof["proba"], oof["y"], oof["classes"], final)
    ch = sel["chosen"]
    consts = c_tr if tolerance_override is None else dict(c_tr, tolerance_c=tolerance_override)
    proc = process(ev, consts)
    return {"completed": True, "training": class_counts(files, tr, y), "constants": summarize_constants(c_tr),
            "oof": {"windows": int(len(oof["y"])), "by_class": dict(Counter(oof["y"])), "inner": oof["inner"]},
            "calibration": {"method": ch["method"], "thresholds": _th(ch["thresholds"]),
                            "candidates": [{"method": c["method"], **_th(c["thresholds"])} for c in sel["candidates"]]},
            **evaluate_arm(ev, proc, ch["calibrator"].predict_proba(proc["x"]), ch["calibrator"].classes_, ch["thresholds"])}


def run_stage2(files, windows, s, k, tr, va) -> dict:
    rec = {"split_seed": s, "fold": k, "eval_files": [files[i]["name"] for i in va], "arms": {}}
    lofo = [(np.array([j for j in tr if j != i]), np.array([i])) for i in tr]
    rec["arms"]["A3"] = run_a3_like(files, windows, tr, va, lofo)
    groups, attempt = a3s_groups(files, tr, s, k)
    rec["arms"]["A3s"] = run_a3_like(files, windows, tr, va, groups) | {"group_attempt": attempt}
    return rec


def run_sensitivity_fixed3(files, windows, s, k, tr, va) -> dict:
    """固定 3°C 敏感度：A1 與 A3 的品質容許值改用原固定 3°C（其他常數照每次估計），只報告。"""
    global _TOLERANCE_OVERRIDE
    rec = {"split_seed": s, "fold": k, "arms": {}}
    ev = eval_set(windows, va)
    fit_idx, cal_idx, _ = inner_split(files, tr, s, k)
    _TOLERANCE_OVERRIDE = FIXED_TOLERANCE_C
    try:
        c_fit = estimate_constants(files, fit_idx)
    finally:
        _TOLERANCE_OVERRIDE = None
    ws = [w for w in windows["train30"] if w.file_idx in set(int(i) for i in fit_idx)]
    tp = process(ws, c_fit)
    m17 = fit_forest(tp["x"], tp["y_ok"])
    proc = process(ev, c_fit)
    calp = process(eval_set(windows, cal_idx), c_fit)
    ch = calibrate_on_holdout(m17, calp["x"], calp["y_ok"])["chosen"]
    rec["arms"]["A1_fixed3"] = evaluate_arm(ev, proc, ch["calibrator"].predict_proba(proc["x"]), ch["calibrator"].classes_,
                                            ch["thresholds"]) | {"method": ch["method"]}
    # A3 固定 3°C：內層與最終模型的品質規則都用 3°C
    _TOLERANCE_OVERRIDE = FIXED_TOLERANCE_C
    try:
        lofo = [(np.array([j for j in tr if j != i]), np.array([i])) for i in tr]
        rec["arms"]["A3_fixed3"] = run_a3_like(files, windows, tr, va, lofo)
    finally:
        _TOLERANCE_OVERRIDE = None
    return rec


def main() -> None:
    stage, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    files = load_files()
    windows = build_windows(files)
    print(f"載入 {len(files)} 檔；訓練時窗 {len(windows['train30'])}、原始時窗 {len(windows['raw120'])}（{time.time()-t0:.0f}s）",
          flush=True)
    runner = {"stage1": run_stage1, "stage2": run_stage2, "fixed3": run_sensitivity_fixed3}[stage]
    path = out / f"{stage}.jsonl"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for s, k, tr, va in outer_folds(files):
            rec = runner(files, windows, s, k, tr, va)
            handle.write(json.dumps(rec, ensure_ascii=False, default=_json) + "\n")
            handle.flush()
            arms = rec.get("arms", {})
            brief = {a: round(v["macro_f1"], 3) for a, v in arms.items() if isinstance(v, dict) and "macro_f1" in v}
            print(f"seed {s} fold {k}: {brief}（{time.time()-t0:.0f}s）", flush=True)
    print("完成", path)


def _json(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.bool_,)):
        return bool(o)
    return str(o)


if __name__ == "__main__":
    main()

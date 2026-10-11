"""
第四輪：混合模型（REPORT 第 7 節的事先規則第 3 版，組長 2026-10-10 確認後才跑）。

候選 H：features-v2 的 23 個特徵＋7 個規則特徵（R1／R2／R3 各自成立與否、規則版判斷的四類 one-hot），
Random Forest 超參數同凍結版，OOF 校準同第三輪 A3。只讀 train＋validation 39 個檔，絕不讀 test；
不改 repo 的任何檔案，實驗模型不存檔（不碰 artifacts/rf_model.pkl、artifacts/baseline_rules.json）。

規則特徵一律用「沒看過這個檔」的規則算（REPORT 7.2）。設 T 是某個模型的訓練檔集合：
  - T 裡每個檔 f 的規則特徵：常數與規則門檻只用 T − {f} 決定，再算 f 的時窗
  - T 以外的檔（要預測的檔）：常數與規則門檻用整個 T 決定 → 外層評估檔的規則特徵就是同一折 R-exp 的判斷
  - 23 個原本的特徵、哪些時窗通過品質檢查：照第三輪用整個 T 的常數
OOF 校準的內層：留出檔 i，內層 T = 外層訓練檔 − {i}；i 不參與內層的規則、常數與模型訓練。

對照組 R-exp、A0、A1、A3 照第三輪的程式重算（round3_oof 的函式），逐折的 macro-F1 與混淆矩陣
必須和 reports/validation/round3_folds.jsonl 完全相同，不同就停止（REPORT 7.3）。

加速（REPORT 7.2：改寫網格搜尋要先證明和 fit_rules 逐一相同）：
  - fit_rules_fast：800 組門檻一次算出預測，混淆矩陣相同的只算一次 F1；選法（嚴格大於、網格順序）不變
  - ConstantsCache：容許值＝各檔「最大偏差」的最大值、分鐘數相加（每個檔先算好）；切換點與最小開度只看 normal 檔
  兩者與 round3_oof.fit_rules／estimate_constants 的等價由 tests/test_round4_hybrid.py 驗證。

用法（OUT_DIR 建議放在不進 Git 的 data_factory/work/m3/）：
  python -m app.modules.fault_analysis.pipeline.round4_hybrid OUT_DIR
  python -m app.modules.fault_analysis.pipeline.round4_summarize OUT_DIR
"""

from __future__ import annotations

import itertools
import json
import math
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import f1_score

from app.modules.fault_analysis import baseline
from app.modules.fault_analysis.features import FEATURE_NAMES
from app.modules.fault_analysis.pipeline import fit_baseline
from app.modules.fault_analysis.pipeline import round3_oof as r3
from app.modules.fault_analysis.pipeline import train as train_pipeline
from app.modules.fault_analysis.service import unobservable_reason

LABELS = r3.LABELS
FAULTS = r3.FAULTS
UNKNOWN = r3.UNKNOWN
RULE_FEATURES = ["rule_r1", "rule_r2", "rule_r3"] + [f"rule_label_{c}" for c in LABELS]
N_FEATURES = len(FEATURE_NAMES) + len(RULE_FEATURES)
ROUND3_FOLDS = Path(__file__).resolve().parents[1] / "reports" / "validation" / "round3_folds.jsonl"

_STUCK, _BIAS, _ECON, _NORMAL = (LABELS.index(x) for x in
                                 ("oa_damper_stuck", "supply_air_temperature_sensor_bias",
                                  "incorrect_economizer_setpoint", "normal"))


class Incomplete(Exception):
    """必要的外層或內層折無法完成（REPORT 7.5 失敗折政策）。"""


# ---------------------------------------------------------------------------
# 規則：條件與 baseline.classify 相同
# ---------------------------------------------------------------------------

def rule_flags(f: dict, rules: dict) -> tuple[bool, bool, bool]:
    damper_constant = f["damper_is_constant"] >= 1
    at_min = abs(f["damper_mean_pct"] - baseline.MIN_POSITION_PCT) < 0.5
    s_m = f["supply_minus_mixed_no_cooling_c"]
    r1 = damper_constant and not at_min
    r2 = s_m < rules["bias_low_c"] or s_m > rules["bias_high_c"]
    r3_ = (f["economizer_favorable_ratio"] >= rules["economizer_favorable_min_ratio"]
           and f["damper_at_min_position"] >= rules["economizer_min_position_ratio"])
    return bool(r1), bool(r2), bool(r3_)


def rule_feature_vector(f: dict, rules: dict) -> list[float]:
    r1, r2, r3_ = rule_flags(f, rules)
    label = baseline.classify(f, rules).label
    first = ("oa_damper_stuck" if r1 else "supply_air_temperature_sensor_bias" if r2
             else "incorrect_economizer_setpoint" if r3_ else "normal")
    assert label == first, (label, first)
    return [float(r1), float(r2), float(r3_)] + [1.0 if label == c else 0.0 for c in LABELS]


def fit_rules_fast(feats: list[dict], y: np.ndarray):
    """與 round3_oof.fit_rules 相同的結果（同網格、同迭代順序、嚴格大於），只是一次算完全部門檻。"""
    y = np.asarray(y)
    n = len(feats)
    damper_constant = np.array([f["damper_is_constant"] >= 1 for f in feats], dtype=bool)
    at_min = np.array([abs(f["damper_mean_pct"] - baseline.MIN_POSITION_PCT) < 0.5 for f in feats], dtype=bool)
    r1 = damper_constant & ~at_min
    s_m = np.array([f["supply_minus_mixed_no_cooling_c"] for f in feats], dtype=float)
    fav = np.array([f["economizer_favorable_ratio"] for f in feats], dtype=float)
    min_ratio = np.array([f["damper_at_min_position"] for f in feats], dtype=float)
    y_idx = np.array([LABELS.index(v) for v in y], dtype=np.int64)
    label_arr = np.array(LABELS, dtype=object)
    scores: dict[bytes, float] = {}
    best, best_score, tried = None, -np.inf, 0
    for values in itertools.product(*fit_baseline.GRID.values()):
        rules = dict(zip(fit_baseline.GRID, values), version=fit_baseline.VERSION)
        if rules["bias_low_c"] >= rules["bias_high_c"]:
            continue
        tried += 1
        r2 = (s_m < rules["bias_low_c"]) | (s_m > rules["bias_high_c"])
        r3_ = (fav >= rules["economizer_favorable_min_ratio"]) & (min_ratio >= rules["economizer_min_position_ratio"])
        pred = np.where(r1, _STUCK, np.where(r2, _BIAS, np.where(r3_, _ECON, _NORMAL)))
        # macro-F1 只由混淆矩陣決定：相同的混淆矩陣只呼叫一次 sklearn（同樣的輸入 → 同樣的浮點數）
        key = np.bincount(y_idx * 4 + pred, minlength=16).tobytes() if n else b""
        if key not in scores:
            scores[key] = f1_score(y, list(label_arr[pred]), labels=LABELS, average="macro", zero_division=0)
        score = scores[key]
        if score > best_score:
            best, best_score = rules, score
    return best, float(best_score), tried


# ---------------------------------------------------------------------------
# 常數：與 round3_oof.estimate_constants 相同的結果（逐檔先算好再組合）
# ---------------------------------------------------------------------------

class ConstantsCache:
    def __init__(self, files: list[dict]):
        self.files = files
        self._tol: dict[int, tuple[float | None, int]] = {}
        self._normal: dict[tuple, tuple[dict, dict]] = {}

    def _file_tolerance(self, i: int) -> tuple[float | None, int]:
        if i not in self._tol:
            parts = []
            for start, piece in r3.raw_slots(self.files[i]["frame"]):
                d = piece[(piece["fan_status"] == 1) & piece["outdoor_air_temp_c"].notna()
                          & piece["return_air_temp_c"].notna() & piece["mixed_air_temp_c"].notna()]
                parts.append(d.assign(file_idx=i))
            d = pd.concat(parts).drop_duplicates(["file_idx", "timestamp"]) if parts else pd.DataFrame()
            if len(d) == 0:
                self._tol[i] = (None, 0)
            else:
                dev = r3.mixing_deviation(d["outdoor_air_temp_c"].round(2).to_numpy(),
                                          d["return_air_temp_c"].round(2).to_numpy(),
                                          d["mixed_air_temp_c"].round(2).to_numpy())
                self._tol[i] = (float(dev.max()), int(len(d)))
        return self._tol[i]

    def _normal_part(self, normal_ids: tuple) -> tuple[dict, dict]:
        if normal_ids not in self._normal:
            minutes = r3._normal_minutes(self.files, list(normal_ids))
            mp = r3.estimate_min_position(minutes)
            min_position = mp["value"] if mp["ok"] else r3.OFFICIAL["min_position_pct"]
            co = r3.estimate_changeover(minutes, min_position)
            self._normal[normal_ids] = (mp, co)
        return self._normal[normal_ids]

    def estimate(self, file_ids) -> dict:
        file_ids = sorted(int(i) for i in file_ids)
        normal_ids = tuple(i for i in file_ids if self.files[i]["label"] == "normal")
        mp, co = self._normal_part(normal_ids)
        min_position = mp["value"] if mp["ok"] else r3.OFFICIAL["min_position_pct"]
        parts = [self._file_tolerance(i) for i in file_ids]
        minutes = sum(c for _, c in parts)
        if minutes < r3.TOL_MIN_MINUTES:
            raise r3.EstimationFailed(f"混合空氣容許值：可用分鐘只有 {minutes}（需 ≥ {r3.TOL_MIN_MINUTES}）")
        max_dev = max(m for m, c in parts if c)
        tol = {"ok": True, "value": float(math.ceil(round(max_dev / r3.TOL_STEP_C, 9)) * r3.TOL_STEP_C),
               "max_deviation": max_dev, "minutes": minutes}
        return {
            "changeover_c": co["value"] if co["ok"] else r3.OFFICIAL["changeover_c"],
            "min_position_pct": min_position,
            "tolerance_c": tol["value"],
            "sources": {"changeover_c": "estimated" if co["ok"] else "official_fallback",
                        "min_position_pct": "estimated" if mp["ok"] else "official_fallback",
                        "tolerance_c": "estimated"},
            "details": {"min_position": mp, "changeover": co, "tolerance": tol,
                        "normal_files": [self.files[i]["name"] for i in normal_ids]},
            "file_ids": file_ids,
        }


class RuleCache:
    """{訓練檔集合: 常數＋規則門檻}。同一個集合只決定一次（例如 T−{i}−{f} 與 T−{f}−{i}）。"""

    def __init__(self, files: list[dict], windows: dict, constants: ConstantsCache):
        self.files, self.windows, self.constants = files, windows, constants
        self._cache: dict[tuple, dict] = {}
        self.decisions = 0

    def decide(self, file_ids) -> dict:
        key = tuple(sorted(int(i) for i in file_ids))
        if key not in self._cache:
            consts = self.constants.estimate(key)
            ids = set(key)
            proc = r3.process([w for w in self.windows["train30"] if w.file_idx in ids], consts)
            rules, train_f1, _ = fit_rules_fast(proc["feats"], proc["y_ok"])
            self._cache[key] = {"consts": consts, "rules": rules, "train_macro_f1": train_f1,
                                "n_normal_files": sum(1 for i in key if self.files[i]["label"] == "normal")}
            self.decisions += 1
        return self._cache[key]


# ---------------------------------------------------------------------------
# 混合模型的特徵矩陣
# ---------------------------------------------------------------------------

def hybrid_train_set(train_ids, consts_t: dict, rc: RuleCache):
    """T 的訓練時窗：23 個特徵用 T 的常數；每個檔 f 的規則特徵用 T − {f} 決定的常數與規則。"""
    t_ids = set(int(i) for i in train_ids)
    tw = [w for w in rc.windows["train30"] if w.file_idx in t_ids]
    proc = r3.process(tw, consts_t)
    ok_windows = [w for w, s in zip(tw, proc["status"]) if s == "ok"]
    rule_x, no_normal = [], set()
    for w in ok_windows:
        others = t_ids - {w.file_idx}
        d = rc.decide(others)
        if d["n_normal_files"] == 0 and rc.files[w.file_idx]["label"] == "normal":
            no_normal.add(rc.files[w.file_idx]["name"])
        f = r3.window_features(w, d["consts"]["changeover_c"], d["consts"]["min_position_pct"])
        assert f is not None, "運轉資料夠不夠與常數無關，T 的常數下有特徵，換常數也一定有"
        rule_x.append(rule_feature_vector(f, d["rules"]))
    x = np.hstack([proc["x"], np.array(rule_x, dtype=np.float32).reshape(-1, len(RULE_FEATURES))])
    return x, proc["y_ok"], sorted(no_normal)


def hybrid_eval_matrix(proc: dict, rules_t: dict) -> np.ndarray:
    """T 以外的檔：proc 用 T 的常數處理；規則特徵用 T 決定的規則（外層評估檔 → 等於 R-exp 的判斷）。"""
    rule_x = [rule_feature_vector(f, rules_t) for f in proc["feats"]]
    return np.hstack([proc["x"], np.array(rule_x, dtype=np.float32).reshape(-1, len(RULE_FEATURES))])


def fit_forest_h(x: np.ndarray, y: np.ndarray) -> RandomForestClassifier:
    """超參數與凍結版（round3_oof.fit_forest）相同，只是輸入多 7 個規則特徵。"""
    assert x.shape[1] == N_FEATURES == 30, x.shape
    if set(y) != set(LABELS):
        raise Incomplete(f"模型訓練資料缺類別：{dict(Counter(y))}")
    forest = RandomForestClassifier(n_estimators=300, class_weight="balanced", random_state=r3.SEED, n_jobs=-1,
                                    **r3.RF_PARAMS)
    forest.fit(x, y)
    forest.set_params(n_jobs=1)
    return forest


# ---------------------------------------------------------------------------
# 評估：第三輪的 evaluate_arm ＋ 拒答後指標（REPORT 7.4）
# ---------------------------------------------------------------------------

def after_abstention(proc: dict, labels_ok: np.ndarray, kept_ok: np.ndarray | None) -> dict:
    """kept_ok 為 None：沒有拒答門檻（A0、H 不校準），不適用。被拒答的時窗算沒抓到。"""
    if kept_ok is None:
        return {"applicable": False}
    y = proc["y"]
    ok = proc["status"] == "ok"
    pred = np.array([UNKNOWN] * len(y), dtype=object)
    sub = np.array([UNKNOWN] * int(ok.sum()), dtype=object)
    sub[kept_ok] = labels_ok[kept_ok]
    pred[ok] = sub
    kept = pred != UNKNOWN
    return {"applicable": True, "kept": int(kept.sum()), "n_raw": int(len(y)),
            "coverage": float(kept.mean()),
            "selective_accuracy": float((pred[kept] == y[kept]).mean()) if kept.any() else None,
            "recall": {c: {"hit": int((pred[y == c] == c).sum()), "windows": int((y == c).sum())} for c in LABELS}}


def kept_by_thresholds(proba: np.ndarray, classes, thresholds: dict, feats: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    labels_ok = np.array(list(classes), dtype=object)[proba.argmax(axis=1)]
    conf_ok = ~train_pipeline.abstain_mask(proba, thresholds["confidence"], thresholds["margin"])
    unobs = np.array([unobservable_reason(f, lab) is not None for f, lab in zip(feats, labels_ok)], dtype=bool)
    return labels_ok, conf_ok & ~unobs


def kept_rule_based(rule_labels: np.ndarray, feats: list[dict]) -> np.ndarray:
    """規則版沒有機率：只套「看不出來」規則（同 6.3 正式判斷上線時的行為）。"""
    return np.array([unobservable_reason(f, lab) is None for f, lab in zip(feats, rule_labels)], dtype=bool)


# ---------------------------------------------------------------------------
# 對照組：照第三輪的程式重算（同 run_stage1 的 A0／R-exp／A1 與 run_a3_like 的 A3），另外算拒答後指標
# ---------------------------------------------------------------------------

def run_baselines(files, windows, s, k, tr, va) -> tuple[dict, dict]:
    arms, shared = {}, {}
    ev = r3.eval_set(windows, va)
    fit_idx, cal_idx, _ = r3.inner_split(files, tr, s, k)
    c_tr = r3.estimate_constants(files, tr)
    c_fit = r3.estimate_constants(files, fit_idx)

    # A0 與 R-exp（同 run_stage1）
    x, y = r3.train_set(files, windows, tr, c_tr)
    forest = r3.fit_forest(x, y)
    proc = r3.process(ev, c_tr)
    proba = forest.predict_proba(proc["x"]) if len(proc["x"]) else None
    arms["A0"] = {**r3.evaluate_arm(ev, proc, proba, forest.classes_, None), "after_abstention": {"applicable": False}}
    tw = [w for w in windows["train30"] if w.file_idx in set(int(i) for i in tr)]
    tproc = r3.process(tw, c_tr)
    rules, train_f1, _ = r3.fit_rules(tproc["feats"], tproc["y_ok"])
    pred_ok = np.array([baseline.classify(f, rules).label for f in proc["feats"]], dtype=object)
    onehot = np.array([[1.0 if p == c else 0.0 for c in LABELS] for p in pred_ok]).reshape(-1, len(LABELS))
    r = r3.evaluate_arm(ev, proc, onehot if len(pred_ok) else None, LABELS, None)
    for key in ("ece", "ece_n", "macro_pr_auc"):
        r[key] = None
    arms["R_exp"] = {"rules": {k_: v for k_, v in rules.items() if k_ != "version"}, "train_macro_f1": train_f1, **r,
                     "after_abstention": after_abstention(proc, pred_ok, kept_rule_based(pred_ok, proc["feats"]))}
    shared.update(c_tr=c_tr, rules_tr=rules, proc=proc, rule_labels=pred_ok)

    # A1（同 run_stage1：17 個檔訓練、另外 9 個檔校準）
    x, y = r3.train_set(files, windows, fit_idx, c_fit)
    m17 = r3.fit_forest(x, y)
    proc17 = r3.process(ev, c_fit)
    calp = r3.process(r3.eval_set(windows, cal_idx), c_fit)
    ch = r3.calibrate_on_holdout(m17, calp["x"], calp["y_ok"])["chosen"]
    p1 = ch["calibrator"].predict_proba(proc17["x"])
    arms["A1"] = {"method": ch["method"],
                  **r3.evaluate_arm(ev, proc17, p1, ch["calibrator"].classes_, ch["thresholds"]),
                  "after_abstention": after_abstention(proc17, *kept_by_thresholds(
                      p1, ch["calibrator"].classes_, ch["thresholds"], proc17["feats"]))}

    # A3（同 run_a3_like，逐檔留出）
    lofo = [(np.array([j for j in tr if j != i]), np.array([i])) for i in tr]
    oof = r3.oof_predictions(files, windows, tr, lofo)
    if set(oof["y"]) != set(LABELS):
        raise Incomplete(f"A3 的 OOF 預測缺類別：{dict(Counter(oof['y']))}")
    x, y = r3.train_set(files, windows, tr, c_tr)
    final = r3.fit_forest(x, y)
    sel = r3.calibrate_oof(oof["proba"], oof["y"], oof["classes"], final)
    ch = sel["chosen"]
    p3 = ch["calibrator"].predict_proba(proc["x"])
    arms["A3"] = {"method": ch["method"],
                  **r3.evaluate_arm(ev, proc, p3, ch["calibrator"].classes_, ch["thresholds"]),
                  "after_abstention": after_abstention(proc, *kept_by_thresholds(
                      p3, ch["calibrator"].classes_, ch["thresholds"], proc["feats"]))}
    return arms, shared


# ---------------------------------------------------------------------------
# 候選 H
# ---------------------------------------------------------------------------

def run_hybrid(files, windows, tr, va, rc: RuleCache, shared: dict) -> dict:
    ev = r3.eval_set(windows, va)
    tr = [int(i) for i in tr]
    probas, ys, inner, no_normal_cases = [], [], [], []
    classes = None
    for i in tr:                                            # OOF：逐檔留出
        t_i = [j for j in tr if j != i]
        d_i = rc.decide(t_i)
        x, y, nn = hybrid_train_set(t_i, d_i["consts"], rc)
        no_normal_cases += [{"held_out": files[i]["name"], "file": name} for name in nn]
        forest = fit_forest_h(x, y)
        classes = list(forest.classes_) if classes is None else classes
        assert list(forest.classes_) == classes
        proc_i = r3.process(r3.eval_set(windows, [i]), d_i["consts"])
        if len(proc_i["x"]):
            probas.append(forest.predict_proba(hybrid_eval_matrix(proc_i, d_i["rules"])))
            ys.append(proc_i["y_ok"])
        inner.append({"held_out": files[i]["name"], "changeover_c": d_i["consts"]["changeover_c"],
                      "min_position_pct": d_i["consts"]["min_position_pct"], "tolerance_c": d_i["consts"]["tolerance_c"],
                      "sources": d_i["consts"]["sources"], "oof_windows": int(len(proc_i["y_ok"]))})
    oof_proba, oof_y = np.vstack(probas), np.concatenate(ys)
    if set(oof_y) != set(LABELS):
        raise Incomplete(f"H 的 OOF 預測缺類別：{dict(Counter(oof_y))}")

    d_t = rc.decide(tr)                                     # 最終模型：T = 全部 26 個訓練檔
    # 外層的常數與規則必須和對照組（第三輪原本的程式）完全相同，評估檔的規則特徵才會等於 R-exp 的判斷
    for key in ("changeover_c", "min_position_pct", "tolerance_c", "sources"):
        assert d_t["consts"][key] == shared["c_tr"][key], key
    assert d_t["rules"] == shared["rules_tr"], (d_t["rules"], shared["rules_tr"])
    x, y, nn = hybrid_train_set(tr, d_t["consts"], rc)
    no_normal_cases += [{"held_out": None, "file": name} for name in nn]
    final = fit_forest_h(x, y)
    assert list(final.classes_) == classes
    sel = r3.calibrate_oof(oof_proba, oof_y, classes, final)
    ch = sel["chosen"]
    proc = r3.process(ev, d_t["consts"])
    x_ev = hybrid_eval_matrix(proc, d_t["rules"])
    rule_cols = x_ev[:, len(FEATURE_NAMES) + 3:]
    rule_labels = np.array(LABELS, dtype=object)[rule_cols.argmax(axis=1)] if len(x_ev) else np.array([], dtype=object)
    assert np.array_equal(rule_labels, shared["rule_labels"]), "評估檔的規則特徵必須等於同一折 R-exp 的判斷"

    p_h = ch["calibrator"].predict_proba(x_ev)
    labels_h, kept_h = kept_by_thresholds(p_h, ch["calibrator"].classes_, ch["thresholds"], proc["feats"])
    y_ok = proc["y_ok"]
    agree = labels_h == rule_labels
    changed = ~agree
    h = {"training": r3.class_counts(files, tr, y),
         "oof": {"windows": int(len(oof_y)), "by_class": dict(Counter(oof_y)), "inner": inner},
         "calibration": {"method": ch["method"], "thresholds": r3._th(ch["thresholds"]),
                         "candidates": [{"method": c["method"], **r3._th(c["thresholds"])} for c in sel["candidates"]]},
         **r3.evaluate_arm(ev, proc, p_h, ch["calibrator"].classes_, ch["thresholds"]),
         "after_abstention": after_abstention(proc, labels_h, kept_h),
         "vs_rule": {"windows": int(len(y_ok)), "same_as_rule": int(agree.sum()),
                     "changed": int(changed.sum()),
                     "changed_h_correct": int((changed & (labels_h == y_ok)).sum()),
                     "changed_rule_correct": int((changed & (rule_labels == y_ok)).sum())},
         "no_normal_rule_cases": no_normal_cases}
    p_raw = final.predict_proba(x_ev)
    h_uncal = {**r3.evaluate_arm(ev, proc, p_raw, final.classes_, None), "after_abstention": {"applicable": False}}
    return {"H": h, "H_uncal": h_uncal}


# ---------------------------------------------------------------------------
# 核對與執行
# ---------------------------------------------------------------------------

def round3_reference() -> dict:
    ref: dict = {}
    for line in ROUND3_FOLDS.open(encoding="utf-8"):
        rec = json.loads(line)
        for arm, m in rec["arms"].items():
            if isinstance(m, dict) and "confusion" in m:
                ref[(rec["split_seed"], rec["fold"], arm)] = m
    return ref


def check_against_round3(ref: dict, s: int, k: int, arms: dict) -> dict:
    out = {}
    for arm in ("R_exp", "A0", "A1", "A3"):
        r = ref[(s, k, arm)]
        same = arms[arm]["macro_f1"] == r["macro_f1"] and arms[arm]["confusion"] == r["confusion"]
        out[arm] = bool(same)
    return out


def run_fold(files, windows, ref, s, k, tr, va, cc: ConstantsCache) -> dict:
    rec = {"split_seed": s, "fold": k, "eval_files": [files[i]["name"] for i in va],
           "train_files": [files[i]["name"] for i in tr], "completed": True, "arms": {}}
    try:
        base, shared = run_baselines(files, windows, s, k, tr, va)
        rec["arms"].update(base)
        rec["matches_round3"] = check_against_round3(ref, s, k, base)
        rc = RuleCache(files, windows, cc)
        rec["arms"].update(run_hybrid(files, windows, tr, va, rc, shared))
        rec["rule_decisions"] = rc.decisions
    except (Incomplete, r3.EstimationFailed) as exc:
        rec.update(completed=False, reason=str(exc))
    return rec


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    files = r3.load_files()
    windows = r3.build_windows(files)
    ref = round3_reference()
    cc = ConstantsCache(files)          # 逐檔的容許值與 normal 檔的估計，15 折共用（純函數，結果不變）
    print(f"載入 {len(files)} 檔；訓練時窗 {len(windows['train30'])}、原始時窗 {len(windows['raw120'])}（{time.time()-t0:.0f}s）",
          flush=True)
    path = out / "round4_folds.jsonl"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for s, k, tr, va in r3.outer_folds(files):
            rec = run_fold(files, windows, ref, s, k, tr, va, cc)
            handle.write(json.dumps(rec, ensure_ascii=False, default=r3._json) + "\n")
            handle.flush()
            if rec.get("matches_round3") and not all(rec["matches_round3"].values()):
                raise SystemExit(f"seed {s} fold {k}：重算的對照組和 round3_folds.jsonl 不同 {rec['matches_round3']}，"
                                 "依 REPORT 7.3 停止，先查原因")
            brief = {a: round(v["macro_f1"], 3) for a, v in rec["arms"].items() if "macro_f1" in v}
            print(f"seed {s} fold {k}: {'完成' if rec['completed'] else '未完成：' + rec['reason']} {brief}"
                  f"（規則決定 {rec.get('rule_decisions')} 次，{time.time()-t0:.0f}s）", flush=True)
    print("完成", path)


if __name__ == "__main__":
    main()

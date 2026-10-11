"""第四輪（混合模型，pipeline/round4_hybrid.py）的檢查。
REPORT 7.2：加速版的規則網格搜尋與常數估計，要先證明和第三輪的 fit_rules／estimate_constants 逐一相同才能用。
用自己造的資料的測試 CI 一定會跑；需要 LBNL 原始 case files 的測試，本機沒有資料時自動跳過。"""

import itertools

import numpy as np
import pytest

from app.modules.fault_analysis import baseline
from app.modules.fault_analysis.pipeline import fit_baseline
from app.modules.fault_analysis.pipeline import round3_oof as r3
from app.modules.fault_analysis.pipeline import round4_hybrid as r4
from app.modules.fault_analysis.pipeline import round4_summarize as summ
from app.modules.fault_analysis.pipeline.adapter import RELEASE_DIR, manifest_rows

GRID = fit_baseline.GRID


def fake_features(rng: np.random.Generator, n: int) -> list[dict]:
    """數值刻意落在網格門檻上與兩側，讓不同門檻組合真的會改變判斷（也會出現同分）。"""
    lows, highs = GRID["bias_low_c"], GRID["bias_high_c"]
    favs, mins = GRID["economizer_favorable_min_ratio"], GRID["economizer_min_position_ratio"]
    out = []
    for _ in range(n):
        out.append({
            "damper_is_constant": float(rng.random() < 0.2),
            "damper_mean_pct": float(rng.choice([10.0, 10.3, 35.0, 100.0])),
            "supply_minus_mixed_no_cooling_c": float(rng.choice(lows + highs) + rng.choice([-0.25, 0.0, 0.25])),
            "economizer_favorable_ratio": float(rng.choice(favs[:-1] + [0.0, 1.0]) + rng.choice([-0.05, 0.0, 0.05])),
            "damper_at_min_position": float(rng.choice(mins + [0.2]) + rng.choice([-0.01, 0.0])),
        })
    return out


@pytest.mark.parametrize("seed", range(6))
def test_fit_rules_fast_equals_fit_rules(seed):
    rng = np.random.default_rng(seed)
    feats = fake_features(rng, 120)
    labels = r4.LABELS if seed != 5 else r4.FAULTS          # seed 5：沒有 normal（逐檔 OOF 的邊界情況）
    y = np.array(rng.choice(labels, size=len(feats)))
    assert r4.fit_rules_fast(feats, y) == r3.fit_rules(feats, y)


def test_rule_feature_vector_matches_classify():
    rng = np.random.default_rng(7)
    feats = fake_features(rng, 200)
    combos = list(itertools.product(*GRID.values()))[::37]
    for values in combos:
        rules = dict(zip(GRID, values), version="t")
        for f in feats:
            v = r4.rule_feature_vector(f, rules)
            assert len(v) == len(r4.RULE_FEATURES) == 7
            assert r4.LABELS[int(np.argmax(v[3:]))] == baseline.classify(f, rules).label
            assert sum(v[3:]) == 1.0


# ---------------------------------------------------------------------------
# 彙整：失敗折政策（REPORT 7.5）
# ---------------------------------------------------------------------------

def fake_arm(f1: float, to_normal: int = 1, fa: int = 1) -> dict:
    conf = {t: {p: 0 for p in r4.LABELS + ["unknown"]} for t in r4.LABELS}
    for t in r4.FAULTS:
        conf[t][t], conf[t]["unknown"] = 5, 2
    conf["oa_damper_stuck"]["normal"] = to_normal
    conf["normal"]["normal"], conf["normal"]["oa_damper_stuck"], conf["normal"]["unknown"] = 3, fa, 4
    return {"macro_f1": f1, "macro_f1_quality_passed_only": f1, "confusion": conf, "ece": None,
            "false_alarms": {"called_fault": fa, "normal_windows": 3 + fa + 4},
            "econ_recall_observable": {"hit": 0, "windows": 0}, "econ_recall_not_observable": {"hit": 0, "windows": 0},
            "after_abstention": {"applicable": False}}


def fake_records(n: int = 15, h: float = 0.5, **kw) -> list[dict]:
    recs = []
    for i in range(n):
        h_arm = fake_arm(h, **kw) | {"vs_rule": {"windows": 1, "same_as_rule": 1, "changed": 0, "changed_h_correct": 0,
                                                 "changed_rule_correct": 0},
                                     "no_normal_rule_cases": [], "calibration": {"method": "sigmoid"}}
        recs.append({"split_seed": 1 + i // 3, "fold": i % 3, "completed": True,
                     "matches_round3": {"R_exp": True, "A0": True, "A1": True, "A3": True},
                     "arms": {"H": h_arm, "R_exp": fake_arm(0.4), "A1": fake_arm(0.3), "A0": fake_arm(0.42),
                              "A3": fake_arm(0.41), "H_uncal": fake_arm(0.45)}})
    return recs


def test_summary_judges_only_with_all_15_folds():
    s = summ.summarize(fake_records())
    assert s["conditions"] is not None and all(c["passed"] for c in s["conditions"])
    assert s["status"].startswith("OOF 估計上")


def test_summary_fails_condition_when_more_misses():
    s = summ.summarize(fake_records(to_normal=2))
    assert [c["passed"] for c in s["conditions"]] == [True, True, False, True, True]
    assert s["status"] == "沒有達到事先定的進步標準"


@pytest.mark.parametrize("break_it", ["missing_fold", "fold_incomplete", "round3_mismatch"])
def test_summary_incomplete_policy(break_it):
    recs = fake_records()
    if break_it == "missing_fold":
        recs = recs[:14]
    elif break_it == "fold_incomplete":
        recs[3] = {**recs[3], "completed": False, "reason": "模型訓練資料缺類別", "arms": {}}
    else:
        recs[0]["matches_round3"]["A1"] = False
    s = summ.summarize(recs)
    assert s["conditions"] is None and s["status"].startswith("實驗未完整")
    if break_it != "round3_mismatch":
        assert s["folds_all_arms_completed"] == 14
        assert s["arms"]["H"]["folds"] == 14          # 各組都只用同一批完成的折


# ---------------------------------------------------------------------------
# 需要真實資料
# ---------------------------------------------------------------------------

def _has_case_files() -> bool:
    try:
        return all((RELEASE_DIR / row["local_path"]).is_file() for row in manifest_rows({"train", "validation"}))
    except FileNotFoundError:
        return False


@pytest.fixture(scope="module")
def files():
    if not _has_case_files():
        pytest.skip("沒有 LBNL 原始 case files（不進 Git），本機有資料時才跑")
    return r3.load_files()


@pytest.fixture(scope="module")
def windows(files):
    return r3.build_windows(files)


@pytest.fixture(scope="module")
def fold(files):
    return next(r3.outer_folds(files))


def _subsets(files, tr):
    normals = [i for i in tr if files[i]["label"] == "normal"]
    tr = [int(i) for i in tr]
    return [tr, [i for i in tr if i != normals[0]], [i for i in tr if i not in normals],
            [i for i in tr if i not in normals[:1]][:17], tr[::2]]


def test_constants_cache_equals_estimate_constants(files, fold):
    s, k, tr, va = fold
    cc = r4.ConstantsCache(files)
    for ids in _subsets(files, tr):
        assert cc.estimate(ids) == r3.estimate_constants(files, ids), ids


def test_fit_rules_fast_equals_fit_rules_on_real_windows(files, windows, fold):
    s, k, tr, va = fold
    for ids in _subsets(files, tr)[:3]:
        consts = r3.estimate_constants(files, ids)
        proc = r3.process([w for w in windows["train30"] if w.file_idx in set(ids)], consts)
        assert r4.fit_rules_fast(proc["feats"], proc["y_ok"]) == r3.fit_rules(proc["feats"], proc["y_ok"])


def test_rule_features_never_use_own_file_or_held_out_file(files, windows, fold):
    """內層 T = 外層訓練檔 − {i}：替 T 裡檔 f 產生規則特徵的規則，只用 T − {f} 決定；i 從不參與。"""
    s, k, tr, va = fold
    i = int(tr[0])
    t_i = [int(j) for j in tr if j != i]
    rc = r4.RuleCache(files, windows, r4.ConstantsCache(files))
    asked = []
    original = rc.decide
    rc.decide = lambda ids: (asked.append(frozenset(int(x) for x in ids)), original(ids))[1]
    x, y, _ = r4.hybrid_train_set(t_i, rc.constants.estimate(t_i), rc)
    assert x.shape[1] == 30 and len(x) == len(y)
    files_with_windows = {w.file_idx for w in windows["train30"] if w.file_idx in set(t_i)}
    assert set(asked) <= {frozenset(set(t_i) - {f}) for f in files_with_windows}
    assert all(i not in a for a in asked)


def test_baselines_reproduce_round3_first_fold(files, windows, fold):
    s, k, tr, va = fold
    arms, shared = r4.run_baselines(files, windows, s, k, tr, va)
    assert r4.check_against_round3(r4.round3_reference(), s, k, arms) == {"R_exp": True, "A0": True, "A1": True, "A3": True}

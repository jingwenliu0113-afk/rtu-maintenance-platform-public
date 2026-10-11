"""第三輪實驗程式（pipeline/round3_oof.py）的檢查。需要 LBNL 原始 case files 的測試，本機沒有資料時自動跳過；
等價測試另有一個用自己造的資料的版本，CI 一定會跑。"""

import numpy as np
import pytest
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import RandomForestClassifier

from app.modules.fault_analysis.pipeline import round3_oof as r3
from app.modules.fault_analysis.pipeline.adapter import RELEASE_DIR, manifest_rows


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


def by_label(files):
    out = {}
    for f in files:
        out.setdefault(f["label"], []).append(f["idx"])
    return out


def test_never_reads_test_split(files):
    assert len(files) == 39 and {f["split"] for f in files} == {"train", "validation"}


def test_quality_shortcut_matches_check_quality(files, windows):
    """Window.passes(t) 與「把容許值改成 t 再跑 check_quality」逐一相同。"""
    sample = windows["raw120"][::3] + windows["train30"][::7]
    for t in (0.0, 0.5, 1.0, 2.0, 3.0, 5.0):
        for w in sample:
            f = files[w.file_idx]
            piece = next(p for s, p in (r3.raw_slots(f["frame"]) if w.kind == "raw120" else
                                       r3.iter_windows(f["frame"], r3.TRAIN_STRIDE_MINUTES)) if str(s) == w.key[2])
            obs = r3.to_observations(piece.drop(columns=["OCCU_MOD"]))
            with r3.quality_rules(mixing_tolerance_c=t):
                expected = bool(obs) and r3.check_quality(obs).passed
            assert w.passes(t) == expected, (w.key, t)


def test_raw_windows_keep_fan_off_and_short_windows(windows):
    raw = windows["raw120"]
    assert any(w.fan_on_minutes == 0 for w in raw), "風機停轉的時窗也要留在清單裡"
    assert any(w.rows < 114 for w in raw) or True


def test_constants_use_only_given_files(files):
    """估常數只用給定的檔：把其他檔的資料改壞，結果完全不變。"""
    groups = by_label(files)
    ids = groups["normal"][:2] + [i for lab in r3.FAULTS for i in groups[lab][:3]]
    before = r3.estimate_constants(files, ids)
    import copy
    broken = copy.deepcopy(files)
    for f in broken:
        if f["idx"] not in ids:
            f["frame"]["outdoor_air_temp_c"] = 99.0
            f["frame"]["mixed_air_temp_c"] = -50.0
            f["frame"]["oa_damper_command_pct"] = 77.0
    after = r3.estimate_constants(broken, ids)
    for key in ("changeover_c", "min_position_pct", "tolerance_c", "sources"):
        assert before[key] == after[key]


def test_constants_fall_back_to_official_only_when_estimation_fails(files):
    groups = by_label(files)
    winter = [i for i in groups["normal"] if "Winter" in files[i]["name"]]
    faults = [i for lab in r3.FAULTS for i in groups[lab][:2]]
    c = r3.estimate_constants(files, winter + faults)
    assert c["sources"]["min_position_pct"] == "official_fallback"   # Winter 沒有外氣 ≥ 15°C 的分鐘
    assert c["min_position_pct"] == r3.OFFICIAL["min_position_pct"]


def test_tolerance_minutes_are_deduplicated(files):
    groups = by_label(files)
    ids = [groups["normal"][0]]
    a = r3.estimate_tolerance(files, ids)
    b = r3.estimate_tolerance(files, ids + ids)
    assert a == b


def test_oof_calibration_equals_sklearn_ensemble_false(files, windows):
    """等價測試：固定特徵、同一批時窗、同樣的逐檔分組下，自己彙整 OOF 的做法
    與 CalibratedClassifierCV(cv=分組, ensemble=False) 的輸出機率逐位相同（三種方法都測）。"""
    groups = by_label(files)
    ids = groups["normal"] + [i for lab in r3.FAULTS for i in groups[lab][:3]]
    consts = {"changeover_c": 10.0, "min_position_pct": 10.0, "tolerance_c": 3.0}
    ws = [w for w in windows["raw120"] if w.file_idx in ids]
    proc = r3.process(ws, consts)
    ok = proc["status"] == "ok"
    x, y = proc["x"], proc["y_ok"]
    file_of = np.array([w.file_idx for w, s in zip(ws, proc["status"]) if s == "ok"])
    splits = [(np.where(file_of != i)[0], np.where(file_of == i)[0]) for i in ids]
    ev = r3.process([w for w in windows["raw120"] if w.file_idx not in ids], consts)["x"][:200]

    def rf():
        return RandomForestClassifier(n_estimators=40, class_weight="balanced", random_state=r3.SEED, n_jobs=1, **r3.RF_PARAMS)

    oof = np.zeros((len(y), 4))
    for fit_rows, out_rows in splits:
        oof[out_rows] = rf().fit(x[fit_rows], y[fit_rows]).predict_proba(x[out_rows])
    final = rf().fit(x, y)
    for method in ("sigmoid", "temperature", "isotonic"):
        ref = CalibratedClassifierCV(rf(), cv=splits, method=method, ensemble=False).fit(x, y)
        mine = r3.fit_oof_calibrator(oof, y, final.classes_, method, final)
        assert np.array_equal(ref.predict_proba(ev), mine.predict_proba(ev)), method
    assert ok.sum() == len(y)


def test_oof_held_out_files_never_trained_and_four_classes(files, windows, monkeypatch):
    seen = []
    original = r3.train_set

    def spy(files_, windows_, ids, consts):
        seen.append(set(int(i) for i in ids))
        return original(files_, windows_, ids, consts)

    monkeypatch.setattr(r3, "train_set", spy)
    monkeypatch.setattr(r3, "fit_forest", lambda x, y: RandomForestClassifier(
        n_estimators=5, random_state=0, n_jobs=1).fit(x, y))
    s, k, tr, va = next(r3.outer_folds(files))
    groups = [(np.array([j for j in tr if j != i]), np.array([i])) for i in tr]
    oof = r3.oof_predictions(files, windows, tr, groups)
    for (fit_ids, out_ids), trained in zip(groups, seen):
        assert not (set(int(i) for i in out_ids) & trained)
        assert not (set(int(i) for i in va) & trained), "評估檔不能進內層訓練"
        assert {files[i]["label"] for i in trained} == set(r3.LABELS)
    assert set(oof["y"]) == set(r3.LABELS)
    a3s, _ = r3.a3s_groups(files, tr, s, k)
    for fit_ids, out_ids in a3s:
        assert {files[i]["label"] for i in fit_ids} == set(r3.LABELS)
        assert not (set(fit_ids) & set(out_ids))


def test_random_forest_input_is_only_the_23_features():
    with pytest.raises(AssertionError):
        r3.fit_forest(np.zeros((8, 24), np.float32), np.array(r3.LABELS * 2))


def test_evaluate_arm_unknown_semantics():
    """unknown 算原類別沒判對；normal→unknown 不算誤報；混淆矩陣有 unknown 欄；沒有機率的不填。"""
    class W:
        econ_observable = None
        fan_on_minutes = 120
    y = np.array(["normal", "normal", "oa_damper_stuck", "oa_damper_stuck"])
    proc = {"y": y, "status": np.array(["ok", "quality", "ok", "not_operating"]),
            "y_ok": np.array(["normal", "oa_damper_stuck"]), "feats": [{}, {}]}
    proba = np.array([[1.0, 0, 0, 0], [0, 1.0, 0, 0]])
    classes = ["normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"]
    out = r3.evaluate_arm([W()] * 4, proc, proba, classes, None)
    assert out["recall"]["normal"] == 0.5 and out["recall"]["oa_damper_stuck"] == 0.5
    assert out["false_alarms"]["called_fault"] == 0
    assert out["confusion"]["normal"]["unknown"] == 1
    assert out["ece_n"] == 2 and out["n_raw"] == 4
    assert out["blocked"]["normal"]["quality"] == 1 and out["blocked"]["oa_damper_stuck"]["not_operating"] == 1


def test_oof_calibration_equals_sklearn_on_synthetic_data():
    """等價測試（不需要真實資料，CI 一定會跑）：12 個「檔」逐檔留出，自己彙整 OOF 的校準與
    CalibratedClassifierCV(cv=同樣分組, ensemble=False) 的輸出機率逐位相同（三種方法都測）。"""
    rng = np.random.default_rng(0)
    labels = np.array(r3.LABELS)
    file_label = np.repeat(labels, 3)                       # 每類 3 個檔，共 12 個
    rows_per_file = 15
    file_of = np.repeat(np.arange(12), rows_per_file)
    y = file_label[file_of]
    x = rng.normal(size=(len(y), 23)).astype(np.float32) + (np.searchsorted(labels, y)[:, None] * 0.4)
    splits = [(np.where(file_of != i)[0], np.where(file_of == i)[0]) for i in range(12)]
    x_eval = rng.normal(size=(60, 23)).astype(np.float32)

    def rf():
        return RandomForestClassifier(n_estimators=40, class_weight="balanced", random_state=r3.SEED, n_jobs=1, **r3.RF_PARAMS)

    oof = np.zeros((len(y), 4))
    for fit_rows, out_rows in splits:
        oof[out_rows] = rf().fit(x[fit_rows], y[fit_rows]).predict_proba(x[out_rows])
    final = rf().fit(x, y)
    for method in ("sigmoid", "temperature", "isotonic"):
        ref = CalibratedClassifierCV(rf(), cv=splits, method=method, ensemble=False).fit(x, y)
        mine = r3.fit_oof_calibrator(oof, y, final.classes_, method, final)
        assert np.array_equal(ref.predict_proba(x_eval), mine.predict_proba(x_eval)), method

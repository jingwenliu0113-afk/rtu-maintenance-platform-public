"""
第三輪結果彙整與採用判斷（判斷標準照計畫 v2＋v3＋v4 補充，執行前就寫好，這裡只是機械地套用）。
用法：python -m app.modules.fault_analysis.pipeline.round3_summarize RUN_DIR   → RUN_DIR/summary.json，並印出表格
"""

import json
import sys
from pathlib import Path

import numpy as np

LABELS = ["normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"]
FAULTS = LABELS[1:]
ARMS = ["A0", "A0n", "A2", "A1", "A3", "A3s", "R_exp", "A1_fixed3", "A3_fixed3"]
N_FOLDS = 15


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open(encoding="utf-8")] if path.exists() else []


def stats(values: list[float | None]) -> dict:
    v = np.array([x for x in values if x is not None], dtype=float)
    if v.size == 0:
        return {"n": 0}
    return {"n": int(v.size), "mean": float(v.mean()), "std": float(v.std(ddof=0)),
            "std_ddof1": float(v.std(ddof=1)) if v.size > 1 else None, "min": float(v.min()), "max": float(v.max())}


def per_fold(records: list[dict]) -> dict[str, dict]:
    """{arm: {(seed, fold): metrics}}"""
    out: dict[str, dict] = {}
    for rec in records:
        for arm, m in rec.get("arms", {}).items():
            out.setdefault(arm, {})[(rec["split_seed"], rec["fold"])] = m
    return out


def metric_table(folds: dict) -> dict:
    keys = sorted(folds)
    ms = [folds[k] for k in keys if folds[k].get("completed", True)]
    get = lambda f: [f(m) for m in ms]  # noqa: E731
    by_seed: dict[int, list[float]] = {}
    for k in keys:
        if folds[k].get("completed", True):
            by_seed.setdefault(k[0], []).append(folds[k]["macro_f1"])
    econ = {tag: [sum(m[f"econ_recall_{tag}"]["hit"] for m in ms), sum(m[f"econ_recall_{tag}"]["windows"] for m in ms)]
            for tag in ("observable", "not_observable")}
    blocked = {c: {key: sum(m["blocked"][c][key] for m in ms) for key in ("raw", "quality", "not_operating", "fan_off_or_short", "blocked_with_fan_running")} for c in LABELS}
    return {
        "folds_completed": len(ms), "folds_total": len(keys),
        "incomplete_reasons": [folds[k].get("reason") for k in keys if not folds[k].get("completed", True)],
        "macro_f1": stats(get(lambda m: m["macro_f1"])),
        "macro_f1_by_seed": {s: float(np.mean(v)) for s, v in sorted(by_seed.items())},
        "macro_f1_quality_passed_only": stats(get(lambda m: m["macro_f1_quality_passed_only"])),
        "recall": {c: stats(get(lambda m, c=c: m["recall"][c])) for c in LABELS},
        "macro_pr_auc": stats(get(lambda m: m["macro_pr_auc"])),
        "ece": stats(get(lambda m: m["ece"])), "ece_n_total": int(sum(m["ece_n"] or 0 for m in ms)),
        "false_alarm_rate": stats(get(lambda m: m["false_alarm_rate"])),
        "missed_rate": stats(get(lambda m: m["missed_rate"])),
        "coverage": stats(get(lambda m: m["coverage"])),
        "selective_accuracy": stats(get(lambda m: m["selective_accuracy"])),
        "abstain_total": {r: int(sum(m["abstain"][r] for m in ms)) for r in ("quality", "not_operating", "confidence", "unobservable")},
        "n_raw_total": int(sum(m["n_raw"] for m in ms)),
        "blocked_by_class": blocked,
        "econ_recall_pooled": {t: {"hit": h, "windows": n, "recall": (h / n if n else None)} for t, (h, n) in econ.items()},
        "calibration_methods": dict(sorted({}.items())) if not ms or "calibration" not in ms[0] else
        {meth: sum(1 for m in ms if m["calibration"]["method"] == meth) for meth in ("sigmoid", "temperature", "isotonic")},
    }


def paired(a: dict, b: dict, key=lambda m: m["macro_f1"]) -> dict:
    """a − b，同一折相減（兩邊都完成的折）。"""
    common = sorted(k for k in a if k in b and a[k].get("completed", True) and b[k].get("completed", True))
    d = np.array([key(a[k]) - key(b[k]) for k in common])
    return {"n": len(common), "mean": float(d.mean()) if d.size else None, "std": float(d.std(ddof=0)) if d.size else None,
            "improved_folds": int((d > 0).sum()), "per_fold": {f"s{k[0]}f{k[1]}": round(float(x), 4) for k, x in zip(common, d)}}


def decide(pf: dict, tables: dict) -> dict:
    """A3 對 A1 的採用條件（v2 第 5 節＋組長修改；條件 6 Golden、7 重現另外做）。"""
    a3, a1 = pf.get("A3", {}), pf.get("A1", {})
    if not a3 or len(a3) < N_FOLDS:
        return {"status": "未執行"}
    incomplete = [k for k, m in a3.items() if not m.get("completed", True)]
    if incomplete:
        return {"status": "A3 無法完成，不採用", "incomplete_folds": [f"s{k[0]}f{k[1]}" for k in incomplete]}
    t3, t1 = tables["A3"], tables["A1"]
    gain = t3["macro_f1"]["mean"] - t1["macro_f1"]["mean"]
    improved = sum(1 for k in a1 if k in a3 and a3[k]["macro_f1"] > a1[k]["macro_f1"])   # 無法評估的折算沒變好
    c = {}
    c["1_macro_f1"] = {"gain": gain, "need_gain": 0.03, "half_std_A1": 0.5 * t1["macro_f1"]["std"],
                       "improved_folds": improved, "need_folds": 10,
                       "pass": gain >= 0.03 and gain > 0.5 * t1["macro_f1"]["std"] and improved >= 10}
    c["2_fault_recall"] = {f: {"A3": t3["recall"][f]["mean"], "A1": t1["recall"][f]["mean"],
                               "pass": t3["recall"][f]["mean"] >= t1["recall"][f]["mean"] - 0.05} for f in FAULTS}
    c["2_fault_recall"]["pass"] = all(v["pass"] for v in c["2_fault_recall"].values())
    c["3_ece"] = {"A3": t3["ece"]["mean"], "A1": t1["ece"]["mean"],
                  "pass": t3["ece"]["mean"] <= 0.20 and t3["ece"]["mean"] <= t1["ece"]["mean"]}
    c["4_coverage"] = {"A3": t3["coverage"]["mean"], "A1": t1["coverage"]["mean"],
                       "pass": t3["coverage"]["mean"] >= t1["coverage"]["mean"]}
    sa3, sa1 = t3["selective_accuracy"], t1["selective_accuracy"]
    c["5_false_alarm_and_selective"] = {
        "false_alarm": {"A3": t3["false_alarm_rate"]["mean"], "A1": t1["false_alarm_rate"]["mean"]},
        "selective_accuracy": {"A3": sa3.get("mean"), "A1": sa1.get("mean"), "folds_defined": [sa3["n"], sa1["n"]]},
        "pass": (t3["false_alarm_rate"]["mean"] <= t1["false_alarm_rate"]["mean"] + 0.05
                 and sa3.get("mean") is not None and sa1.get("mean") is not None
                 and sa3["mean"] >= sa1["mean"] - 0.05 and sa3["n"] == N_FOLDS),
    }
    passed = all(v["pass"] for v in c.values())
    return {"status": "條件 1–5 全部符合（還要 6 Golden、7 重現）" if passed else "不符合，不採用", "criteria": c}


def main() -> None:
    run = Path(sys.argv[1])
    records = read(run / "stage1.jsonl") + read(run / "stage2.jsonl") + read(run / "fixed3.jsonl")
    pf = per_fold(records)
    tables = {arm: metric_table(pf[arm]) for arm in ARMS if arm in pf}
    pairs = {}
    for a, b in (("A0n", "A0"), ("A2", "A0n"), ("A2", "A0"), ("A1", "A2"), ("A3", "A1"), ("A3", "A0"), ("A3", "R_exp"),
                 ("A1", "R_exp"), ("A3s", "A3")):
        if a in pf and b in pf:
            pairs[f"{a}-{b}"] = paired(pf[a], pf[b])
    unevaluable = [f"s{r['split_seed']}f{r['fold']}: {r.get('reason')}" for r in records if r.get("evaluable") is False]
    summary = {"tables": tables, "paired_macro_f1": pairs, "decision": decide(pf, tables), "unevaluable_folds": unevaluable}
    (run / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")

    def fmt(s):
        return "－" if not s or s.get("n", 0) == 0 else f"{s['mean']:.3f}±{s['std']:.3f}"
    print("arm      folds  macroF1        normal  damper  econ    bias    ECE     cover   selacc  FA      miss")
    for arm, t in tables.items():
        r = t["recall"]
        print(f"{arm:8s} {t['folds_completed']:>2}/{t['folds_total']:<2} {fmt(t['macro_f1']):14s} "
              + " ".join(f"{r[c].get('mean', float('nan')):.3f} " for c in LABELS)
              + f"{fmt(t['ece'])[:5]:7s} {t['coverage'].get('mean', float('nan')):.3f}  "
              + f"{(t['selective_accuracy'].get('mean') or float('nan')):.3f}  {t['false_alarm_rate']['mean']:.3f}  {t['missed_rate']['mean']:.3f}")
    for name, p in pairs.items():
        print(f"{name:10s} mean {p['mean']:+.3f}  improved {p['improved_folds']}/{p['n']}")
    print("unevaluable:", unevaluable)
    print("decision:", json.dumps(summary["decision"], ensure_ascii=False)[:1500])


if __name__ == "__main__":
    main()

"""
第四輪（混合模型）結果彙整與判定。判定標準是 REPORT 第 7 節的事先規則（第 3 版，執行前就推上 GitHub），
這裡只是機械地套用：
  - 任何必要的折沒完成，或重算的對照組和第三輪不同 → 「實驗未完整」，不判定 5 條，完成的折只列診斷結果
  - 完整 15 折、所有組都完成 → 判定 5 條（全部成立才算有進步）
用法：python -m app.modules.fault_analysis.pipeline.round4_summarize RUN_DIR   → RUN_DIR/round4_summary.json，並印出表格
"""

import json
import sys
from pathlib import Path

import numpy as np

LABELS = ["normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"]
FAULTS = LABELS[1:]
ARMS = ["H", "R_exp", "A1", "A0", "A3", "H_uncal"]
N_FOLDS = 15
MIN_GAIN = 0.05
MIN_FOLDS_BETTER = 10


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open(encoding="utf-8")]


def stats(values) -> dict:
    v = np.array(list(values), dtype=float)
    if v.size == 0:
        return {"n": 0}
    return {"n": int(v.size), "mean": float(v.mean()), "std": float(v.std(ddof=0)),
            "min": float(v.min()), "max": float(v.max())}


def misses(m: dict) -> dict:
    """漏報（REPORT 7.4）：故障時窗沒有被判成任何一種故障＝判 normal＋回 unknown。"""
    to_normal = sum(m["confusion"][t]["normal"] for t in FAULTS)
    to_unknown = sum(m["confusion"][t]["unknown"] for t in FAULTS)
    windows = sum(sum(m["confusion"][t].values()) for t in FAULTS)
    return {"total": to_normal + to_unknown, "to_normal": to_normal, "to_unknown": to_unknown, "fault_windows": windows}


def arm_table(ms: list[dict]) -> dict:
    miss = [misses(m) for m in ms]
    conf = {t: {p: sum(m["confusion"][t][p] for m in ms) for p in LABELS + ["unknown"]} for t in LABELS}
    out = {
        "folds": len(ms),
        "macro_f1": stats(m["macro_f1"] for m in ms),
        "macro_f1_quality_passed_only": stats(m["macro_f1_quality_passed_only"] for m in ms
                                              if m["macro_f1_quality_passed_only"] is not None),
        "missed": {k: sum(x[k] for x in miss) for k in ("total", "to_normal", "to_unknown", "fault_windows")},
        "false_alarms": {"called_fault": sum(m["false_alarms"]["called_fault"] for m in ms),
                         "normal_windows": sum(m["false_alarms"]["normal_windows"] for m in ms),
                         "normal_to_unknown": sum(m["confusion"]["normal"]["unknown"] for m in ms)},
        "recall_no_abstention": {c: {"hit": conf[c][c], "windows": sum(conf[c].values())} for c in LABELS},
        "confusion": conf,
        "ece": stats(m["ece"] for m in ms if m.get("ece") is not None),
        "econ_recall": {tag: {"hit": sum(m[f"econ_recall_{tag}"]["hit"] for m in ms),
                              "windows": sum(m[f"econ_recall_{tag}"]["windows"] for m in ms)}
                        for tag in ("observable", "not_observable")},
    }
    aa = [m["after_abstention"] for m in ms]
    if aa and all(a["applicable"] for a in aa):
        kept, n_raw = sum(a["kept"] for a in aa), sum(a["n_raw"] for a in aa)
        out["after_abstention"] = {
            "coverage": kept / n_raw, "kept": kept, "n_raw": n_raw,
            "coverage_by_fold": stats(a["coverage"] for a in aa),
            "selective_accuracy": (sum(a["selective_accuracy"] * a["kept"] for a in aa if a["kept"]) / kept) if kept else None,
            "recall": {c: {"hit": sum(a["recall"][c]["hit"] for a in aa), "windows": sum(a["recall"][c]["windows"] for a in aa)}
                       for c in LABELS}}
    else:
        out["after_abstention"] = {"applicable": False}
    return out


def paired(fa: dict, fb: dict, keys: list) -> dict:
    d = np.array([fa[k]["macro_f1"] - fb[k]["macro_f1"] for k in keys], dtype=float)
    return {"folds": len(keys), "mean_diff": float(d.mean()), "std": float(d.std(ddof=0)),
            "better": int((d > 0).sum()), "worse": int((d < 0).sum()), "equal": int((d == 0).sum()),
            "missed_diff": misses_sum(fa, keys) - misses_sum(fb, keys),
            "false_alarm_diff": fa_sum(fa, keys) - fa_sum(fb, keys)}


def misses_sum(f: dict, keys) -> int:
    return sum(misses(f[k])["total"] for k in keys)


def fa_sum(f: dict, keys) -> int:
    return sum(f[k]["false_alarms"]["called_fault"] for k in keys)


def summarize(records: list[dict]) -> dict:
    folds = {(r["split_seed"], r["fold"]): r for r in records}
    by_arm = {a: {k: r["arms"][a] for k, r in folds.items() if r.get("completed") and a in r["arms"]} for a in ARMS}
    common = sorted(set.intersection(*(set(v) for v in by_arm.values()))) if by_arm else []
    mismatches = [{"fold": list(k), "matches_round3": r.get("matches_round3")} for k, r in folds.items()
                  if r.get("matches_round3") and not all(r["matches_round3"].values())]
    incomplete = [{"fold": list(k), "reason": r.get("reason")} for k, r in folds.items() if not r.get("completed")]
    complete = len(folds) == N_FOLDS and len(common) == N_FOLDS and not incomplete and not mismatches

    out = {"status": None, "folds_in_file": len(folds), "folds_all_arms_completed": len(common),
           "incomplete": incomplete, "round3_mismatches": mismatches,
           "note": "分數都是 39 個檔分組交叉驗證（OOF）的估計值，不是鎖定測試分數",
           "arms": {a: arm_table([by_arm[a][k] for k in common]) for a in ARMS},
           "paired": {"H_minus_R_exp": paired(by_arm["H"], by_arm["R_exp"], common),
                      "H_minus_A1": paired(by_arm["H"], by_arm["A1"], common),
                      "H_minus_A3（加規則特徵的效果）": paired(by_arm["H"], by_arm["A3"], common),
                      "H_uncal_minus_A0（不校準時加規則特徵的效果）": paired(by_arm["H_uncal"], by_arm["A0"], common),
                      "H_minus_H_uncal（校準的影響）": paired(by_arm["H"], by_arm["H_uncal"], common)} if common else {},
           "vs_rule": {k: sum(by_arm["H"][f]["vs_rule"][k] for f in common)
                       for k in ("windows", "same_as_rule", "changed", "changed_h_correct", "changed_rule_correct")}
           if common else {},
           "no_normal_rule_cases": sum(len(by_arm["H"][f]["no_normal_rule_cases"]) for f in common),
           "calibration_methods": dict(sorted({m: sum(1 for f in common if by_arm["H"][f]["calibration"]["method"] == m)
                                               for m in ("sigmoid", "temperature", "isotonic")}.items()))
           if common else {}}
    if not complete:
        out["status"] = "實驗未完整，無法判定（只列完成折的診斷結果）"
        out["conditions"] = None
        return out

    h, r, a1 = (by_arm[a] for a in ("H", "R_exp", "A1"))
    mean = lambda f: float(np.mean([f[k]["macro_f1"] for k in common]))  # noqa: E731
    gain = mean(h) - mean(r)
    better = sum(1 for k in common if h[k]["macro_f1"] > r[k]["macro_f1"])
    cond = [
        {"no": 1, "rule": f"H 的 macro-F1 平均比 R-exp 高至少 {MIN_GAIN}", "value": gain, "passed": bool(gain >= MIN_GAIN)},
        {"no": 2, "rule": f"15 折中至少 {MIN_FOLDS_BETTER} 折 H 比 R-exp 高", "value": better,
         "passed": bool(better >= MIN_FOLDS_BETTER)},
        {"no": 3, "rule": "15 折合計漏報 H ≤ R-exp（判 normal＋回 unknown）",
         "value": [misses_sum(h, common), misses_sum(r, common)], "passed": bool(misses_sum(h, common) <= misses_sum(r, common))},
        {"no": 4, "rule": "H 的 macro-F1 平均不低於 AI v1（A1）", "value": [mean(h), mean(a1)], "passed": bool(mean(h) >= mean(a1))},
        {"no": 5, "rule": "15 折合計誤報 H ≤ R-exp", "value": [fa_sum(h, common), fa_sum(r, common)],
         "passed": bool(fa_sum(h, common) <= fa_sum(r, common))},
    ]
    out["conditions"] = cond
    out["status"] = ("OOF 估計上，混合模型達到事先定的進步標準" if all(c["passed"] for c in cond)
                     else "沒有達到事先定的進步標準")
    return out


def main() -> None:
    run = Path(sys.argv[1])
    summary = summarize(read(run / "round4_folds.jsonl"))
    (run / "round4_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8", newline="\n")
    print(summary["status"], f"（完成 {summary['folds_all_arms_completed']}／{N_FOLDS} 折）")
    for c in summary.get("conditions") or []:
        print(f"  {c['no']}. {'過' if c['passed'] else '不過'}  {c['rule']}：{c['value']}")
    print(f"{'':8}{'macro-F1':>10}{'漏報':>8}{'判normal':>10}{'誤報':>8}{'拒答後coverage':>16}")
    for a, t in summary["arms"].items():
        if not t["folds"]:
            continue
        cov = t["after_abstention"].get("coverage")
        print(f"{a:8}{t['macro_f1']['mean']:>10.4f}{t['missed']['total']:>8}{t['missed']['to_normal']:>10}"
              f"{t['false_alarms']['called_fault']:>8}{'' if cov is None else f'{cov:.4f}':>16}")
    for name, p in summary["paired"].items():
        print(f"{name}: 平均差 {p['mean_diff']:+.4f}，{p['better']} 折變好／{p['worse']} 折變差；"
              f"漏報差 {p['missed_diff']:+d}、誤報差 {p['false_alarm_diff']:+d}")


if __name__ == "__main__":
    main()

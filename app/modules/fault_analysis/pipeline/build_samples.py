"""
產生展示頁用的範例時窗 samples/demo_windows.json（只用 validation，不用 test）。

- Golden Case：validation 中模型有把握判為 oa_damper_stuck 的時窗（docs/06 第 9 節步驟 4）
- validation 範例：四類各一個，模型判對判錯都照實呈現
- 失敗示範：低信心、風機未運轉、缺欄、華氏單位、時間倒序、時窗過短（由 validation 時窗複本加工）

執行：python -m app.modules.fault_analysis.pipeline.build_samples
"""

import copy
import json
from pathlib import Path

import numpy as np

from app.modules.fault_analysis.domain import KNOWN_LABELS, LABEL_NAMES_ZH, TEMPERATURE_FIELDS
from app.modules.fault_analysis.features import FEATURE_NAMES
from app.modules.fault_analysis.model import MODEL_PATH, load_model
from app.modules.fault_analysis.pipeline.adapter import (
    DATASET_ID,
    EVAL_STRIDE_MINUTES,
    RELEASE_DIR,
    iter_windows,
    load_case_file,
    manifest_rows,
    to_observations,
    window_id,
)
from app.modules.fault_analysis.pipeline.dataset import build_feature_table, load_window
from app.modules.fault_analysis.pipeline.train import abstain_mask

SAMPLES_PATH = Path(__file__).resolve().parents[1] / "samples" / "demo_windows.json"


def sample(group: str, title: str, window: str, observations: list[dict], note: str = "", label: str | None = None) -> dict:
    return {
        "group": group,
        "sample_id": window,
        "title": title,
        "note": note,
        "source_label": label,
        "telemetry_dataset_id": DATASET_ID,
        "telemetry_window_id": window,
        "observations": observations,
    }


def main() -> None:
    table = build_feature_table("validation").sort_values("window_id").reset_index(drop=True)
    bundle = load_model(MODEL_PATH)
    proba = bundle.calibrator.predict_proba(table[FEATURE_NAMES].to_numpy(np.float32))
    pred = np.array(bundle.classes)[proba.argmax(axis=1)]
    kept = ~abstain_mask(proba, bundle.confidence_threshold, bundle.margin_threshold)
    table["pred"], table["kept"], table["confidence"] = pred, kept, proba.max(axis=1)

    samples = []
    golden = table[(table.label == "oa_damper_stuck") & (table.pred == "oa_damper_stuck") & table.kept]
    golden = golden.sort_values(["confidence", "window_id"], ascending=[False, True]).iloc[0]
    samples.append(sample("golden", f"Golden Case：外氣風門卡住（{golden.window_id}）", golden.window_id,
                          load_window(golden.archive_member, golden.window_id),
                          "validation 時窗；來源標籤：外氣風門卡住", "oa_damper_stuck"))

    for label in KNOWN_LABELS:
        row = table[table.label == label].iloc[len(table[table.label == label]) // 2]
        samples.append(sample("validation", f"{LABEL_NAMES_ZH[label]}（{row.window_id}）", row.window_id,
                              load_window(row.archive_member, row.window_id),
                              f"validation 時窗；來源標籤：{LABEL_NAMES_ZH[label]}", label))

    low = table[~table.kept].iloc[0]
    samples.append(sample("quality", f"低信心／類別接近（{low.window_id}）", low.window_id,
                          load_window(low.archive_member, low.window_id),
                          "模型信心未達門檻，應回 unknown 並要求人工複核", low.label))

    member = golden.archive_member
    row = next(r for r in manifest_rows({"validation"}) if r["archive_member"] == member)
    frame = load_case_file(RELEASE_DIR / row["local_path"])
    for start, piece in iter_windows(frame, EVAL_STRIDE_MINUTES, operating_only=False):
        if (piece["fan_status"] == 0).all():
            night_id = window_id(member, start)
            samples.append(sample("quality", f"風機未運轉（{night_id}）", night_id, to_observations(piece),
                                  "夜間關機，沒有回風／送風溫度，應回 unknown"))
            break

    base = load_window(golden.archive_member, golden.window_id)
    variants = [
        ("缺欄：沒有混合空氣溫度", [{k: v for k, v in r.items() if k != "mixed_air_temp_c"} for r in copy.deepcopy(base)]),
        ("單位錯誤：溫度用華氏", [r | {f: round(r[f] * 9 / 5 + 32, 2) for f in TEMPERATURE_FIELDS} for r in copy.deepcopy(base)]),
        ("時間戳倒序", [r | {"timestamp": t} for r, t in zip(copy.deepcopy(base), [x["timestamp"] for x in base][::-1])]),
        ("時窗過短：只有 10 筆", copy.deepcopy(base)[:10]),
    ]
    for index, (title, observations) in enumerate(variants, start=1):
        samples.append(sample("quality", title, f"demo-quality-{index:02d}", observations,
                              "由 Golden Case 複本加工的資料品質反例，應回 unknown"))

    SAMPLES_PATH.parent.mkdir(parents=True, exist_ok=True)
    SAMPLES_PATH.write_text(json.dumps(samples, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"已寫入 {len(samples)} 個範例：{SAMPLES_PATH}")


if __name__ == "__main__":
    main()

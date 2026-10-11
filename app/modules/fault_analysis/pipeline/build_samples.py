"""
產生展示頁用的範例時窗 samples/demo_windows.json（只用 validation，不用 test）。

- Golden Case：validation 中模型有把握判為 oa_damper_stuck 的時窗（docs/06 第 9 節步驟 4），
  另選一個低信心時窗當反例；兩段都寫進 fixtures/golden_case_001/inputs/，並更新 golden_case.json
- validation 範例：四類各一個，模型判對判錯都照實呈現
- 失敗示範：低信心、風機未運轉、缺欄、華氏單位、時間倒序、時窗過短（由 validation 時窗複本加工）

執行：python -m app.modules.fault_analysis.pipeline.build_samples
（golden_case.json 定稿後不可再重跑改寫它；要換片段須另開 golden_case_002，docs/06 第 9 節）
"""

import copy
import hashlib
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
# docs/06 第 9 節的全組 Golden Case：M3 負責人把感測片段放進 inputs/，並在 golden_case.json 填上來源與雜湊
FIXTURE_DIR = Path(__file__).resolve().parents[4] / "fixtures" / "golden_case_001"
STUCK_INPUT = "inputs/m3_sensor_fragment_oa_damper_stuck.json"
UNKNOWN_INPUT = "inputs/m3_sensor_fragment_unknown.json"
LBNL_SOURCE = "LBNL FDD Data Sets: Roof Top Unit（https://faultdetection.lbl.gov/dataset/rtu/，DOI 10.25984/1881324）"


def write_fixture_input(relative: str, window: str, observations: list[dict]) -> str:
    """寫一份可以直接送給 POST /api/v1/cases/{case_id}/fault-analyses 的請求，回傳檔案的 SHA-256。"""
    request = {"telemetry_dataset_id": DATASET_ID, "telemetry_window_id": window,
               "observations": observations, "source_evidence_ids": []}
    path = FIXTURE_DIR / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_golden_case_not_final(path: Path | None = None) -> None:
    """golden_case.json 已定稿（status=final）就擋下來，什麼檔都不寫（組長 10/7）。"""
    path = path or FIXTURE_DIR / "golden_case.json"
    status = json.loads(path.read_text(encoding="utf-8")).get("status")
    if status == "final":
        raise SystemExit(f"{path} 已定稿（status=final），不能再重新產生 M3 的片段；"
                         "要換片段請另開 golden_case_002 並記在決策紀錄（docs/06 第 9 節）。沒有寫入任何檔案。")


def update_golden_case(fragments: list[dict]) -> None:
    """把 M3 的素材填進 golden_case.json（其他模組的內容原樣保留；整份是否定稿由組長決定）。"""
    path = FIXTURE_DIR / "golden_case.json"
    case = json.loads(path.read_text(encoding="utf-8"))
    others = [asset for asset in case["assets"] if not asset["asset_id"].startswith("m3_")]
    m3_assets = [{
        "asset_id": item["asset_id"],
        "status": "ready",
        "path": item["path"],
        "source": f"{LBNL_SOURCE} {item['row']['archive_member']} 的時窗 {item['window']}"
                  f"（M3 validation，不是鎖定測試）；{item['description']}",
        "source_version": f"archive sha256 {item['row']['source_archive_sha256']}；"
                          f"case file sha256 {item['row']['sha256']}",
        "owner": "M3",
        "sha256": item["sha256"],
    } for item in fragments]
    position = next((i for i, asset in enumerate(case["assets"]) if asset["asset_id"].startswith("m3_")), len(others))
    case["assets"] = others[:position] + m3_assets + others[position:]
    for step in case["steps"]:
        if step["module"] == "M3":
            step["input"]["sensor_fragment"] = STUCK_INPUT
    for example in case["counterexamples"]:
        if example["kind"] == "unknown_or_low_confidence":
            example["input"]["sensor_fragment"] = UNKNOWN_INPUT
    path.write_text(json.dumps(case, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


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
    ensure_golden_case_not_final()            # 先檢查，定稿就不寫任何檔案（範例檔也不寫）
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
                          "AI 信心未達門檻或類別接近：正式判斷用規則版（這段規則版判送風溫度感測器偏移），因為 AI 沒把握標成低信心、需人工確認（10/7 切換後不會回 unknown）", low.label))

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

    validation_rows = {r["archive_member"]: r for r in manifest_rows({"validation"})}
    low_observations = load_window(low.archive_member, low.window_id)
    update_golden_case([
        {"asset_id": "m3_sensor_fragment", "path": STUCK_INPUT, "window": golden.window_id,
         "row": validation_rows[golden.archive_member],
         "description": "主案例：外氣風門卡在 100%，模型判為 oa_damper_stuck",
         "sha256": write_fixture_input(STUCK_INPUT, golden.window_id, samples[0]["observations"])},
        {"asset_id": "m3_sensor_fragment_unknown", "path": UNKNOWN_INPUT, "window": low.window_id,
         "row": validation_rows[low.archive_member],
         "description": "反例：AI 信心未達門檻；正式判斷用規則版（判送風溫度感測器偏移），應標低信心並需人工確認（10/7 切換後不會回 unknown）",
         "sha256": write_fixture_input(UNKNOWN_INPUT, low.window_id, low_observations)},
    ])

    SAMPLES_PATH.parent.mkdir(parents=True, exist_ok=True)
    SAMPLES_PATH.write_text(json.dumps(samples, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"已寫入 {len(samples)} 個範例：{SAMPLES_PATH}")


if __name__ == "__main__":
    main()

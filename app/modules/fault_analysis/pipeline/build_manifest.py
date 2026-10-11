"""
產生 data_manifest.csv 與 column_mapping.yaml（docs/03 第 5 節）。

切分直接沿用 data_factory 產生的 data_manifest.jsonl（以完整 case file 為單位），這裡不重新切。
只讀檔名與 hash，不讀任何 case file 內容。

執行：python -m app.modules.fault_analysis.pipeline.build_manifest
"""

import csv
import re
from datetime import date
from pathlib import Path

from app.modules.fault_analysis.pipeline.adapter import (
    COLUMN_MAPPING,
    DATASET_ID,
    RELEASE_DIR,
    load_manifest,
)

ARCHIVE_PATH = RELEASE_DIR.parents[2] / "work" / "m3" / "LBNL_FDD_Data_Sets_RTU.zip"
SOURCE_PAGE = "https://faultdetection.lbl.gov/dataset/rtu/"
CITATION = ("Granderson, J., Lin, G., Chen, Y., Casillas, A., Im, P., Jung, S., Benne, K., Ling, J., Gorthala, R., "
            "Wen, J., et al. (2022). LBNL Fault Detection and Diagnostics Datasets [Data set]. "
            "DOE Open Energy Data Initiative (OEDI); Lawrence Berkeley National Laboratory. "
            "https://doi.org/10.25984/1881324 — subset: ORNL_RTU")
# 2026-09-28 查詢：LBNL 資料頁與 DataCite（DOI 10.25984/1881324）都沒有列出授權條款，
# 不可自行假設授權。owner 已去信向 LBNL 官方確認，回覆前先照實寫「未標示」＋DOI 引用
# （組長 2026-09-30 回覆第 13 點；owner 詢問進度見 README）。
LICENSE_NOTE = "未標示（引用 DOI 10.25984/1881324，見 citation 欄）"

_PATTERN = re.compile(
    r"^(?P<prefix>ERTU|OA_damper_stuck_(?P<stuck>\d+)|Inc_Eco_SP_(?P<eco>-?\d+)|SA_temp_bias_(?P<bias>-?\d+))"
    r"_(?P<season>Fall|Spring|Summer|Winter)_(?P<year>\d{4})$"
)


def describe(stem: str) -> dict[str, str]:
    match = _PATTERN.match(stem)
    if not match:
        raise ValueError(f"無法解析檔名：{stem}")
    if match["stuck"]:
        original, intensity = "OA_damper_stuck", f"damper stuck at {int(match['stuck'])}%"
    elif match["eco"]:
        # LBNL 說明文件 Table E2／E3：強度單位是 °C（不是 °F）。資料顯示 Economizer 檔名的正負號與設定值實際改變的方向相反
        # （Inc_Eco_SP_-4 風門開到約 14°C、Inc_Eco_SP_4 在 6°C 以上不開），文字照實註明。
        original, intensity = "Inc_Eco_SP", f"economizer setpoint offset {match['eco']} degC (LBNL file name; data show the actual setpoint moved the opposite way)"
    elif match["bias"]:
        original, intensity = "SA_temp_bias", f"supply air temperature sensor bias {match['bias']} degC"
    else:
        original, intensity = "ERTU", "none (unfaulted baseline)"
    return {
        "original_label": original,
        "fault_intensity": intensity,
        "operating_condition": f"{match['season']} {match['year']}",
    }


def download_date() -> str:
    if ARCHIVE_PATH.exists():
        return date.fromtimestamp(ARCHIVE_PATH.stat().st_mtime).isoformat()
    return ""


def write_data_manifest(path: Path = RELEASE_DIR / "data_manifest.csv") -> None:
    rows = load_manifest()
    downloaded = download_date()
    fields = ["run_id", "archive_member", "local_path", "sha256", "source_archive_sha256", "download_date",
              "original_label", "label", "fault_intensity", "operating_condition", "group_id", "split",
              "dataset_id", "source_page", "license", "citation"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in sorted(rows, key=lambda r: r["archive_member"]):
            stem = Path(row["archive_member"]).stem
            writer.writerow({
                "run_id": stem,
                "archive_member": row["archive_member"],
                "local_path": row["local_path"],
                "sha256": row["sha256"],
                "source_archive_sha256": row["source_archive_sha256"],
                "download_date": downloaded,
                **describe(stem),
                "label": row["label"],
                "group_id": row["group_id"],
                "split": row["split"],
                "dataset_id": DATASET_ID,
                "source_page": SOURCE_PAGE,
                "license": LICENSE_NOTE,
                "citation": CITATION,
            })


def _yaml_value(value: object) -> str:
    if value is None:
        return "null"
    text = str(value).replace('"', '\\"')
    return f'"{text}"'


def write_column_mapping(path: Path = RELEASE_DIR / "column_mapping.yaml") -> None:
    lines = [
        "# LBNL 原始欄位 → M3 canonical 欄位（由 app/modules/fault_analysis/pipeline/build_manifest.py 產生，請勿手改）",
        f"dataset_id: {_yaml_value(DATASET_ID)}",
        "columns:",
    ]
    for item in COLUMN_MAPPING:
        lines.append(f"  - canonical: {_yaml_value(item['canonical'])}")
        for key in ("source", "unit", "transform", "missing", "note"):
            if key in item:
                lines.append(f"    {key}: {_yaml_value(item[key])}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main() -> None:
    write_data_manifest()
    write_column_mapping()
    print(f"已寫入 {RELEASE_DIR / 'data_manifest.csv'}")
    print(f"已寫入 {RELEASE_DIR / 'column_mapping.yaml'}")


if __name__ == "__main__":
    main()

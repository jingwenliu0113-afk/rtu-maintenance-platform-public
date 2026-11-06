"""
模擬 BMS（組長 M3 計畫第 4 項）：把一段展示資料當成現場 BMS 傳來的資料，送進感測資料匯入接口。

    python -m app.modules.fault_analysis.simulate_bms --list
    python -m app.modules.fault_analysis.simulate_bms --base-url http://127.0.0.1:8000 \\
        --site TY-PLANT-01 --asset RTU-01 --incident 2026-09-21T14:00:00+08:00

- 這是展示資料，不是這台設備的真實量測：內容是 LBNL 公開實驗資料的片段，只有時間整段平移到事發前。
  結果不能當準確度，也不放進訓練或評估。所以 is_demo 固定是 true，沒有選項可以關掉。
- 不補任何欄位（docs/03 第 4.2 節）：LBNL 沒有的訊號（economizer_enabled）留空。
- 只走 HTTP 接口，跟真的匯入一樣要主管登入、一樣過格式檢查；不直接寫資料庫，也不做真的 BMS 協定。
- 只提供 golden、validation 組：quality 組是刻意改壞或用來展示邊界情況的反例，不是這裡要送的資料。
"""

import argparse
import csv
import io
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from app.modules.fault_analysis.telemetry import ALL_COLUMNS

SAMPLES_PATH = Path(__file__).resolve().parent / "samples" / "demo_windows.json"
SENDABLE_GROUPS = ("golden", "validation")
SIMULATED_SUFFIX = "+simulated-bms"   # 看得出時間被平移過，不是原始資料
IMPORT_URL = "/api/v1/telemetry-readings/import"
LOGIN_URL = "/api/v1/demo/session"
SUPERVISOR_ACCOUNT = "supervisor_a"


class SimulationError(Exception):
    """送不出去或接口拒收；訊息是給人看的。"""


def load_samples(path: Path = SAMPLES_PATH) -> list[dict[str, Any]]:
    """可以送的片段；第一筆是 Golden Case，就是預設值。"""
    samples = json.loads(path.read_text(encoding="utf-8"))
    return sorted((s for s in samples if s["group"] in SENDABLE_GROUPS), key=lambda s: SENDABLE_GROUPS.index(s["group"]))


def find_sample(samples: list[dict[str, Any]], sample_id: str | None) -> dict[str, Any]:
    if sample_id is None:
        return samples[0]
    for sample in samples:
        if sample["sample_id"] == sample_id:
            return sample
    raise SimulationError(f"找不到片段 {sample_id}，用 --list 看可以送哪些")


def dataset_id(sample: dict[str, Any]) -> str:
    return sample["telemetry_dataset_id"] + SIMULATED_SUFFIX


def build_csv(sample: dict[str, Any], incident: datetime) -> bytes:
    """把片段的時間整段平移成最後一筆在事發前一分鐘，每筆間隔和數值都不變；片段沒有的欄位留空。"""
    if incident.utcoffset() is None:
        raise SimulationError("事發時間要帶時區")
    stamps = [datetime.fromisoformat(row["timestamp"]) for row in sample["observations"]]
    shift = incident - timedelta(minutes=1) - max(stamps)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=ALL_COLUMNS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row, stamp in zip(sample["observations"], stamps):
        writer.writerow({**row, "timestamp": (stamp + shift).astimezone(incident.tzinfo).isoformat()})
    return buffer.getvalue().encode("utf-8")


def login(client: Any, account_id: str = SUPERVISOR_ACCOUNT) -> None:
    response = client.post(LOGIN_URL, json={"account_id": account_id})
    if response.status_code != 200:
        raise SimulationError(f"登入失敗（{response.status_code}）：{response.text}")


def send(client: Any, content: bytes, *, site_code: str, asset_id: str, telemetry_dataset_id: str) -> dict[str, Any]:
    """送進匯入接口，回傳回應的 data。is_demo 固定 true，刻意不開參數。"""
    response = client.post(
        IMPORT_URL, files={"file": ("simulated-bms.csv", content, "text/csv")},
        data={"site_code": site_code, "asset_id": asset_id, "telemetry_dataset_id": telemetry_dataset_id, "is_demo": "true"},
        headers={"Idempotency-Key": str(uuid4())})
    if response.status_code != 201:
        raise SimulationError(f"匯入失敗（{response.status_code}）：{response.text}")
    return response.json()["data"]


def run(client: Any, args: argparse.Namespace) -> dict[str, Any]:
    """登入、組資料、送出，印出這次匯入了幾筆。"""
    sample = find_sample(load_samples(), args.sample)
    login(client)
    result = send(client, build_csv(sample, args.incident), site_code=args.site, asset_id=args.asset,
                  telemetry_dataset_id=dataset_id(sample))
    print(f"片段：{sample['sample_id']}（展示資料）")
    print(f"row_count={result['row_count']} inserted_rows={result['inserted_rows']} "
          f"duplicate_rows={result['duplicate_rows']}")
    return result


def _incident(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        raise argparse.ArgumentTypeError("事發時間要帶時區，例如 2026-09-21T14:00:00+08:00")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="模擬 BMS：把展示資料送進感測資料匯入接口（一律標示為展示資料）")
    parser.add_argument("--list", action="store_true", help="列出可以送的片段")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--sample", help="片段的 sample_id；沒填就用 Golden Case")
    parser.add_argument("--site", help="設備所在地點，例如 TY-PLANT-01")
    parser.add_argument("--asset", help="設備編號，例如 RTU-01")
    parser.add_argument("--incident", type=_incident, help="事發時間（要帶時區）；最後一筆資料會在事發前一分鐘")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list:
        for sample in load_samples():
            print(f"{sample['sample_id']}\t{sample['group']}\t{sample['title']}")
        return 0
    if not (args.site and args.asset and args.incident):
        parser.error("要指定 --site、--asset、--incident")
    try:
        with httpx.Client(base_url=args.base_url, timeout=30) as client:
            run(client, args)
    except (SimulationError, httpx.HTTPError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

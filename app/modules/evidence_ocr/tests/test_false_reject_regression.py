"""
誤擋回歸測試（組長 10/13：正常手機照片被誤判要重拍或無關）：用真的 Tesseract 跑改良版。

照片只用 development：
    - data_factory/regression/m2_false_reject/：10/13 針對性補拍 11 張（正常 8 張：輕微晃動、背景雜亂、偏暗；
      看不清楚的負例 3 張）。只當修程式的依據，不是正式考題，不加進正式資料集的 labels.jsonl。
    - 正式資料集的 development 手機照 15 張、負例 15 張：修完不能變差。
validation、holdout 一律不讀。

要求：
    1. 正常照片要判成可讀（readable）。
    2. 看不清楚的照片仍要求重拍（不是 readable）。
    3. 有輸出的警報碼、讀值都要對（沒把握就不輸出，不能讀錯）；development 已知的讀錯不能變多。

    pytest app/modules/evidence_ocr/tests/test_false_reject_regression.py -q
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from app.modules.evidence_ocr import improved
from app.modules.evidence_ocr.image_files import decode_image

ROOT = Path(__file__).resolve().parents[4]
REGRESSION = ROOT / "data_factory" / "regression" / "m2_false_reject"
DATASET = ROOT / "data_factory" / "releases" / "draft-v001" / "m2"

# development 修改前就有的讀錯（REPORT 已列），只要求不變多
KNOWN_DEVELOPMENT_ERRORS = {("M2-PHONE-006", "OAD"), ("M2-PHONE-013", "RAT")}


def _regression_rows() -> list[dict]:
    return [json.loads(line) for line in (REGRESSION / "labels.jsonl").read_text(encoding="utf-8").splitlines()]


def _development_rows() -> list[dict]:
    rows = []
    for line in (DATASET / "labels.jsonl").read_text(encoding="utf-8").splitlines():
        if '"split": "development"' not in line:       # 先用文字挑切分，不解析其他切分（跟評估程式同一個做法）
            continue
        row = json.loads(line)
        if row["kind"] in ("phone_recapture", "negative"):
            truth = row["ground_truth"]
            rows.append({"image_id": row["image_id"], "file": DATASET / row["file_path"],
                         "quality_status": row["quality_status"], "alarm_code": truth.get("alarm_code"),
                         "readings": truth.get("readings")})
    return rows


REGRESSION_ROWS = [{**row, "file": REGRESSION / row["file_path"]} for row in _regression_rows()]
DEVELOPMENT_ROWS = _development_rows()


@pytest.fixture(scope="module")
def results():
    if not shutil.which("tesseract"):
        message = "找不到 Tesseract：照 README 安裝 5.x 引擎，加入 PATH，並重新開啟終端機。"
        if os.environ.get("REQUIRE_TESSERACT") == "1":
            pytest.fail(message)
        pytest.skip(message)
    cache = {}
    for row in REGRESSION_ROWS + DEVELOPMENT_ROWS:
        pixels = decode_image(row["file"].read_bytes())
        cache[row["image_id"]] = improved.run_improved(pixels, evidence_id=row["image_id"], sha256="(test)").data
    return cache


def wrong_fields(row: dict, data: dict) -> list[str]:
    """有輸出、但跟答案不一樣的欄位（沒輸出不算錯）。"""
    wrong = []
    if data.get("alarm_code") is not None and data["alarm_code"] != row["alarm_code"]:
        wrong.append("alarm_code")
    truth = {reading["name"]: (reading["value"], reading["unit"]) for reading in row["readings"] or []}
    for reading in data.get("readings") or []:
        if truth.get(reading["name"]) != (reading["value"], reading["unit"]):
            wrong.append(reading["name"])
    return wrong


def _ids(rows):
    return [f"{row['image_id']}-{row.get('condition', row['quality_status'])}" for row in rows]


NORMAL = [row for row in REGRESSION_ROWS if row["quality_status"] == "readable"]
UNREADABLE = [row for row in REGRESSION_ROWS if row["quality_status"] != "readable"]


@pytest.mark.parametrize("row", NORMAL, ids=_ids(NORMAL))
def test_normal_phone_photo_is_not_rejected(results, row):
    data = results[row["image_id"]]
    assert data["quality_status"] == "readable", (data["quality_status"], data["quality_issues"])


@pytest.mark.parametrize("row", UNREADABLE, ids=_ids(UNREADABLE))
def test_unreadable_photo_still_needs_recapture(results, row):
    assert results[row["image_id"]]["quality_status"] != "readable"


@pytest.mark.parametrize("row", NORMAL, ids=_ids(NORMAL))
def test_normal_phone_photo_has_no_wrong_values(results, row):
    assert wrong_fields(row, results[row["image_id"]]) == []


@pytest.mark.parametrize("row", DEVELOPMENT_ROWS, ids=_ids(DEVELOPMENT_ROWS))
def test_development_photo_keeps_its_quality_status(results, row):
    status = results[row["image_id"]]["quality_status"]
    if row["quality_status"] == "readable":
        assert status == "readable"
    else:
        assert status != "readable"


def test_development_wrong_values_do_not_increase(results):
    wrong = {(row["image_id"], field) for row in DEVELOPMENT_ROWS if row["quality_status"] == "readable"
             for field in wrong_fields(row, results[row["image_id"]])}
    assert wrong <= KNOWN_DEVELOPMENT_ERRORS, sorted(wrong - KNOWN_DEVELOPMENT_ERRORS)

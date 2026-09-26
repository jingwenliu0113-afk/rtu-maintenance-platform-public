"""
Golden Case｜測試（docs/06 第 9 節；docs/08 第 2 週：組長定稿並記錄雜湊，之後不得為配合新模型臨時替換）

fixtures/golden_case_001/golden_case.json 要符合：
- 照 docs/06 第 9 節的 9 個步驟，順序、模組都對；6 種反例都有
- 每個素材都寫明來源和狀態；已經放進來的檔案，SHA-256 要跟記錄的一樣（有人偷換檔案就會失敗）
- 從資料工廠複製來的素材，跟來源檔案一模一樣，而且不是任何模組的鎖定測試（holdout）
- 預期結果只用全組共用的案件狀態、M3 的四種故障類別
- 草稿（draft）可以有「待補」的素材；定稿（final）時所有素材都要到齊、都有雜湊

不需要資料庫。
    pytest tests/common/test_golden_case.py -q
"""

import hashlib
import json
from pathlib import Path
from typing import get_args

from app.common.schemas import CaseState

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/golden_case_001"
DATA_FACTORY = ROOT / "data_factory/releases/draft-v001"
FAULT_LABELS = {"normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"}
COUNTEREXAMPLES = {"low_quality_image", "missing_field", "unknown_or_low_confidence", "rag_no_evidence",
                   "unauthorized_approval", "duplicate_request"}


def load():
    return json.loads((FIXTURE / "golden_case.json").read_text(encoding="utf-8"))


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_nine_steps_in_order():
    """9 個步驟照 docs/06 第 9 節的順序；每一步都寫明模組、誰做、輸入和必須看到的結果。"""
    case = load()
    assert case["golden_case_id"] == "golden_case_001"
    assert [step["step"] for step in case["steps"]] == list(range(1, 10))
    assert [step["module"] for step in case["steps"]] == ["M1", "M1", "M2", "M3", "M4", "M5", "M5", "M5", "M5"]
    for step in case["steps"]:
        assert step["actor"] and step["input"] and step["expected"], step["step"]


def test_all_six_counterexamples():
    """docs/06 第 9 節要求的 6 種反例都有，而且都要安全失敗。"""
    kinds = {item["kind"] for item in load()["counterexamples"]}
    assert kinds == COUNTEREXAMPLES


def test_expected_results_use_shared_names():
    """預期的案件狀態只用全組共用的那一套；M3 預期的故障類別是四種之一，主案例是外氣風門卡住。"""
    case = load()
    states = set(get_args(CaseState))
    for step in case["steps"]:
        for state in step["expected"].get("case_states", []):
            assert state in states, (step["step"], state)
    m3 = next(step for step in case["steps"] if step["module"] == "M3")
    assert m3["expected"]["label"] in FAULT_LABELS and m3["expected"]["label"] == "oa_damper_stuck"
    assert case["steps"][-1]["expected"]["case_states"][-1] == "CLOSED"


def test_assets_match_their_recorded_hashes():
    """放進來的素材，SHA-256 要跟記錄的一樣；每個素材都寫明來源和狀態。"""
    case = load()
    assert case["assets"]
    for asset in case["assets"]:
        assert asset["source"] and asset["status"] in ("ready", "pending_owner"), asset["asset_id"]
        if asset["status"] == "ready":
            path = FIXTURE / asset["path"]
            assert path.is_file(), asset["path"]
            assert sha256(path) == asset["sha256"], f"{asset['path']} 的內容跟記錄的雜湊不一樣"


def test_copied_assets_come_from_non_locked_data():
    """從資料工廠複製來的素材，跟來源一模一樣，而且不是鎖定測試（holdout）的資料。"""
    labels = {row["image_id"]: row for row in map(json.loads, (DATA_FACTORY / "m2/labels.jsonl").read_text(
        encoding="utf-8").splitlines()) if row}
    copied = [asset for asset in load()["assets"] if asset.get("data_factory_id")]
    assert copied
    for asset in copied:
        label = labels[asset["data_factory_id"]]
        assert label["split"] != "holdout", asset["data_factory_id"]
        assert sha256(DATA_FACTORY / "m2" / label["file_path"]) == asset["sha256"], asset["data_factory_id"]


def test_final_version_has_every_asset():
    """草稿可以有待補的素材；定稿時所有素材都要到齊、都有雜湊（docs/08 第 2 週）。"""
    case = load()
    assert case["status"] in ("draft", "final")
    if case["status"] == "final":
        assert all(asset["status"] == "ready" and asset["sha256"] for asset in case["assets"])
    else:
        assert any(asset["status"] == "pending_owner" for asset in case["assets"])  # 草稿要寫明還缺什麼

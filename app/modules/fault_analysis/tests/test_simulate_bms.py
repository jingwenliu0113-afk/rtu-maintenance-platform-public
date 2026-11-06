"""
模擬 BMS（組長 M3 計畫第 4 項）：把 LBNL 片段的時間平移後送進真的匯入接口，分析結果要標示是展示資料。
用真的主程式和 Demo 登入，跟 Demo 當天走的路一樣。
"""

import csv
import inspect
import io
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.common import db
from app.main import app
from app.modules.fault_analysis import service, simulate_bms
from app.modules.fault_analysis.telemetry import ALL_COLUMNS, parse_csv
from app.modules.fault_analysis.tests.test_telemetry_import import (
    ASSET,
    INCIDENT,
    SITE,
    add_asset,
    analyze_url,
    reported_case,
)

SAMPLES = simulate_bms.load_samples()
GOLDEN = SAMPLES[0]


def rows_of(content: bytes) -> list[dict]:
    return list(csv.DictReader(io.StringIO(content.decode("utf-8"))))


def arguments(*extra: str):
    return simulate_bms.build_parser().parse_args(
        ["--site", SITE, "--asset", ASSET, "--incident", INCIDENT.isoformat(), *extra])


@pytest.fixture
def browser(use_test_database) -> TestClient:
    add_asset()
    return TestClient(app)


# ---------- 組資料 ----------

def test_default_sample_is_the_real_lbnl_golden_case():
    assert GOLDEN["group"] == "golden"
    assert GOLDEN["telemetry_dataset_id"] == "lbnl-rtu-experimental-v1"
    assert simulate_bms.find_sample(SAMPLES, None) is GOLDEN


def test_counter_examples_cannot_be_sent():
    """quality 組有刻意改壞的資料，不能當成 LBNL 片段送出。"""
    assert {sample["group"] for sample in SAMPLES} == {"golden", "validation"}
    with pytest.raises(simulate_bms.SimulationError):
        simulate_bms.find_sample(SAMPLES, "demo-quality-02")


def test_last_row_is_one_minute_before_the_incident():
    rows = rows_of(simulate_bms.build_csv(GOLDEN, INCIDENT))
    assert datetime.fromisoformat(rows[-1]["timestamp"]) == INCIDENT - timedelta(minutes=1)
    assert rows[-1]["timestamp"].endswith("+08:00")


def test_spacing_between_rows_is_kept():
    original = [datetime.fromisoformat(row["timestamp"]) for row in GOLDEN["observations"]]
    shifted = [datetime.fromisoformat(row["timestamp"]) for row in rows_of(simulate_bms.build_csv(GOLDEN, INCIDENT))]
    assert [b - a for a, b in zip(shifted, shifted[1:])] == [b - a for a, b in zip(original, original[1:])]


def test_values_are_not_changed_and_nothing_is_filled_in():
    rows = rows_of(simulate_bms.build_csv(GOLDEN, INCIDENT))
    assert tuple(rows[0]) == ALL_COLUMNS
    for row, source in zip(rows, GOLDEN["observations"]):
        for column in ALL_COLUMNS[1:]:
            if source.get(column) is None:
                assert row[column] == ""
            else:
                assert float(row[column]) == float(source[column])
    assert {row["economizer_enabled"] for row in rows} == {""}, "LBNL 沒有這個訊號，不能補"


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda s: s["sample_id"])
def test_every_sendable_sample_passes_the_format_check(sample):
    assert len(parse_csv(simulate_bms.build_csv(sample, INCIDENT))) == len(sample["observations"])


def test_incident_without_timezone_is_rejected():
    with pytest.raises(simulate_bms.SimulationError):
        simulate_bms.build_csv(GOLDEN, datetime(2026, 9, 21, 14, 0))
    with pytest.raises(SystemExit):
        simulate_bms.build_parser().parse_args(["--incident", "2026-09-21T14:00:00"])


def test_dataset_name_shows_the_data_is_simulated():
    assert simulate_bms.dataset_id(GOLDEN) == "lbnl-rtu-experimental-v1+simulated-bms"


def test_there_is_no_way_to_send_as_real_data():
    """展示資料要標示清楚：程式沒有任何參數或選項可以把 is_demo 關掉。"""
    assert not [name for name in inspect.signature(simulate_bms.send).parameters if "demo" in name]
    assert not [action for action in simulate_bms.build_parser()._actions
                if "demo" in action.dest or "allow" in action.dest or "real" in action.dest]


# ---------- 真的送進匯入接口 ----------

def test_send_then_analyze_shows_demo_label(browser, capsys):
    result = simulate_bms.run(browser, arguments())
    assert (result["row_count"], result["inserted_rows"], result["duplicate_rows"]) == (120, 120, 0)
    assert "row_count=120 inserted_rows=120 duplicate_rows=0" in capsys.readouterr().out
    with db.connect() as conn:
        assert conn.execute("SELECT DISTINCT is_demo, telemetry_dataset_id FROM telemetry_readings").fetchall() == [
            (True, "lbnl-rtu-experimental-v1+simulated-bms")]

    case_id = reported_case()
    response = browser.post(analyze_url(case_id))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["data"]["telemetry_source"]["is_demo"] is True
    assert any("展示" in warning for warning in body["warnings"])
    assert body["data"]["data_quality"]["row_count"] == 120
    assert body["data"]["telemetry_dataset_id"] == "lbnl-rtu-experimental-v1+simulated-bms"


def test_shifting_time_does_not_change_the_judgement(browser):
    simulate_bms.run(browser, arguments())
    data = browser.post(analyze_url(reported_case())).json()["data"]
    original = service.analyze("22222222-2222-4222-8222-222222222222", "x", "y", GOLDEN["observations"], [])
    assert (data["label"], data["method"]) == (original["label"], original["method"])


def test_sending_again_reports_all_rows_as_duplicates(browser):
    simulate_bms.run(browser, arguments())
    result = simulate_bms.run(browser, arguments())
    assert (result["inserted_rows"], result["duplicate_rows"]) == (0, 120)


def test_unknown_asset_is_reported(browser):
    args = simulate_bms.build_parser().parse_args(["--site", SITE, "--asset", "RTU-99", "--incident", INCIDENT.isoformat()])
    with pytest.raises(simulate_bms.SimulationError, match="404"):
        simulate_bms.run(browser, args)


def test_list_shows_sendable_samples(capsys):
    assert simulate_bms.main(["--list"]) == 0
    output = capsys.readouterr().out
    assert GOLDEN["sample_id"] in output and "demo-quality-02" not in output


def test_missing_arguments_are_rejected():
    with pytest.raises(SystemExit):
        simulate_bms.main(["--site", SITE])

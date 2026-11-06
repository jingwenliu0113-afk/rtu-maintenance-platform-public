"""
感測資料入口（組長 M3 計畫第 2、3 項）：CSV 匯入 telemetry_readings，主管在案件上按按鈕分析事發前兩小時。

- 匯入：欄位、時區、單位不對整份不收；重複匯入不覆蓋，回報重複幾筆；展示資料要標示
- 按鈕：依案件的設備和時間抓資料，交給現有的 service.analyze，結果連到 case_id
- 找不到資料：留下 unknown 紀錄並寫明原因，回 201，報修流程不中斷
"""

import csv
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.common import db
from app.common.errors import ApiError
from app.modules.fault_analysis import service, telemetry
from app.modules.fault_analysis.tests.conftest import login, make_window, new_case

SITE = "TY-PLANT-01"
ASSET = "RTU-01"
IMPORT_URL = "/api/v1/telemetry-readings/import"
TAIPEI = timezone(timedelta(hours=8))
INCIDENT = datetime(2026, 9, 21, 14, 0, tzinfo=TAIPEI)
HEADER = ("timestamp", "outdoor_air_temp_c", "return_air_temp_c", "mixed_air_temp_c", "supply_air_temp_c",
          "oa_damper_command_pct", "fan_status", "cooling_call", "economizer_enabled")
NO_COOLING_HEADER = tuple(c for c in HEADER if c not in ("cooling_call", "economizer_enabled"))


def window_before(incident=INCIDENT, rows=120, step_minutes=1):
    """事發前的資料：最後一筆在事發前 step_minutes 分鐘。"""
    start = incident - timedelta(minutes=rows * step_minutes)
    window = make_window(rows=rows)
    for index, row in enumerate(window):
        row["timestamp"] = (start + timedelta(minutes=index * step_minutes)).isoformat()
    return window


def to_csv(rows, columns=HEADER) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def rejected(content: bytes) -> ApiError:
    with pytest.raises(ApiError) as caught:
        telemetry.parse_csv(content)
    assert caught.value.status_code == 400
    return caught.value


def one_row(**changes) -> dict:
    return {**window_before(rows=1)[0], **changes}


def upload(client, content: bytes, *, site=SITE, asset=ASSET, dataset="site-bms-2026", is_demo="false", headers=None):
    return client.post(IMPORT_URL, files={"file": ("readings.csv", content, "text/csv")},
                       data={"site_code": site, "asset_id": asset, "telemetry_dataset_id": dataset, "is_demo": is_demo},
                       headers=headers or {})


def add_asset(site=SITE, asset=ASSET):
    with db.connect() as conn:
        conn.execute("INSERT INTO sites (site_code, site_name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (site, site))
        conn.execute("INSERT INTO assets (site_code, asset_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (site, asset))


@pytest.fixture
def asset(use_test_database):
    add_asset()


def reported_case(*, observed_at=INCIDENT.isoformat(), site=SITE, asset=ASSET, precision="hour", with_draft=True):
    """M1 已經送出報修的案件：case_inputs 放欄位，intake_drafts 記時間精度。"""
    case_id = new_case()
    fields = {"site_code": site, "asset_id": asset, "observed_at": observed_at}
    intake_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 1, %s)",
                     (intake_id, case_id, Jsonb(fields)))
        if with_draft:
            conn.execute("INSERT INTO intake_drafts (case_id, intake_id, channel, draft) "
                         "VALUES (%s, %s, 'internal_web', %s)",
                         (case_id, intake_id, Jsonb({"observed_at_precision": precision})))
    return case_id


def analyze_url(case_id: str) -> str:
    return f"/api/v1/cases/{case_id}/fault-analyses/from-telemetry"


def reading_count() -> int:
    with db.connect() as conn:
        return conn.execute("SELECT count(*) FROM telemetry_readings").fetchone()[0]


# ---------- CSV 解析：格式不對整份不收 ----------

def test_parse_keeps_values_and_leaves_blank_cells_empty():
    readings = telemetry.parse_csv(to_csv([one_row(cooling_call=None, supply_air_temp_c=13.5)]))
    assert len(readings) == 1
    assert readings[0]["supply_air_temp_c"] == 13.5
    assert readings[0]["cooling_call"] is None
    assert readings[0]["observed_at"].utcoffset() == timedelta(hours=8)


def test_parse_without_cooling_columns_does_not_fill_constants():
    """來源沒有冷卻資料是合法的（走降級判斷）；欄位留空，不用常數補。"""
    reading = telemetry.parse_csv(to_csv([one_row()], NO_COOLING_HEADER))[0]
    assert reading["cooling_call"] is None and reading["economizer_enabled"] is None


def test_parse_accepts_excel_bom():
    assert len(telemetry.parse_csv(b"\xef\xbb\xbf" + to_csv([one_row()]))) == 1


def test_missing_required_column_is_rejected():
    columns = tuple(c for c in HEADER if c != "supply_air_temp_c")
    error = rejected(to_csv([one_row()], columns))
    assert error.code == "TELEMETRY_CSV_COLUMNS"
    assert error.details["missing_columns"] == ["supply_air_temp_c"]


def test_unknown_column_is_rejected_so_wrong_units_are_not_dropped_silently():
    """supply_air_temp_f 不能被當成沒有這個欄位：不認得的欄位整份不收。"""
    header = ",".join(HEADER).replace("supply_air_temp_c", "supply_air_temp_f").encode()
    error = rejected(header + b"\n")
    assert error.details["unknown_columns"] == ["supply_air_temp_f"]


def test_duplicate_column_is_rejected():
    header = (",".join(HEADER) + ",fan_status").encode()
    assert rejected(header + b"\n").code == "TELEMETRY_CSV_COLUMNS"


@pytest.mark.parametrize("changes, column", [
    ({"timestamp": "2026-09-21T12:00:00"}, "timestamp"),                 # 沒有時區
    ({"timestamp": "09/21/2026 12:00"}, "timestamp"),                    # 格式不對
    ({"supply_air_temp_c": "abc"}, "supply_air_temp_c"),
    ({"supply_air_temp_c": "nan"}, "supply_air_temp_c"),
    ({"supply_air_temp_c": "inf"}, "supply_air_temp_c"),
    ({"supply_air_temp_c": 75.0}, "supply_air_temp_c"),                  # 華氏
    ({"oa_damper_command_pct": 150.0}, "oa_damper_command_pct"),
    ({"fan_status": 2}, "fan_status"),
])
def test_bad_value_is_rejected_with_line_number(changes, column):
    error = rejected(to_csv([one_row(), one_row(**changes)]))
    assert error.code == "TELEMETRY_CSV_ROWS"
    assert error.details["errors"][0]["line"] == 3   # 表頭是第 1 行
    assert error.details["errors"][0]["column"] == column


def test_row_with_wrong_number_of_cells_is_rejected():
    content = to_csv([one_row()]) + b"2026-09-21T12:00:00+08:00,1,2\n"
    assert rejected(content).details["errors"][0]["line"] == 3


def test_error_list_is_capped_but_total_is_reported():
    error = rejected(to_csv([one_row(fan_status=2)] * 50))
    assert len(error.details["errors"]) == telemetry.MAX_REPORTED_ERRORS
    assert error.details["error_count"] == 50


@pytest.mark.parametrize("content", [b"", b"\xff\xfe\x00", to_csv([])])
def test_empty_or_unreadable_file_is_rejected(content):
    assert rejected(content).code in ("TELEMETRY_CSV_EMPTY", "TELEMETRY_CSV_ENCODING")


# ---------- 匯入接口 ----------

def test_import_stores_rows_and_reports_counts(client, asset):
    response = upload(client, to_csv(window_before()), is_demo="true", dataset="lbnl-demo")
    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert (data["row_count"], data["inserted_rows"], data["duplicate_rows"]) == (120, 120, 0)
    assert data["is_demo"] is True
    with db.connect() as conn:
        rows = conn.execute("SELECT DISTINCT telemetry_dataset_id, is_demo, imported_by FROM telemetry_readings").fetchall()
    assert rows == [("lbnl-demo", True, "supervisor_a")]


def test_import_leaves_audit_event_without_case(client, asset):
    upload(client, to_csv(window_before()))
    with db.connect() as conn:
        rows = conn.execute("SELECT case_id, module, actor_id, after FROM audit_logs "
                            "WHERE action = 'telemetry_import'").fetchall()
    assert len(rows) == 1
    case_id, module, actor_id, after = rows[0]
    assert (case_id, module, actor_id) == (None, "rtu_fault_analysis", "supervisor_a")
    assert after["inserted_rows"] == 120 and after["site_code"] == SITE


def test_reimport_keeps_existing_rows_and_reports_duplicates(client, asset):
    """同設備同時間已有資料：不覆蓋，回報重複幾筆。"""
    upload(client, to_csv(window_before()))
    changed = [{**row, "supply_air_temp_c": 30.0} for row in window_before()]
    response = upload(client, to_csv(changed))
    assert response.status_code == 201
    data = response.json()["data"]
    assert (data["inserted_rows"], data["duplicate_rows"]) == (0, 120)
    assert "120" in response.json()["warnings"][0]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM telemetry_readings WHERE supply_air_temp_c = 30").fetchone()[0] == 0


def test_duplicate_timestamps_inside_one_file_are_reported(client, asset):
    row = one_row()
    data = upload(client, to_csv([row, row])).json()["data"]
    assert (data["inserted_rows"], data["duplicate_rows"]) == (1, 1)


def test_bad_file_stores_nothing(client, asset):
    bad = window_before()
    bad[-1]["fan_status"] = 2
    response = upload(client, to_csv(bad))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TELEMETRY_CSV_ROWS"
    assert reading_count() == 0


def test_unknown_asset_is_rejected(client, asset):
    response = upload(client, to_csv(window_before()), asset="RTU-99")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "ASSET_NOT_FOUND"


def test_is_demo_must_be_stated(client, asset):
    """展示資料要標示清楚：不能漏填就當成真實資料。"""
    response = client.post(IMPORT_URL, files={"file": ("r.csv", to_csv(window_before()), "text/csv")},
                           data={"site_code": SITE, "asset_id": ASSET, "telemetry_dataset_id": "x"})
    assert response.status_code == 400
    assert reading_count() == 0


def test_file_over_limit_is_rejected(client, asset, monkeypatch):
    monkeypatch.setattr(telemetry, "MAX_CSV_BYTES", 100)
    response = upload(client, to_csv(window_before()))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "TELEMETRY_CSV_TOO_LARGE"
    assert reading_count() == 0


@pytest.mark.parametrize("account", ["reporter_a", "auditor"])
def test_only_supervisor_can_import(client, asset, account):
    login(account)
    assert upload(client, to_csv(window_before())).status_code == 403
    assert reading_count() == 0


def test_import_with_same_key_runs_once(client, asset):
    headers = {"Idempotency-Key": "import-1"}
    first = upload(client, to_csv(window_before()), headers=headers)
    again = upload(client, to_csv(window_before()), headers=headers)
    assert again.status_code == 201
    assert again.json()["data"] == first.json()["data"]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM audit_logs WHERE action = 'telemetry_import'").fetchone()[0] == 1


def test_import_key_cannot_be_reused_for_another_file(client, asset):
    headers = {"Idempotency-Key": "import-2"}
    upload(client, to_csv(window_before()), headers=headers)
    other = upload(client, to_csv(window_before(rows=10)), headers=headers)
    assert other.status_code == 409


def test_same_device_and_time_cannot_be_stored_twice(use_test_database):
    add_asset()
    statement = ("INSERT INTO telemetry_readings (site_code, asset_id, observed_at, telemetry_dataset_id, is_demo, "
                 "import_batch_id, imported_by) VALUES (%s, %s, %s, 'd', false, gen_random_uuid(), 'a')")
    with db.connect() as conn:
        conn.execute(statement, (SITE, ASSET, INCIDENT))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(statement, (SITE, ASSET, INCIDENT))


def test_training_and_evaluation_never_read_the_table():
    """展示用的模擬資料不放進訓練或評估：pipeline 完全不碰 telemetry_readings。"""
    pipeline = Path(__file__).resolve().parents[1] / "pipeline"
    assert not [path.name for path in pipeline.glob("*.py") if "telemetry_readings" in path.read_text(encoding="utf-8")]


# ---------- 案件按鈕 ----------

def test_button_analyzes_two_hours_before_the_incident_and_links_to_case(client, asset):
    observations = window_before()
    upload(client, to_csv(observations + window_before(INCIDENT + timedelta(hours=3))))
    case_id = reported_case()
    response = client.post(analyze_url(case_id))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["case_id"] == case_id
    data = body["data"]
    assert data["data_quality"]["row_count"] == 120
    expected = service.analyze(case_id, "x", "y", observations, [])
    assert (data["label"], data["method"]) == (expected["label"], expected["method"])
    source = data["telemetry_source"]
    assert (source["site_code"], source["asset_id"], source["is_demo"]) == (SITE, ASSET, False)
    assert datetime.fromisoformat(source["window_end"]) == INCIDENT
    assert datetime.fromisoformat(source["window_start"]) == INCIDENT - timedelta(minutes=120)
    assert data["telemetry_dataset_id"] == "site-bms-2026"
    latest = client.get(f"/api/v1/cases/{case_id}/fault-analyses/latest").json()["data"]
    assert latest["fault_analysis_id"] == data["fault_analysis_id"]
    assert latest["telemetry_source"] == source
    assert [e["action"] for e in latest["audit_events"]] == ["fault_analysis_create"]


def test_window_does_not_include_the_moment_of_the_incident_or_later(client, asset):
    upload(client, to_csv(window_before(rows=120) + [one_row(timestamp=INCIDENT.isoformat())]))
    data = client.post(analyze_url(reported_case())).json()["data"]
    assert data["data_quality"]["row_count"] == 120


def test_other_devices_data_is_not_used(client, asset):
    add_asset(asset="RTU-02")
    upload(client, to_csv(window_before()), asset="RTU-02")
    data = client.post(analyze_url(reported_case())).json()["data"]
    assert data["label"] == "unknown"
    assert "RTU-01" in data["abstention_reason"]


def test_csv_without_cooling_goes_to_degraded_judgement(client, asset):
    upload(client, to_csv(window_before(), NO_COOLING_HEADER))
    data = client.post(analyze_url(reported_case())).json()["data"]
    assert data["method"] == "rule_based_degraded"
    assert data["ai_comparison"] is None


def test_too_few_rows_stop_at_the_quality_check(client, asset):
    upload(client, to_csv(window_before(rows=60)))
    body = client.post(analyze_url(reported_case())).json()
    assert body["data"]["label"] == "unknown"
    assert "時窗過短" in body["data"]["abstention_reason"]


def test_five_minute_data_is_blocked_by_the_quality_check(client, asset):
    upload(client, to_csv(window_before(rows=24, step_minutes=5)))
    body = client.post(analyze_url(reported_case())).json()
    assert body["data"]["label"] == "unknown"
    assert any(i["code"] == "SAMPLING_INTERVAL_TOO_LONG" for i in body["data"]["data_quality"]["issues"])


def test_demo_data_is_labelled_on_the_result(client, asset):
    upload(client, to_csv(window_before()), is_demo="true")
    body = client.post(analyze_url(reported_case())).json()
    assert body["data"]["telemetry_source"]["is_demo"] is True
    assert any("展示" in warning for warning in body["warnings"])


def test_window_with_any_demo_row_counts_as_demo(client, asset):
    rows = window_before()
    upload(client, to_csv(rows[:60]))
    upload(client, to_csv(rows[60:]), is_demo="true", dataset="other")
    data = client.post(analyze_url(reported_case())).json()["data"]
    assert data["telemetry_source"]["is_demo"] is True
    assert data["telemetry_dataset_id"] == "other+site-bms-2026"


def test_approximate_incident_time_is_warned_about(client, asset):
    upload(client, to_csv(window_before()))
    body = client.post(analyze_url(reported_case(precision="approx"))).json()
    assert any("約略" in warning for warning in body["warnings"])
    assert body["data"]["data_quality"]["row_count"] == 120


def test_case_without_draft_record_still_works(client, asset):
    """沒有經過 M1 草稿的案件（展示、測試）：有欄位就照常分析。"""
    upload(client, to_csv(window_before()))
    body = client.post(analyze_url(reported_case(with_draft=False))).json()
    assert body["data"]["data_quality"]["row_count"] == 120


@pytest.mark.parametrize("account", ["reporter_a", "auditor"])
def test_only_supervisor_can_press_the_button(client, asset, account):
    case_id = reported_case()
    login(account)
    assert client.post(analyze_url(case_id)).status_code == 403


def test_button_on_missing_case_is_404(client):
    assert client.post(analyze_url(str(uuid4()))).status_code == 404


def test_button_with_same_key_runs_once(client, asset):
    upload(client, to_csv(window_before()))
    case_id = reported_case()
    headers = {"Idempotency-Key": "press-1"}
    first = client.post(analyze_url(case_id), headers=headers).json()
    second = client.post(analyze_url(case_id), headers=headers).json()
    assert first["data"]["fault_analysis_id"] == second["data"]["fault_analysis_id"]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM fault_analyses WHERE case_id = %s", (case_id,)).fetchone()[0] == 1


# ---------- 找不到資料：留下 unknown 紀錄並寫明原因，流程不中斷 ----------

@pytest.mark.parametrize("make_case, expected", [
    (new_case, "報修資料"),
    (lambda: reported_case(asset=None), "設備編號"),
    (lambda: reported_case(site=None), "地點"),
    (lambda: reported_case(observed_at=None), "事發時間"),
    (lambda: reported_case(observed_at="2026-09-21T14:00:00"), "時區"),
    (lambda: reported_case(precision="day"), "日期"),
    (reported_case, "沒有 TY-PLANT-01 RTU-01 的感測資料"),
])
def test_missing_data_leaves_unknown_record_with_reason(client, asset, make_case, expected):
    case_id = make_case()
    response = client.post(analyze_url(case_id))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "needs_review" and body["needs_human_review"] is True
    data = body["data"]
    assert data["label"] == data["model_label"] == "unknown"
    assert data["method"] == "none"
    assert expected in data["abstention_reason"]
    assert data["abstention_reason"] in body["warnings"]
    assert data["decision_trail"][0]["event"] == "abstained"
    assert body["evidence"] == []
    stored = client.get(f"/api/v1/cases/{case_id}/fault-analyses/latest").json()["data"]
    assert stored["abstention_reason"] == data["abstention_reason"]
    assert stored["audit_events"][0]["reason"] == data["abstention_reason"]


def test_data_outside_the_window_is_explained_with_the_range_we_have(client, asset):
    upload(client, to_csv(window_before(INCIDENT - timedelta(days=30))))
    reason = client.post(analyze_url(reported_case())).json()["data"]["abstention_reason"]
    assert "事發前兩小時" in reason
    assert "2026-08-22" in reason


def test_missing_data_does_not_change_the_case_state(client, asset):
    case_id = reported_case()
    client.post(analyze_url(case_id))
    with db.connect() as conn:
        assert conn.execute("SELECT state FROM cases WHERE case_id = %s", (case_id,)).fetchone()[0] == "PENDING_ANALYSIS"

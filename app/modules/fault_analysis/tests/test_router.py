"""
M3 四支 API（docs/03 第 4.2、4.3 節；權限依 docs/06 第 3 節）。

需要資料庫（docker compose up -d --wait）；用的是 _test 資料庫。本機沒啟動會跳過。
"""

from uuid import uuid4

import psycopg

from app.common import db
from app.common.schemas import ErrorEnvelope, SuccessEnvelope

from .conftest import analysis_request, audit_actions, login, logout, make_window, new_case

LABELS = {"normal", "oa_damper_stuck", "incorrect_economizer_setpoint", "supply_air_temperature_sensor_bias"}


def create(client, case_id, observations=None, headers=None) -> dict:
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses",
                           json=analysis_request(observations or make_window()), headers=headers or {})
    assert response.status_code == 201, response.text
    return response.json()


def error_code(response) -> str:
    return ErrorEnvelope.model_validate(response.json()).error.code


# ---------- 建立分析 ----------

def test_create_returns_201_with_contract_fields(client, case_id):
    envelope = SuccessEnvelope.model_validate(create(client, case_id))
    assert envelope.case_id == case_id
    assert envelope.module == "rtu_fault_analysis"
    data = envelope.data
    for key in ("fault_analysis_id", "label", "model_label", "low_confidence", "data_quality", "method"):
        assert key in data
    assert data["label"] in LABELS | {"unknown"}
    assert "observations" not in data, "原始輸入存在資料庫，不放進 API 回應"
    assert envelope.model_version
    assert envelope.confidence is None or 0 <= envelope.confidence <= 1
    if data["class_probabilities"] is not None:
        assert set(data["class_probabilities"]) == LABELS
        assert abs(sum(data["class_probabilities"].values()) - 1) < 1e-3


def test_analysis_and_audit_are_stored_in_the_database(client, case_id, use_test_database):
    fault_analysis_id = create(client, case_id)["data"]["fault_analysis_id"]
    with psycopg.connect(use_test_database) as conn:
        row = conn.execute("SELECT case_id::text, label, model_version, data->'observations' IS NOT NULL "
                           "FROM fault_analyses WHERE fault_analysis_id = %s", (fault_analysis_id,)).fetchone()
    assert row[0] == case_id and row[1] and row[2] and row[3]
    assert audit_actions(case_id) == ["fault_analysis_create"]


def test_unknown_follows_contract(client, case_id):
    """拒答時：status=needs_review、label=unknown、low_confidence 與 needs_human_review 都是 true，並說明原因。"""
    body = create(client, case_id, make_window(rows=5))
    assert body["status"] == "needs_review"
    assert body["data"]["label"] == "unknown"
    assert body["data"]["low_confidence"] is True
    assert body["needs_human_review"] is True
    assert body["data"]["abstention_reason"] and body["warnings"]


def test_case_must_exist(client, use_test_database):
    for case_id in ("not-a-uuid", str(uuid4())):
        response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window()))
        assert response.status_code == 404
        assert error_code(response) == "CASE_NOT_FOUND"
        assert ErrorEnvelope.model_validate(response.json()).case_id == case_id


def test_missing_required_field_returns_400(client, case_id):
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json={"observations": []})
    assert response.status_code == 400
    assert error_code(response) == "INVALID_REQUEST"


def test_must_log_in(client, case_id):
    logout()
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window()))
    assert response.status_code == 401


def test_only_supervisor_can_run_analysis_and_rejection_is_recorded(client, case_id):
    for account in ("reporter_a", "technician_a", "auditor", "admin"):
        login(account)
        response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window()))
        assert response.status_code == 403, account
    assert audit_actions(case_id) == ["security_rejection"] * 4
    login("supervisor_a")
    create(client, case_id)
    assert audit_actions(case_id)[-1] == "fault_analysis_create"


# ---------- 查詢 ----------

def test_get_latest_and_by_id(client, case_id):
    created = create(client, case_id)
    fault_analysis_id = created["data"]["fault_analysis_id"]

    latest = client.get(f"/api/v1/cases/{case_id}/fault-analyses/latest")
    assert latest.status_code == 200
    assert latest.json()["data"]["fault_analysis_id"] == fault_analysis_id

    single = client.get(f"/api/v1/fault-analyses/{fault_analysis_id}")
    assert single.status_code == 200
    assert single.json()["case_id"] == case_id
    assert single.json()["data"]["label"] == created["data"]["label"]
    assert [e["action"] for e in single.json()["data"]["audit_events"]] == ["fault_analysis_create"]


def test_auditor_can_read_but_reporter_cannot(client, case_id):
    fault_analysis_id = create(client, case_id)["data"]["fault_analysis_id"]
    login("auditor")
    assert client.get(f"/api/v1/fault-analyses/{fault_analysis_id}").status_code == 200
    for account in ("reporter_a", "technician_a"):
        login(account)
        assert client.get(f"/api/v1/fault-analyses/{fault_analysis_id}").status_code == 403
        assert client.get(f"/api/v1/cases/{case_id}/fault-analyses/latest").status_code == 403


def test_latest_without_analysis_returns_404(client, case_id):
    response = client.get(f"/api/v1/cases/{case_id}/fault-analyses/latest")
    assert response.status_code == 404
    assert error_code(response) == "FAULT_ANALYSIS_NOT_FOUND"


def test_unknown_fault_analysis_returns_404(client, use_test_database):
    for fault_analysis_id in ("does-not-exist", str(uuid4())):
        for response in (
            client.get(f"/api/v1/fault-analyses/{fault_analysis_id}"),
            client.post(f"/api/v1/fault-analyses/{fault_analysis_id}/reviews",
                        json={"review_label": "normal", "review_note": "x", "actor_id": "supervisor_a"}),
        ):
            assert response.status_code == 404
            assert error_code(response) == "FAULT_ANALYSIS_NOT_FOUND"


# ---------- 人工覆核 ----------

def review(client, fault_analysis_id, **fields):
    body = {"review_label": "normal", "review_note": "現場確認", "actor_id": "supervisor_a", **fields}
    return client.post(f"/api/v1/fault-analyses/{fault_analysis_id}/reviews", json=body)


def test_review_keeps_model_label(client, case_id):
    created = create(client, case_id)
    fault_analysis_id = created["data"]["fault_analysis_id"]
    model_label = created["data"]["model_label"]
    review_label = "normal" if model_label != "normal" else "oa_damper_stuck"

    response = review(client, fault_analysis_id, review_label=review_label)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["model_label"], data["review_label"]) == (model_label, review_label)

    after = client.get(f"/api/v1/fault-analyses/{fault_analysis_id}").json()["data"]
    assert after["model_label"] == model_label, "覆核不可以覆寫模型原判"
    assert after["label"] == created["data"]["label"]
    assert after["latest_review_label"] == review_label
    assert len(after["reviews"]) == 1
    assert audit_actions(case_id) == ["fault_analysis_create", "fault_analysis_review"]


def test_only_supervisor_can_review(client, case_id):
    fault_analysis_id = create(client, case_id)["data"]["fault_analysis_id"]
    for account in ("auditor", "technician_a", "reporter_a"):
        login(account)
        assert review(client, fault_analysis_id, actor_id=account).status_code == 403
    assert audit_actions(case_id).count("security_rejection") == 3


def test_review_actor_id_must_match_the_logged_in_supervisor(client, case_id):
    """body 的 actor_id 只用來比對，不能冒用別人（docs/06 第 3 節）。"""
    fault_analysis_id = create(client, case_id)["data"]["fault_analysis_id"]
    response = review(client, fault_analysis_id, actor_id="supervisor_b")
    assert response.status_code == 403
    assert audit_actions(case_id)[-1] == "security_rejection"
    assert client.get(f"/api/v1/fault-analyses/{fault_analysis_id}").json()["data"]["reviews"] == []


def test_review_rejects_unknown_label_and_blank_note(client, case_id):
    fault_analysis_id = create(client, case_id)["data"]["fault_analysis_id"]
    assert review(client, fault_analysis_id, review_label="compressor_failure").status_code == 400
    assert review(client, fault_analysis_id, review_note="").status_code == 400


def test_review_conflict_returns_409(client, case_id):
    """兩位主管同時覆核：後送出、且沒看到前一筆覆核的人會收到 409，而且留下紀錄。"""
    fault_analysis_id = create(client, case_id)["data"]["fault_analysis_id"]
    first = review(client, fault_analysis_id, based_on_review_id=None)
    assert first.status_code == 200
    login("supervisor_b")
    stale = review(client, fault_analysis_id, actor_id="supervisor_b", based_on_review_id="")
    assert stale.status_code == 409
    assert error_code(stale) == "REVIEW_CONFLICT"
    fresh = review(client, fault_analysis_id, actor_id="supervisor_b",
                   based_on_review_id=first.json()["data"]["review_id"])
    assert fresh.status_code == 200
    assert audit_actions(case_id) == ["fault_analysis_create", "fault_analysis_review",
                                      "security_rejection", "fault_analysis_review"]


# ---------- 防重複送出 ----------

def test_idempotency_key_replays_without_creating_twice(client, case_id, use_test_database):
    url = f"/api/v1/cases/{case_id}/fault-analyses"
    headers = {"Idempotency-Key": "retry-001"}
    first = client.post(url, json=analysis_request(make_window()), headers=headers)
    again = client.post(url, json=analysis_request(make_window()), headers=headers)
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json(), "重送要回第一次的結果"

    other = client.post(url, json=analysis_request(make_window(), window="another"), headers=headers)
    assert other.status_code == 409
    assert error_code(other) == "IDEMPOTENCY_KEY_REUSED"

    with psycopg.connect(use_test_database) as conn:
        count = conn.execute("SELECT count(*) FROM fault_analyses WHERE case_id = %s", (case_id,)).fetchone()[0]
    assert count == 1
    assert audit_actions(case_id) == ["fault_analysis_create"]


def test_review_idempotency_key(client, case_id):
    fault_analysis_id = create(client, case_id)["data"]["fault_analysis_id"]
    headers = {"Idempotency-Key": "review-001"}
    body = {"review_label": "normal", "review_note": "A", "actor_id": "supervisor_a", "based_on_review_id": None}
    url = f"/api/v1/fault-analyses/{fault_analysis_id}/reviews"
    first = client.post(url, json=body, headers=headers)
    again = client.post(url, json=body, headers=headers)   # 沒有 key 的話，這次會因為 based_on_review_id 過期而 409
    assert first.status_code == again.status_code == 200
    assert first.json()["data"]["review_id"] == again.json()["data"]["review_id"]
    assert len(client.get(f"/api/v1/fault-analyses/{fault_analysis_id}").json()["data"]["reviews"]) == 1


def test_different_cases_do_not_share_latest(client, use_test_database):
    first, second = new_case(), new_case()
    create(client, first)
    assert client.get(f"/api/v1/cases/{second}/fault-analyses/latest").status_code == 404


def test_idempotency_bookkeeping_records_the_real_status_code(client, case_id, use_test_database):
    """共用的 idempotency_keys 要記下實際的回應碼：建立分析 201、覆核 200。"""
    created = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=analysis_request(make_window()),
                          headers={"Idempotency-Key": "status-create"})
    fault_analysis_id = created.json()["data"]["fault_analysis_id"]
    client.post(f"/api/v1/fault-analyses/{fault_analysis_id}/reviews", headers={"Idempotency-Key": "status-review"},
                json={"review_label": "normal", "review_note": "A", "actor_id": "supervisor_a"})
    with psycopg.connect(use_test_database) as conn:
        rows = dict(conn.execute("SELECT idempotency_key, status_code FROM idempotency_keys "
                                 "WHERE idempotency_key IN ('status-create', 'status-review')").fetchall())
    assert rows == {"status-create": 201, "status-review": 200}


# ---------- 引用的證據（docs/06 第 5.2 節） ----------

def add_evidence(case_id: str) -> str:
    """在共用的 evidence 表放一筆屬於這個案件的證據（模擬 M2 上傳的圖片）。"""
    evidence_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO evidence (evidence_id, case_id, file_path, sha256, content_type, created_by) "
                     "VALUES (%s, %s, 'evidence/panel.jpg', 'abc123', 'image/jpeg', 'reporter_a')", (evidence_id, case_id))
    return evidence_id


def test_source_evidence_from_the_same_case_is_accepted(client, case_id):
    evidence_id = add_evidence(case_id)
    body = analysis_request(make_window()) | {"source_evidence_ids": [evidence_id]}
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=body)
    assert response.status_code == 201, response.text
    assert response.json()["data"]["source_evidence_ids"] == [evidence_id]


def test_source_evidence_must_belong_to_the_case(client, case_id, use_test_database):
    """別的案件的證據、不存在的 ID、格式不對的 ID 都回 404，不建立分析；安全紀錄不留下別的案件的 ID。"""
    other_case = new_case()
    foreign = add_evidence(other_case)
    for evidence_ids in ([foreign], [str(uuid4())], ["not-a-uuid"], [add_evidence(case_id), foreign]):
        body = analysis_request(make_window()) | {"source_evidence_ids": evidence_ids}
        response = client.post(f"/api/v1/cases/{case_id}/fault-analyses", json=body)
        assert response.status_code == 404, response.text
        assert error_code(response) == "EVIDENCE_NOT_FOUND"
        assert foreign not in response.text
    assert audit_actions(case_id) == ["security_rejection"] * 4
    assert audit_actions(other_case) == []
    with psycopg.connect(use_test_database) as conn:
        stored = conn.execute("SELECT count(*) FROM fault_analyses WHERE case_id = %s", (case_id,)).fetchone()[0]
        audit_text = str(conn.execute("SELECT data FROM audit_logs WHERE case_id = %s", (case_id,)).fetchall())
    assert stored == 0
    assert foreign not in audit_text

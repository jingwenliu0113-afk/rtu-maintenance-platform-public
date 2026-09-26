"""
組員第 1 週要用的共用資料表｜測試（db/migrations/004；docs/00：共用資料表分工後 3 天凍結，所以分工前補齊）

- 案件代碼 cases.case_code（docs/01 第 4.1 節）：不能重複、不能是空白；沒經過 M1 建立的案件（測試、展示）可以沒有
- 地點與設備名冊 sites、assets（docs/01 第 4.2 節）：展示資料跟 M1 的測試資料、Golden Case 一致；
  設備一定屬於名冊裡的地點；同一個設備編號在不同地點可以重複（每個地點都有 RTU-01）
- M4 的回答 knowledge_answers（docs/04 第 4.2 節）：answer_status 只有 4 種；不是 grounded 一定要寫原因；
  引用（citations）要掛在真的存在、而且是同一個案件的回答底下
- 通知 notifications（docs/05 第 8 節、docs/06 第 7 節）：送到 LINE 的只有案件代碼、簡化狀態、內部連結三格；
  代碼一定是這個案件自己的；送達狀態只有 3 種

需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest tests/common/test_shared_tables.py -q
"""

import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from app.common import db

ROOT = Path(__file__).resolve().parents[2]
M1_CASES = ROOT / "data_factory" / "releases" / "draft-v001" / "m1" / "cases.jsonl"
GOLDEN_CASE = ROOT / "fixtures" / "golden_case_001" / "golden_case.json"


@pytest.fixture
def conn(use_test_database):
    """每個測試一條新的連線（測試資料庫，開始前清空）；測試結束就把沒有 commit 的改動全部復原。"""
    with psycopg.connect(use_test_database) as connection:
        yield connection
        connection.rollback()


def must_fail(conn, error, statement, params=()):
    """資料庫不收這一筆；只復原這一筆，同一個測試裡前面放的資料還在。"""
    with pytest.raises(error), conn.transaction():
        conn.execute(statement, params)


def new_case(conn, case_code=None):
    case_id = str(uuid4())
    conn.execute("INSERT INTO cases (case_id, state, case_code) VALUES (%s, 'INTAKE_DRAFT', %s)", (case_id, case_code))
    return case_id


# ---------- 案件代碼 ----------

def test_case_code_is_unique(conn):
    """兩個案件不能用同一個代碼（LINE 用代碼查案件，重複就會查到別人的案件）。"""
    new_case(conn, "K7Q2M9")
    must_fail(conn, psycopg.errors.UniqueViolation,
              "INSERT INTO cases (case_id, state, case_code) VALUES (gen_random_uuid(), 'INTAKE_DRAFT', 'K7Q2M9')")


def test_case_code_can_be_missing_but_not_blank(conn):
    """測試、展示直接建立的案件可以沒有代碼（兩個都沒有也可以）；有的話不能是空白。"""
    new_case(conn)
    new_case(conn)
    must_fail(conn, psycopg.errors.CheckViolation,
              "INSERT INTO cases (case_id, state, case_code) VALUES (gen_random_uuid(), 'INTAKE_DRAFT', '  ')")


# ---------- 地點與設備名冊 ----------

def m1_fields():
    """M1 測試資料每一題的標準答案欄位（地點、設備……）。"""
    lines = M1_CASES.read_text(encoding="utf-8").splitlines()
    return [json.loads(line)["ground_truth"]["fields"] for line in lines if line.strip()]


def test_seeded_sites_match_m1_data(conn, use_test_database):
    """展示資料的地點，跟 M1 測試資料用的一模一樣（代碼和名稱）。"""
    db.seed(use_test_database)
    seeded = set(conn.execute("SELECT site_code, site_name FROM sites").fetchall())
    assert seeded == {(fields["site_code"], fields["site_name"]) for fields in m1_fields()}


def test_seeded_assets_cover_m1_data_and_golden_case(conn, use_test_database):
    """每個地點都有 RTU-01～RTU-10，共 30 台；M1 測試資料和 Golden Case 用到的設備都在名冊裡。"""
    db.seed(use_test_database)
    seeded = set(conn.execute("SELECT site_code, asset_id FROM assets").fetchall())
    site_codes = {row[0] for row in conn.execute("SELECT site_code FROM sites")}
    assert seeded == {(code, f"RTU-{number:02d}") for code in site_codes for number in range(1, 11)}
    assert len(seeded) == 30

    used = {(fields["site_code"], fields["asset_id"]) for fields in m1_fields() if fields["asset_id"]}
    golden = json.loads(GOLDEN_CASE.read_text(encoding="utf-8"))
    intake = next(step["expected"]["fields"] for step in golden["steps"] if "fields" in step["expected"])
    used.add((intake["site_code"], intake["asset_id"]))
    assert used <= seeded, f"名冊裡沒有：{sorted(used - seeded)}"


def test_seeded_demo_cases_use_known_sites(conn, use_test_database):
    """展示用的案件，地點也要在名冊裡（M1 只收名冊裡的地點）。"""
    db.seed(use_test_database)
    unknown = conn.execute("SELECT site_code FROM cases WHERE site_code IS NOT NULL "
                           "AND site_code NOT IN (SELECT site_code FROM sites)").fetchall()
    assert unknown == []


def test_seed_can_run_again_without_duplicate_sites_or_assets(conn, use_test_database):
    """名冊可以重複放；放兩次，還是 3 個地點、30 台設備。"""
    db.seed(use_test_database)
    db.seed(use_test_database)
    counts = conn.execute("SELECT (SELECT count(*) FROM sites), (SELECT count(*) FROM assets)").fetchone()
    assert counts == (3, 30)


def test_asset_must_belong_to_a_known_site(conn):
    """設備一定屬於名冊裡的地點；同一個地點不能有兩台同編號，不同地點可以。"""
    conn.execute("INSERT INTO sites (site_code, site_name) VALUES ('TY-PLANT-01', '桃園一廠'), ('TC-WH-01', '台中倉庫')")
    conn.execute("INSERT INTO assets (site_code, asset_id) VALUES ('TY-PLANT-01', 'RTU-01'), ('TC-WH-01', 'RTU-01')")
    must_fail(conn, psycopg.errors.UniqueViolation,
              "INSERT INTO assets (site_code, asset_id) VALUES ('TY-PLANT-01', 'RTU-01')")
    must_fail(conn, psycopg.errors.ForeignKeyViolation,
              "INSERT INTO assets (site_code, asset_id) VALUES ('XX-FAKE-99', 'RTU-01')")


# ---------- M4 的回答 ----------

def new_answer(conn, case_id, status="grounded", refusal_reason=None, query="外氣風門卡住，先檢查什麼？"):
    answer_id = str(uuid4())
    conn.execute("INSERT INTO knowledge_answers (knowledge_answer_id, case_id, query, answer, answer_status, "
                 "refusal_reason, model_version, index_version) "
                 "VALUES (%s, %s, %s, '依核准文件檢查致動器連結。', %s, %s, 'gemma4:12b-it-q4_K_M', 'rtu-kb-v1.0.0')",
                 (answer_id, case_id, query, status, refusal_reason))
    return answer_id


def test_answer_status_is_one_of_four(conn):
    """answer_status 只有 4 種：grounded、insufficient_evidence、conflicting_sources、blocked_input。"""
    case_id = new_case(conn)
    new_answer(conn, case_id, "grounded")
    for status in ("insufficient_evidence", "conflicting_sources", "blocked_input"):
        new_answer(conn, case_id, status, "手冊裡找不到依據")
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        new_answer(conn, case_id, "probably_fine", "隨便")


@pytest.mark.parametrize("reason", [None, "", "   "], ids=["none", "empty", "spaces"])
def test_answer_without_grounding_needs_a_reason(conn, reason):
    """不是 grounded（證據不夠、文件衝突、擋下的輸入）一定要寫原因（docs/04 第 4.2 節）。"""
    case_id = new_case(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        new_answer(conn, case_id, "insufficient_evidence", reason)


def test_answer_query_cannot_be_blank(conn):
    """問題不能是空白（docs/04 第 4.2 節：query 不可空白）。"""
    case_id = new_case(conn)
    with pytest.raises(psycopg.errors.CheckViolation):
        new_answer(conn, case_id, query="  ")


def test_citation_must_belong_to_an_answer_of_the_same_case(conn):
    """引用要掛在真的存在、而且是同一個案件的回答底下（別的案件的回答不會混進來）。"""
    case_id, other_case = new_case(conn), new_case(conn)
    answer_id = new_answer(conn, case_id)
    conn.execute("INSERT INTO knowledge_documents (document_id, title, document_version, sha256) "
                 "VALUES ('RT-SVD03N-EN', 'ReliaTel 手冊', 'rev-2024', 'def456')")
    cite = ("INSERT INTO citations (citation_id, case_id, knowledge_answer_id, document_id, page) "
            "VALUES (gen_random_uuid(), %s, %s, 'RT-SVD03N-EN', 12)")
    conn.execute(cite, (case_id, answer_id))
    must_fail(conn, psycopg.errors.ForeignKeyViolation, cite, (case_id, str(uuid4())))  # 沒有這個回答
    must_fail(conn, psycopg.errors.ForeignKeyViolation, cite, (other_case, answer_id))  # 別的案件的回答


# ---------- 通知 ----------

LINE_FIELDS = {"case_code", "status_label", "link"}
NOTIFY = ("INSERT INTO notifications (notification_id, case_id, case_code, status_label, link) "
          "VALUES (gen_random_uuid(), %s, %s, %s, %s)")


def test_notification_has_only_three_fields_for_line(conn):
    """
    送到 LINE 的只有三格：案件代碼、簡化狀態、內部連結（docs/06 第 7 節）。其他欄位是寄送用的：哪個案件、送了沒、試了幾次。
    沒有欄位可以放設備細節、故障描述或照片；要加欄位，先跟組長說。
    """
    columns = {row[0] for row in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'notifications'")}
    assert columns == LINE_FIELDS | {"notification_id", "case_id", "delivery_status", "attempts", "last_error",
                                     "created_at", "updated_at"}


def test_notification_uses_the_cases_own_code(conn):
    """通知的代碼一定是這個案件自己的：不會把 A 案的狀態，用 B 案的代碼送給 B 案的報修者。"""
    case_a = new_case(conn, "A1B2C3")
    new_case(conn, "D4E5F6")
    conn.execute(NOTIFY, (case_a, "A1B2C3", "處理中", "/demo/cases"))
    must_fail(conn, psycopg.errors.ForeignKeyViolation, NOTIFY, (case_a, "D4E5F6", "處理中", "/demo/cases"))


@pytest.mark.parametrize("field", ["status_label", "link"])
def test_notification_fields_cannot_be_blank(conn, field):
    """簡化狀態和連結不能是空白（送出去才看得懂）。"""
    case_id = new_case(conn, "A1B2C3")
    values = {"status_label": "處理中", "link": "/demo/cases", field: "  "}
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(NOTIFY, (case_id, "A1B2C3", values["status_label"], values["link"]))


def test_notification_starts_queued_with_three_delivery_states(conn):
    """新的通知是「待送」、試過 0 次；送達狀態只有待送 queued、已送 sent、未送達 failed（之後可以重試）。"""
    case_id = new_case(conn, "A1B2C3")
    row = conn.execute(NOTIFY + " RETURNING delivery_status, attempts",
                       (case_id, "A1B2C3", "處理中", "/demo/cases")).fetchone()
    assert row == ("queued", 0)
    for status in ("sent", "failed", "queued"):
        conn.execute("UPDATE notifications SET delivery_status = %s", (status,))
    must_fail(conn, psycopg.errors.CheckViolation, "UPDATE notifications SET delivery_status = 'lost'")
    must_fail(conn, psycopg.errors.CheckViolation, "UPDATE notifications SET attempts = -1")

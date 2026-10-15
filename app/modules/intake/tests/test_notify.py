"""
M1 第 8 步：送出 M5 放進共用 notifications 表的狀態通知（tasks/M1 第 8 步第 3 點；docs/05 第 8 節）。

只送案件代碼、簡化狀態、內部連結三格；送到了 sent，送不出去 failed、attempts 加一、last_error 寫原因，之後可以重試。
只用本機模擬器和假的 LINE（組長 10/7：真的 LINE 推播有則數上限，不要反覆測）。

要用資料庫：本機先 docker compose up -d；沒啟動會跳過，GitHub 自動檢查一定會跑。
    pytest app/modules/intake/tests/test_notify.py -q
"""

from uuid import uuid4

import pytest

from app.common import audit, db
from app.common.auth import DEMO_ACCOUNTS, SYSTEM_AGENT
from app.modules.intake import line, line_api, notify
from app.modules.intake.store import store
from app.modules.intake.tests.test_router import login
from app.modules.work_order import notifications as m5

pytestmark = pytest.mark.usefixtures("m1_db")

SIM_USER = "Usim00000000000000000000000000001"
REAL_USER = "U0123456789abcdef0123456789abcdef"
DISPATCH = "/api/v1/integrations/line/notifications/dispatch"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(line.BASE_URL_ENV, raising=False)
    store.simulator_outbox.clear()
    yield
    store.simulator_outbox.clear()


def queue(record, state="ASSIGNED"):
    """M5 把案件改成 state 時會呼叫的 queue（放一筆待送的通知）。"""
    with db.connect() as conn, conn.transaction():
        m5.queue(conn, record.case_id, state)
    return record


def line_case(channel="line_simulator", line_user=SIM_USER):
    return store.create(None, actor=SYSTEM_AGENT, request_id=str(uuid4()), line_user_id=line_user, channel=channel)


def row(record):
    with db.connect() as conn:
        return conn.execute("SELECT delivery_status, attempts, last_error FROM notifications WHERE case_id = %s",
                            (record.case_id,)).fetchone()


def fake_push(monkeypatch, status, detail=None):
    calls = []

    def push(line_user_id, messages, retry_key=None):
        calls.append({"to": line_user_id, "messages": messages})
        return line_api.Delivery(status, detail)

    monkeypatch.setattr(line_api, "push", push)
    return calls


def test_simulator_case_gets_the_three_fields_only(monkeypatch):
    monkeypatch.setenv(line.BASE_URL_ENV, "https://intra.example")
    record = queue(line_case())
    results = notify.dispatch()
    assert row(record) == ("sent", 1, None)
    [message] = store.simulator_outbox
    assert message["user"] == line.user_tag(SIM_USER), "模擬器只放代號，不放 LINE 使用者識別值"
    assert message["text"] == line.TEMPLATES["status"].format(
        case_code=record.case_code, status_label="已安排技師",
        link=f"https://intra.example/demo/intake?case_code={record.case_code}")
    assert SIM_USER not in str(results) and record.case_code not in str(results)


def test_real_line_case_is_pushed_with_the_whitelisted_template(monkeypatch):
    calls = fake_push(monkeypatch, "sent")
    record = queue(line_case(channel="line", line_user=REAL_USER))
    notify.dispatch()
    assert row(record) == ("sent", 1, None)
    assert calls == [{"to": REAL_USER, "messages": line.build_notification(
        record.case_code, "已安排技師", f"/demo/intake?case_code={record.case_code}")}]


def test_failed_push_is_recorded_and_retried(monkeypatch):
    record = queue(line_case(channel="line", line_user=REAL_USER))
    fake_push(monkeypatch, "failed", "HTTP 500")
    notify.dispatch()
    assert row(record) == ("failed", 1, "HTTP 500")
    fake_push(monkeypatch, "sent")
    notify.dispatch()
    assert row(record) == ("sent", 2, None)


def test_token_not_configured_is_a_failure_with_the_reason(monkeypatch):
    monkeypatch.delenv(line_api.TOKEN_ENV, raising=False)
    record = queue(line_case(channel="line", line_user=REAL_USER))
    notify.dispatch()
    assert row(record) == ("failed", 1, "not_configured")


def test_gives_up_after_max_attempts(monkeypatch):
    record = queue(line_case(channel="line", line_user=REAL_USER))
    calls = fake_push(monkeypatch, "failed", "連不上 LINE")
    for _ in range(notify.MAX_ATTEMPTS + 2):
        notify.dispatch()
    assert row(record) == ("failed", notify.MAX_ATTEMPTS, "連不上 LINE")
    assert len(calls) == notify.MAX_ATTEMPTS


def test_sent_notification_is_not_sent_again():
    record = queue(line_case())
    notify.dispatch()
    notify.dispatch()
    assert row(record) == ("sent", 1, None)
    assert len(store.simulator_outbox) == 1


def test_case_started_on_the_internal_page_is_not_retried():
    """內部報修頁開始的案件沒有 LINE 帳號：記一次 no_line_user，之後不再試。"""
    record = store.create("reporter_a", actor=DEMO_ACCOUNTS["reporter_a"], request_id=str(uuid4()))
    queue(record)
    notify.dispatch()
    notify.dispatch()
    assert row(record) == ("failed", 1, notify.NO_LINE_USER)


def test_link_has_no_login_information(monkeypatch):
    """INTAKE_INTERNAL_BASE_URL 帶了帳號密碼：不接上去，只送站內路徑（docs/01 第 5.5 節）。"""
    monkeypatch.setenv(line.BASE_URL_ENV, "https://someone:secret@intra.example")
    record = queue(line_case())
    notify.dispatch()
    text = store.simulator_outbox[0]["text"]
    assert "secret" not in text and "@" not in text
    assert f"\n詳細內容請看：/demo/intake?case_code={record.case_code}" in text


def test_dispatch_api_is_for_supervisor_and_admin():
    assert login("reporter_a").post(DISPATCH).status_code == 403
    assert login("technician_a").post(DISPATCH).status_code == 403
    assert login().post(DISPATCH).status_code == 401
    assert login("admin").post(DISPATCH).status_code == 200


def test_dispatch_api_reports_counts_without_line_user_or_case_code():
    record = queue(line_case())
    response = login("supervisor_a").post(DISPATCH)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["module"] == "intake" and body["status"] == "success"
    assert (body["data"]["sent"], body["data"]["failed"]) == (1, 0)
    assert SIM_USER not in response.text and record.case_code not in response.text


def test_dispatch_api_with_the_same_idempotency_key_sends_once():
    """組長 10/7：要接受 Idempotency-Key；同一個人用同一個 key 重送，回第一次的結果，不會再送一次。"""
    queue(line_case())
    browser = login("supervisor_a")
    first = browser.post(DISPATCH, headers={"Idempotency-Key": "d-1"})
    later = queue(line_case(line_user="Usim00000000000000000000000000002"))
    again = browser.post(DISPATCH, headers={"Idempotency-Key": "d-1"})
    assert first.status_code == again.status_code == 200
    assert first.json()["data"] == again.json()["data"]
    assert row(later)[0] == "queued"
    assert len(store.simulator_outbox) == 1


def test_idempotency_key_used_for_another_request_is_rejected():
    """同一個 key 已經用在別的請求（這裡直接把記下的請求指紋換掉來模擬）：回 409，不送。"""
    admin = login("admin")
    assert admin.post(DISPATCH, headers={"Idempotency-Key": "k-1"}).status_code == 200
    with db.connect() as conn:
        conn.execute("UPDATE idempotency_keys SET fingerprint = 'another-request' "
                     "WHERE actor_id = 'admin' AND idempotency_key = 'k-1'")
    queue(line_case())
    response = admin.post(DISPATCH, headers={"Idempotency-Key": "k-1"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert store.simulator_outbox == []


def test_each_send_writes_an_audit_event_without_the_line_user(monkeypatch):
    """送一筆寫一筆稽核紀錄（送達狀態改前改後）；LINE 使用者識別值不能進稽核紀錄（docs/01 第 5.5 節）。"""
    fake_push(monkeypatch, "failed", "HTTP 500")
    record = queue(line_case(channel="line", line_user=REAL_USER))
    login("supervisor_a").post(DISPATCH)
    [event] = [e for e in audit.list_for_case(record.case_id) if e["action"] == "send_notification"]
    assert event["actor_id"] == "supervisor_a"
    assert event["before"] == {"delivery_status": "queued", "attempts": 0}
    assert event["after"] == {"delivery_status": "failed", "attempts": 1, "last_error": "HTTP 500"}
    assert REAL_USER not in str(audit.list_for_case(record.case_id))


# ---------- 組長 10/9：送到了但回應沒收到、或資料庫寫回中斷，重跑不能再送一次（X-Line-Retry-Key） ----------

class OnceOnlyLine:
    """
    假的 LINE，照 LINE 的規則：同一個 X-Line-Retry-Key 只收一次，之後回 409（已經收過）。
    lose_response=True：第一次收下之後假裝回應沒傳回來（連線逾時）。
    """

    def __init__(self, lose_response=False):
        self.keys, self.delivered, self.lose_response = [], [], lose_response

    def post(self, url, payload, token, timeout, retry_key=None):
        self.keys.append(retry_key)
        if retry_key in self.delivered:
            return 409
        self.delivered.append(retry_key)
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError("回應沒收到")
        return 200


@pytest.fixture
def once_only_line(monkeypatch):
    def make(**kwargs):
        fake = OnceOnlyLine(**kwargs)
        monkeypatch.setattr(line_api, "transport", fake)
        monkeypatch.setenv(line_api.TOKEN_ENV, "test-access-token")
        return fake
    return make


def notification_id(record):
    with db.connect() as conn:
        return conn.execute("SELECT notification_id::text FROM notifications WHERE case_id = %s",
                            (record.case_id,)).fetchone()[0]


def break_db_write(monkeypatch, times=1):
    """送出之後、寫回送達狀態時資料庫出錯 times 次（那個交易整個復原）。"""
    real, broken = audit.append, []

    def append(conn, module, event):
        if event["action"] == "send_notification" and len(broken) < times:
            broken.append(event)
            raise RuntimeError("資料庫寫回中斷")
        return real(conn, module, event)

    monkeypatch.setattr(audit, "append", append)


def is_internal_error(value):
    return value == f"{notify.INTERNAL_ERROR}：RuntimeError"


def test_every_attempt_uses_the_notifications_fixed_retry_key(once_only_line):
    fake = once_only_line(lose_response=True)
    record = queue(line_case(channel="line", line_user=REAL_USER))
    notify.dispatch()
    notify.dispatch()
    assert fake.keys == [notification_id(record)] * 2, "每次重試都帶同一個 retry key（就是這筆通知的 UUID）"


def test_response_lost_is_not_sent_twice(once_only_line):
    """LINE 收到了，但回應沒傳回來：記 failed；重跑時 LINE 回 409（已經收過）→ 算送到，報修者只收到一則。"""
    fake = once_only_line(lose_response=True)
    record = queue(line_case(channel="line", line_user=REAL_USER))
    notify.dispatch()
    assert row(record) == ("failed", 1, "連不上 LINE")
    notify.dispatch()
    assert row(record) == ("sent", 2, None)
    assert fake.delivered == [notification_id(record)]


def test_db_write_interrupted_after_sending_is_not_sent_twice(monkeypatch, once_only_line):
    """
    LINE 送到了，但寫回資料庫時中斷：這一筆另外記 failed（組長 10/15：不往外丟）；
    重跑時帶同一個 retry key，LINE 擋掉重複，只收到一則。
    """
    fake = once_only_line()
    record = queue(line_case(channel="line", line_user=REAL_USER))
    break_db_write(monkeypatch)
    [result] = notify.dispatch()
    assert result["status"] == "failed" and is_internal_error(result["detail"])
    status, attempts, error = row(record)
    assert (status, attempts) == ("failed", 1) and is_internal_error(error)
    notify.dispatch()
    assert row(record) == ("sent", 2, None)
    assert fake.delivered == [notification_id(record)]
    events = [e for e in audit.list_for_case(record.case_id) if e["action"] == "send_notification"]
    assert [e["after"]["delivery_status"] for e in events] == ["failed", "sent"]


def test_simulator_does_not_show_the_same_notification_twice(monkeypatch):
    """模擬器跟 LINE 一樣：同一筆通知（同一個 retry key）只收一次。"""
    record = queue(line_case())
    break_db_write(monkeypatch)
    notify.dispatch()
    notify.dispatch()
    assert row(record) == ("sent", 2, None)
    assert len(store.simulator_outbox) == 1


# ---------- 組長 10/15：一筆出錯不影響其他筆 ----------

def test_one_failing_notification_does_not_stop_the_rest(monkeypatch):
    """一筆寫回資料庫出錯：那一筆記 failed，其餘照送；API 回 200，不是 500。"""
    first = queue(line_case())
    second = queue(line_case(line_user="Usim00000000000000000000000000002"))
    break_db_write(monkeypatch)
    response = login("supervisor_a").post(DISPATCH)
    assert response.status_code == 200, response.text
    assert (response.json()["data"]["sent"], response.json()["data"]["failed"]) == (1, 1)
    assert row(first)[:2] == ("failed", 1) and row(second) == ("sent", 1, None)


def test_failure_that_cannot_be_recorded_is_reported_and_retried_later(monkeypatch):
    """連記 failed 都寫不進去（資料庫又出錯）：只在結果回報失敗，通知留在 queued，下次照樣重試；其餘照送。"""
    first = queue(line_case())
    second = queue(line_case(line_user="Usim00000000000000000000000000002"))
    break_db_write(monkeypatch, times=2)
    results = notify.dispatch()
    assert [r["status"] for r in results] == ["failed", "sent"]
    assert row(first) == ("queued", 0, None) and row(second) == ("sent", 1, None)
    notify.dispatch()
    assert row(first) == ("sent", 1, None)
    assert len(store.simulator_outbox) == 2, "第一筆模擬器已經收過，重試不會多一則"

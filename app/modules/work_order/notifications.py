"""
M5 工單流程 — 狀態通知（第 8 步；docs/05 第 8 節、docs/06 第 7 節）

案件狀態改變時，在共用的 notifications 表放一筆「待送」的通知，由 M1 的 LINE 功能發送（M5 不送 LINE、不做模擬器）。
送到 LINE 的只有三格：
- 案件代碼：cases.case_code（M1 建立案件時產生）。沒有代碼的案件沒經過 M1，不放通知
- 簡化狀態：下面 STATUS_LABELS 的固定句子，不帶工單內容、設備、故障或人名
- 內部連結：站內路徑，只帶案件代碼、不帶 case_id；M1 送出前接上公司內部／VPN 的網址

報修者看得到的狀態沒變就不再送一次（例如「等待主管核准」變成「已核准」，對報修者都是「已受理，等待安排維修」）。
跟改狀態在同一個交易裡：狀態沒改成（被擋下、出錯）就不會有通知；同一個請求重送也不會多一筆。
送達狀態（queued／sent／failed）和試過幾次由 M1 更新；送不出去的留在表裡讓 M1 重試，不影響工單流程。
"""

from urllib.parse import urlencode
from uuid import uuid4

import psycopg

from app.common.schemas import CaseState

# 報修者看得到的簡化狀態（docs/06 第 7 節）。M5 會把案件改成的每一個狀態都要在這裡
STATUS_LABELS: dict[CaseState, str] = {
    "PENDING_SUPERVISOR_APPROVAL": "已受理，等待安排維修",
    "APPROVED": "已受理，等待安排維修",
    "NEEDS_INFORMATION": "需要補充資料",
    "REJECTED": "不安排維修，案件結束",
    "ASSIGNED": "已安排技師",
    "IN_PROGRESS": "維修中",
    "PENDING_VERIFICATION": "維修完成，確認中",
    "CLOSED": "已結案",
}

# 報修者查看自己案件的內部頁（M1 的報修頁）
REPORTER_PAGE = "/demo/intake"


def link_for(case_code: str) -> str:
    """通知裡的內部連結：只帶案件代碼。"""
    return f"{REPORTER_PAGE}?{urlencode({'case_code': case_code})}"


def queue(conn: psycopg.Connection, case_id: str, state: CaseState) -> None:
    """案件剛改成 state 時呼叫（在改狀態的同一個交易裡，案件已經鎖住）。報修者看得到的狀態變了，就放一筆待送的通知。"""
    label = STATUS_LABELS.get(state)
    row = conn.execute("SELECT case_code FROM cases WHERE case_id = %s", (case_id,)).fetchone()
    if label is None or row is None or row[0] is None:
        return
    last = conn.execute("SELECT status_label FROM notifications WHERE case_id = %s ORDER BY created_at DESC LIMIT 1",
                        (case_id,)).fetchone()
    if last is not None and last[0] == label:
        return
    conn.execute("INSERT INTO notifications (notification_id, case_id, case_code, status_label, link) "
                 "VALUES (%s, %s, %s, %s, %s)", (str(uuid4()), case_id, row[0], label, link_for(row[0])))

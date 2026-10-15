"""
案件與報修草稿的存放處（第 8 步：存共用資料庫）。

- 案件：共用的 cases（case_id、state、reporter_id、case_code）。狀態只能用 app/common/case_state.py 改，這裡不寫 state
- 草稿：M1 的 intake_drafts（IntakeDraft.to_json）；送出時，欄位另外存進共用的 case_inputs（upsert_case_input）
- 從 LINE 開始的案件是哪個 LINE 使用者：M1 的 intake_line_users，只給送通知用；
  LINE 使用者 ID 不放進任何回應、畫面、日誌或稽核紀錄（docs/01 第 5.5 節）
- 建立案件、綁定報修者都留稽核紀錄（docs/06 第 3 節），跟資料寫在同一個交易
- LINE 事件去重和「回覆有沒有送到」：存共用的 idempotency_keys（line.py；伺服器重開也記得）
- LINE 上的安全事件、模擬器收到的通知：放記憶體（伺服器重開會清空，README 寫明）
"""

import hashlib
import json
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from app.common import audit, db
from app.common.auth import Actor
from app.common.errors import ApiError
from app.modules.intake.draft import IntakeDraft

MODULE = "intake"
# 案件代碼用的字：去掉容易看錯的 0/O、1/I/L（docs/01 第 4.1 節：不透明，不能推回 case_id、地點、設備）
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 6
# 建立案件的防重複送出：同一個 key 只能用在「建立案件」（用在別的請求回 409，跟 case_state 一樣）
_CREATE_FINGERPRINT = hashlib.sha256(json.dumps({"operation": "intake_create_case"}).encode("utf-8")).hexdigest()

# M1 的案件一定有草稿：別的模組（M5、M3 的測試和展示）直接建的案件沒有草稿，M1 找不到
_SELECT = (
    "SELECT c.case_id::text, d.intake_id::text, c.case_code, c.reporter_id, c.state, d.draft, d.channel, "
    "u.line_user_id, c.created_at FROM cases c JOIN intake_drafts d ON d.case_id = c.case_id "
    "LEFT JOIN intake_line_users u ON u.case_id = c.case_id")


@dataclass
class CaseRecord:
    """
    一個案件。從 LINE 開始的案件一開始不知道是哪個報修者（reporter_id 是 None），
    報修者登入後第一次打開內部連結時才綁定（claim）。
    line_user_id 是建立案件的 LINE 使用者，之後送狀態通知要用；不放進任何回應、畫面或日誌。
    """
    case_id: str
    intake_id: str
    case_code: str
    reporter_id: str | None
    case_state: str
    draft: IntakeDraft
    channel: str = "internal_web"
    line_user_id: str | None = field(default=None, repr=False)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def _record(row: tuple) -> CaseRecord:
    case_id, intake_id, code, reporter_id, state, draft, channel, line_user_id, created_at = row
    return CaseRecord(case_id=case_id, intake_id=intake_id, case_code=code, reporter_id=reporter_id,
                      case_state=state, draft=IntakeDraft.from_json(draft), channel=channel,
                      line_user_id=line_user_id, created_at=created_at)


def _uuid(value: str) -> str | None:
    """標準寫法的 UUID；不是 UUID 就回 None（不拿去查資料庫）。"""
    try:
        return str(UUID(str(value)))
    except ValueError:
        return None


class CaseStore:
    def __init__(self) -> None:
        # LINE 上的越權、要求內部資料請求（去識別：不存原話、不存 LINE 使用者識別值）
        self.line_security_events: list[dict[str, str]] = []
        # 送到本機 LINE 模擬器的狀態通知（notify.py 放進來、模擬器頁面列出來）：user 只放 line.user_tag 代號
        self.simulator_outbox: list[dict[str, str]] = []
        # 上面幾樣只在記憶體：同時有兩個請求進來時，用這把鎖排隊
        self.memory_lock = threading.RLock()

    # ---------- 建立 ----------

    def create(self, reporter_id: str | None, idempotency_key: str | None = None, *, actor: Actor,
               request_id: str, line_user_id: str | None = None, channel: str = "internal_web",
               conn: psycopg.Connection | None = None) -> CaseRecord:
        """
        建立案件：case_id、intake_id、不透明的 case_code，狀態 INTAKE_DRAFT，留一筆稽核紀錄。
        同一個人用同一個 Idempotency-Key 重送，回傳第一次建立的案件（用共用的 idempotency_keys）。
        給了 conn 就在呼叫端的交易裡建立（LINE 事件去重跟建立案件要同一個交易，line.py）。
        """
        if conn is not None:
            return self.lock(conn, self._insert(conn, reporter_id, actor, request_id, line_user_id, channel))
        key = idempotency_key if idempotency_key and reporter_id else None
        with db.connect() as conn, conn.transaction():
            if key:
                claimed = conn.execute(
                    "INSERT INTO idempotency_keys (actor_id, idempotency_key, fingerprint) VALUES (%s, %s, %s) "
                    "ON CONFLICT DO NOTHING RETURNING 1", (reporter_id, key, _CREATE_FINGERPRINT)).fetchone()
                if not claimed:
                    saved = conn.execute("SELECT fingerprint, response FROM idempotency_keys "
                                         "WHERE actor_id = %s AND idempotency_key = %s", (reporter_id, key)).fetchone()
                    if saved[0] != _CREATE_FINGERPRINT:
                        raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "這個 Idempotency-Key 已經用在不同的請求上",
                                       module=MODULE)
                    return self.get(saved[1]["case_id"])
            case_id = self._insert(conn, reporter_id, actor, request_id, line_user_id, channel)
            if key:
                conn.execute("UPDATE idempotency_keys SET status_code = 201, response = %s "
                             "WHERE actor_id = %s AND idempotency_key = %s",
                             (Jsonb({"case_id": case_id}), reporter_id, key))
        return self.get(case_id)

    def _insert(self, conn: psycopg.Connection, reporter_id: str | None, actor: Actor, request_id: str,
                line_user_id: str | None, channel: str) -> str:
        """在呼叫端的交易裡寫入案件、草稿、LINE 使用者和稽核紀錄，回傳 case_id。"""
        case_id, intake_id, code = str(uuid4()), str(uuid4()), self._new_code(conn)
        draft = IntakeDraft(reporter_id=reporter_id)
        conn.execute("INSERT INTO cases (case_id, state, reporter_id, case_code) "
                     "VALUES (%s, 'INTAKE_DRAFT', %s, %s)", (case_id, reporter_id, code))
        conn.execute("INSERT INTO intake_drafts (case_id, intake_id, channel, draft) VALUES (%s, %s, %s, %s)",
                     (case_id, intake_id, channel, Jsonb(draft.to_json())))
        if line_user_id:
            conn.execute("INSERT INTO intake_line_users (case_id, line_user_id, channel) VALUES (%s, %s, %s)",
                         (case_id, line_user_id, channel))
        audit.append(conn, MODULE, audit.new_event(case_id, "create_case", actor, None,
                                                   {"case_state": "INTAKE_DRAFT", "channel": channel}, request_id))
        return case_id

    # ---------- 讀 ----------

    def get(self, case_id: str) -> CaseRecord | None:
        case_id = _uuid(case_id)
        if case_id is None:
            return None
        with db.connect() as conn:
            row = conn.execute(f"{_SELECT} WHERE c.case_id = %s", (case_id,)).fetchone()
        return _record(row) if row else None

    def get_by_code(self, case_code: str) -> CaseRecord | None:
        with db.connect() as conn:
            row = conn.execute(f"{_SELECT} WHERE c.case_code = %s", (case_code.strip().upper(),)).fetchone()
        return _record(row) if row else None

    def recent(self, reporter_id: str | None = None, limit: int = 20) -> list[CaseRecord]:
        """最近建立的案件，新的在前面。給了 reporter_id 就只列這個人的。"""
        where, params = ("WHERE c.reporter_id = %s", (reporter_id, limit)) if reporter_id else ("", (limit,))
        with db.connect() as conn:
            rows = conn.execute(f"{_SELECT} {where} ORDER BY c.created_at DESC LIMIT %s", params).fetchall()
        return [_record(row) for row in rows]

    # ---------- 在呼叫端的交易裡改 ----------

    def lock(self, conn: psycopg.Connection, case_id: str) -> CaseRecord | None:
        """在呼叫端的交易裡鎖住案件並讀出來（改草稿、寫稽核紀錄之前先鎖）。"""
        row = conn.execute(f"{_SELECT} WHERE c.case_id = %s FOR UPDATE OF c", (case_id,)).fetchone()
        return _record(row) if row else None

    def save_draft(self, conn: psycopg.Connection, record: CaseRecord) -> None:
        conn.execute("UPDATE intake_drafts SET draft = %s, updated_at = now() WHERE case_id = %s",
                     (Jsonb(record.draft.to_json()), record.case_id))

    def upsert_case_input(self, conn: psycopg.Connection, record: CaseRecord) -> int:
        """
        送出報修時把 docs/01 第 4.2 節的欄位存進共用的 case_inputs（docs/01 第 4.1 節）：
        case_input_id 就是 intake_id；data 只放 GET intake 回應 data.fields 那一包（一層）；
        第一次新增，之後再送出更新同一筆、version 加一。回傳現在的 version。
        """
        fields = record.draft.output_fields()
        conn.execute("UPDATE cases SET site_code = %s, updated_at = now() WHERE case_id = %s",
                     (fields["site_code"], record.case_id))
        return conn.execute(
            "INSERT INTO case_inputs (case_input_id, case_id, version, data) VALUES (%s, %s, 1, %s) "
            "ON CONFLICT (case_input_id) DO UPDATE SET version = case_inputs.version + 1, data = EXCLUDED.data "
            "RETURNING version", (record.intake_id, record.case_id, Jsonb(fields))).fetchone()[0]

    # ---------- 綁定報修者 ----------

    def claim(self, record: CaseRecord, actor: Actor, request_id: str) -> bool:
        """
        從 LINE 開始、還沒綁定報修者的案件，綁定給第一個打開內部連結的報修者（留稽核紀錄）。
        已經是別人的案件不能綁。回傳這個報修者現在能不能用這個案件。
        """
        with db.connect() as conn, conn.transaction():
            locked = self.lock(conn, record.case_id)
            if locked is None:
                return False
            if locked.reporter_id is None:
                conn.execute("UPDATE cases SET reporter_id = %s, updated_at = now() WHERE case_id = %s",
                             (actor.actor_id, locked.case_id))
                locked.draft.reporter_id = actor.actor_id
                self.save_draft(conn, locked)
                audit.append(conn, MODULE, audit.new_event(locked.case_id, "claim_case", actor,
                                                           {"reporter_id": None}, {"reporter_id": actor.actor_id},
                                                           request_id))
                record.reporter_id = record.draft.reporter_id = actor.actor_id
                return True
            return locked.reporter_id == actor.actor_id

    def _new_code(self, conn: psycopg.Connection) -> str:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            if conn.execute("SELECT 1 FROM cases WHERE case_code = %s", (code,)).fetchone() is None:
                return code


store = CaseStore()

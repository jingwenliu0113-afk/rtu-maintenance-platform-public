"""
案件與報修草稿的存放處。

這一步先存在記憶體（tasks/M1 第 2 步：資料先存在記憶體就好），伺服器重開就會消失；
第 8 步改存共用資料庫，case_id、case_code 寫進 cases 表。
"""

import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from app.modules.intake.draft import IntakeDraft

# 案件代碼用的字：去掉容易看錯的 0/O、1/I/L（docs/01 第 4.1 節：不透明，不能推回 case_id、地點、設備）
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 6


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


class MemoryStore:
    def __init__(self) -> None:
        self._cases: dict[str, CaseRecord] = {}
        self._by_code: dict[str, str] = {}
        self._by_idempotency: dict[tuple[str, str], str] = {}
        # 處理過的 LINE 事件：webhookEventId → 第一次的結果（重送時原樣回傳，docs/01 第 5.5 節）
        self.line_events: dict[str, dict] = {}
        # 回覆已經送到 LINE 的事件。跟上面「處理過、案件已建立」分開記：
        # 回覆送失敗的事件，LINE 重送時要再送一次，但不能再建一次案件
        self.line_replies_sent: set[str] = set()
        # LINE 上的越權、要求內部資料請求（去識別：不存原話、不存 LINE 使用者識別值）。
        # 第 8 步改存共用資料庫時寫進 audit_logs
        self.line_security_events: list[dict[str, str]] = []
        self.lock = threading.RLock()

    def create(self, reporter_id: str | None, idempotency_key: str | None = None,
               line_user_id: str | None = None) -> CaseRecord:
        """建立案件。同一個人用同一個 Idempotency-Key 重送，回傳第一次建立的案件。"""
        with self.lock:
            key = (reporter_id, idempotency_key) if idempotency_key and reporter_id else None
            if key and key in self._by_idempotency:
                return self._cases[self._by_idempotency[key]]
            code = self._new_code()
            record = CaseRecord(case_id=str(uuid4()), intake_id=str(uuid4()), case_code=code,
                                reporter_id=reporter_id, case_state="INTAKE_DRAFT",
                                draft=IntakeDraft(reporter_id=reporter_id),
                                channel="line" if line_user_id else "internal_web", line_user_id=line_user_id)
            self._cases[record.case_id] = record
            self._by_code[code] = record.case_id
            if key:
                self._by_idempotency[key] = record.case_id
            return record

    def get(self, case_id: str) -> CaseRecord | None:
        return self._cases.get(case_id)

    def get_by_code(self, case_code: str) -> CaseRecord | None:
        case_id = self._by_code.get(case_code.strip().upper())
        return self._cases.get(case_id) if case_id else None

    def claim(self, record: CaseRecord, reporter_id: str) -> bool:
        """
        從 LINE 開始、還沒綁定報修者的案件，綁定給第一個打開內部連結的報修者。
        已經是別人的案件不能綁。回傳這個報修者現在能不能用這個案件。
        """
        with self.lock:
            if record.reporter_id is None:
                record.reporter_id = reporter_id
                record.draft.reporter_id = reporter_id
            return record.reporter_id == reporter_id

    def recent(self, reporter_id: str | None = None, limit: int = 20) -> list[CaseRecord]:
        """最近建立的案件，新的在前面。給了 reporter_id 就只列這個人的。"""
        records = [r for r in self._cases.values() if reporter_id is None or r.reporter_id == reporter_id]
        return sorted(records, key=lambda r: r.created_at, reverse=True)[:limit]

    def _new_code(self) -> str:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            if code not in self._by_code:
                return code


store = MemoryStore()

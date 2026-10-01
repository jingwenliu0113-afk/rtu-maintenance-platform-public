"""
案件與報修草稿的存放處。

這一步先存在記憶體（tasks/M1 第 2 步：資料先存在記憶體就好），伺服器重開就會消失；
第 8 步改存共用資料庫，case_id、case_code 寫進 cases 表。
"""

import secrets
import threading
from dataclasses import dataclass
from uuid import uuid4

from app.modules.intake.draft import IntakeDraft

# 案件代碼用的字：去掉容易看錯的 0/O、1/I/L（docs/01 第 4.1 節：不透明，不能推回 case_id、地點、設備）
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 6


@dataclass
class CaseRecord:
    case_id: str
    intake_id: str
    case_code: str
    reporter_id: str
    case_state: str
    draft: IntakeDraft


class MemoryStore:
    def __init__(self) -> None:
        self._cases: dict[str, CaseRecord] = {}
        self._by_code: dict[str, str] = {}
        self._by_idempotency: dict[tuple[str, str], str] = {}
        self.lock = threading.RLock()

    def create(self, reporter_id: str, idempotency_key: str | None = None) -> CaseRecord:
        """建立案件。同一個人用同一個 Idempotency-Key 重送，回傳第一次建立的案件。"""
        with self.lock:
            key = (reporter_id, idempotency_key) if idempotency_key else None
            if key and key in self._by_idempotency:
                return self._cases[self._by_idempotency[key]]
            code = self._new_code()
            record = CaseRecord(case_id=str(uuid4()), intake_id=str(uuid4()), case_code=code,
                                reporter_id=reporter_id, case_state="INTAKE_DRAFT",
                                draft=IntakeDraft(reporter_id=reporter_id))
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

    def _new_code(self) -> str:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            if code not in self._by_code:
                return code


store = MemoryStore()

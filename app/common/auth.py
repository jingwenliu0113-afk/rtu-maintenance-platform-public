"""
共用 Demo 登入（依 06_共同整合契約 第 2、3 節）

- 只能登入下面 DEMO_ACCOUNTS 裡預先建立的帳號；登入後，伺服器用 session 記住「你是誰」。
- 模組要知道「現在是誰在操作」，一律用 current_actor 取得：

      from fastapi import Depends
      from app.common.auth import Actor, current_actor

      def 你的函式(..., actor: Actor = Depends(current_actor)):
          if actor.role != "supervisor":
              raise ApiError(403, "FORBIDDEN", "只有主管可以做這件事", module="你的模組代號")

  不可以相信 request 裡自己填的角色或 actor_id；那些欄位只能拿來顯示、比對。
- system_agent 是系統內部身分，不能登入。模組內部的程式代表 AI 操作時，直接用 SYSTEM_AGENT。
"""

import os
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from app.common.errors import ApiError
from app.common.schemas import SuccessEnvelope

# 角色（docs/06 第 3 節）。system_agent 是系統內部身分，不是可以登入的帳號。
Role = Literal["reporter", "supervisor", "technician", "auditor", "admin", "system_agent"]


class Actor(BaseModel):
    """現在操作的人（或系統）。"""
    actor_id: str
    role: Role
    display_name: str


# 預先建立的 Demo 帳號。只能登入這些，不能自己新增。
DEMO_ACCOUNTS: dict[str, Actor] = {
    actor.actor_id: actor
    for actor in [
        Actor(actor_id="reporter_a", role="reporter", display_name="報修者 A"),
        Actor(actor_id="reporter_b", role="reporter", display_name="報修者 B"),
        Actor(actor_id="supervisor_a", role="supervisor", display_name="主管 A"),
        Actor(actor_id="supervisor_b", role="supervisor", display_name="主管 B"),
        Actor(actor_id="technician_a", role="technician", display_name="技師 A"),
        Actor(actor_id="technician_b", role="technician", display_name="技師 B"),
        Actor(actor_id="auditor", role="auditor", display_name="稽核"),
        Actor(actor_id="admin", role="admin", display_name="Demo 管理"),
    ]
}

# 系統內部身分：AI 產生草稿時用。不在 DEMO_ACCOUNTS 裡，所以不能登入。
SYSTEM_AGENT = Actor(actor_id="system_agent", role="system_agent", display_name="系統 Agent")

SESSION_COOKIE = "rtu_demo_session"


def install_demo_login(app: FastAPI) -> None:
    """讓 app 能用 session 記住登入的人。main.py 建好 app 之後呼叫一次。"""
    # 簽章用的密鑰：可以用環境變數 SESSION_SECRET_KEY 設定；沒設定時每次啟動隨機產生，重開伺服器要重新登入。
    # 密鑰不可以寫在程式裡或上傳 GitHub。
    secret_key = os.environ.get("SESSION_SECRET_KEY") or secrets.token_hex(32)
    app.add_middleware(SessionMiddleware, secret_key=secret_key, session_cookie=SESSION_COOKIE, same_site="lax")


def current_actor(request: Request) -> Actor:
    """取得現在登入的人。沒登入（或 cookie 被竄改）回 401 ErrorEnvelope。"""
    actor = DEMO_ACCOUNTS.get(request.session.get("actor_id", ""))
    if actor is None:
        raise ApiError(401, "UNAUTHORIZED", "請先登入 Demo 帳號")
    return actor


router = APIRouter(prefix="/api/v1", tags=["共用：Demo 登入"])


class LoginRequest(BaseModel):
    """要登入哪一個 Demo 帳號。多送的欄位（例如自己填的 role）會被忽略。"""
    account_id: str


def _session_envelope(actor: Actor) -> SuccessEnvelope:
    return SuccessEnvelope(
        module="common",
        status="success",
        data=actor.model_dump(),
        needs_human_review=False,
        model_version="demo-login-v1",
    )


@router.post("/demo/session", response_model=SuccessEnvelope)
def log_in(body: LoginRequest, request: Request) -> SuccessEnvelope:
    """登入（或換成）一個 Demo 帳號。"""
    actor = DEMO_ACCOUNTS.get(body.account_id)
    if actor is None:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "找不到這個 Demo 帳號")
    request.session["actor_id"] = actor.actor_id
    return _session_envelope(actor)


@router.get("/demo/session", response_model=SuccessEnvelope)
def who_am_i(actor: Actor = Depends(current_actor)) -> SuccessEnvelope:
    """查詢現在登入的是誰。"""
    return _session_envelope(actor)


@router.delete("/demo/session", response_model=SuccessEnvelope)
def log_out(request: Request) -> SuccessEnvelope:
    """登出。"""
    request.session.clear()
    return SuccessEnvelope(
        module="common",
        status="success",
        data={"logged_in": False},
        needs_human_review=False,
        model_version="demo-login-v1",
    )

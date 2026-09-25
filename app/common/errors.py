"""
共用錯誤處理（依 06_共同整合契約 第 5.3 節）

所有錯誤一律回 ErrorEnvelope，不管是誰出的錯：
- 模組自己要回錯誤時：raise ApiError(...)
- 缺欄位、型別不對：自動轉成 400（FastAPI 預設是 422，不符合 docs/06）
- 找不到網址、方法不對：保留原本的狀態碼
- 程式出了沒預料到的錯：500，不會把 stack trace 回給使用者

錯誤訊息不可以包含 stack trace、檔案路徑、token 或使用者送來的原始內容。
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.common.schemas import ErrorDetail, ErrorEnvelope, ModuleName


class ApiError(Exception):
    """
    模組要回錯誤時用這個，會自動包成 ErrorEnvelope。例如：

        raise ApiError(404, "CASE_NOT_FOUND", "找不到這個案件", module="rtu_fault_analysis")
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        module: ModuleName = "common",
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.module = module
        self.retryable = retryable
        self.details = details or {}


# 框架層錯誤的代碼與給使用者看的訊息（docs/06 第 5.3 節的狀態碼表）
_HTTP_ERRORS = {
    400: ("INVALID_REQUEST", "輸入格式錯誤或缺少必要欄位"),
    401: ("UNAUTHORIZED", "請先登入"),
    403: ("FORBIDDEN", "沒有權限執行這個操作"),
    404: ("NOT_FOUND", "找不到這個網址或資料"),
    405: ("METHOD_NOT_ALLOWED", "這個網址不支援這種操作"),
    409: ("CONFLICT", "狀態衝突或重複的請求"),
    422: ("UNPROCESSABLE", "格式正確但無法處理"),
    500: ("INTERNAL_ERROR", "系統發生錯誤，請稍後再試"),
    503: ("SERVICE_UNAVAILABLE", "服務暫時無法使用，請稍後再試"),
}


def _error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    *,
    module: ModuleName = "common",
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(
        case_id=request.path_params.get("case_id"),
        module=module,
        error=ErrorDetail(code=code, message=message, details=details or {}, retryable=retryable),
    )
    return JSONResponse(status_code=status_code, content=envelope.model_dump(mode="json"))


def register_error_handlers(app: FastAPI) -> None:
    """把所有錯誤都接成 ErrorEnvelope。main.py 建好 app 之後呼叫一次。"""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(
            request, exc.status_code, exc.code, exc.message,
            module=exc.module, retryable=exc.retryable, details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # 只回報「哪個欄位、什麼問題」，不回傳使用者送來的原始值
        fields = [
            {"field": ".".join(str(part) for part in error.get("loc", ())), "problem": error.get("type", "invalid")}
            for error in exc.errors()
        ]
        code, message = _HTTP_ERRORS[400]
        return _error_response(request, 400, code, message, details={"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = _HTTP_ERRORS.get(exc.status_code, (f"HTTP_{exc.status_code}", "請求無法完成"))
        return _error_response(request, exc.status_code, code, message, retryable=exc.status_code == 503)

    @app.exception_handler(Exception)
    async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        code, message = _HTTP_ERRORS[500]
        return _error_response(request, 500, code, message, retryable=True)

"""
接真的 LINE 時，給 tunnel 指的「只放行 webhook」閘道（tasks/M1 第 5 步）。

LINE 的 webhook 一定要是公開的 https 網址。tunnel 如果直接指到主程式，整個網站（內部報修頁、
不用密碼就能切換帳號的 Demo 登入、API 文件）外面都連得到。這支只開在這台電腦（127.0.0.1），
只把 POST /api/v1/integrations/line/webhook 原封不動（原始內容、簽章）轉給這台電腦的主程式，其他網址一律 404。

    python -m app.modules.intake.line_gateway                          主程式在 8000，閘道開在 8090
    python -m app.modules.intake.line_gateway --app-port 8000 --port 8090
    cloudflared tunnel --url http://127.0.0.1:8090                     tunnel 指到閘道，不要指到 8000

簽章照樣由主程式驗（.env 的 LINE_CHANNEL_SECRET），閘道不碰密鑰。
"""

import argparse
import urllib.error
import urllib.request
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

HOST = "127.0.0.1"
PORT = 8090
APP_PORT = 8000
WEBHOOK_PATH = "/api/v1/integrations/line/webhook"
MAX_BODY_BYTES = 1_000_000          # LINE 的 webhook 遠小於這個
FORWARD_HEADERS = ("content-type", "x-line-signature")
TIMEOUT_SECONDS = 10

Forward = Callable[[str, bytes, dict[str, str]], tuple[int, bytes, str | None]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(newurl, code, "不允許轉址", headers, fp)


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _forward(url: str, body: bytes, headers: dict[str, str]) -> tuple[int, bytes, str | None]:
    """轉給這台電腦的主程式，回 (狀態碼, 內容, Content-Type)。連不上丟 OSError。"""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read(), response.headers.get("content-type")
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers.get("content-type") if error.headers else None


def create_app(app_port: int = APP_PORT, forward: Forward | None = None) -> FastAPI:
    target = f"http://{HOST}:{app_port}{WEBHOOK_PATH}"
    send = forward or _forward
    app = FastAPI(title="M1 LINE webhook 閘道", docs_url=None, redoc_url=None, openapi_url=None)

    @app.post(WEBHOOK_PATH)
    async def webhook(request: Request) -> Response:
        if int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
            return Response(status_code=413)
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return Response(status_code=413)
        headers = {name: value for name in FORWARD_HEADERS if (value := request.headers.get(name))}
        try:
            status, content, content_type = await run_in_threadpool(send, target, body, headers)
        except OSError:
            return Response(status_code=502)
        return Response(content=content, status_code=status, media_type=content_type)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
    def everything_else(path: str) -> Response:
        return Response(status_code=404)

    return app


def main() -> int:
    parser = argparse.ArgumentParser(description="只放行 LINE webhook 的閘道（給 tunnel 指的）")
    parser.add_argument("--port", type=int, default=PORT, help="閘道的埠，tunnel 指到這裡")
    parser.add_argument("--app-port", type=int, default=APP_PORT, help="主程式的埠")
    args = parser.parse_args()
    import uvicorn

    print(f"閘道：http://{HOST}:{args.port}{WEBHOOK_PATH} → 主程式 http://{HOST}:{args.app_port}（其他網址一律 404）")
    print(f"tunnel 請指到 http://{HOST}:{args.port}，不要指到 {args.app_port}；按 Ctrl+C 結束")
    uvicorn.run(create_app(args.app_port), host=HOST, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

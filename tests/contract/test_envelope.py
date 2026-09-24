"""
契約測試｜共同回應格式

檢查所有模組的 API 是否遵守 docs/06_共同整合契約.md 第 5 節的規定。

這支測試不需要各模組自己維護——只要你把 router 掛上 app，
它就會自動被檢查。測試失敗代表你的 API 不符合共同契約。

在本機執行：
    pytest -v
"""

import warnings

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.common.schemas import ErrorEnvelope, SuccessEnvelope
from app.main import app

client = TestClient(app)

# 允許的回應格式。不要在這裡新增自訂格式；
# 各模組自己的欄位放在 SuccessEnvelope 的 data 裡面。
ALLOWED_ENVELOPES = (SuccessEnvelope, ErrorEnvelope)
ALLOWED_ENVELOPE_NAMES = {m.__name__ for m in ALLOWED_ENVELOPES}


def _collect(routes, seen=None):
    """
    遞迴取出所有 APIRoute。

    FastAPI 0.140 之後，用 include_router 掛進來的路由不會直接出現在
    app.routes，而是被包成 _IncludedRouter，所以必須往下挖一層。
    這個函式對新舊版本都適用。
    """
    seen = seen if seen is not None else set()
    for route in routes:
        if id(route) in seen:
            continue
        seen.add(id(route))

        if isinstance(route, APIRoute):
            yield route
            continue

        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _collect(getattr(inner, "routes", []), seen)
            continue

        sub = getattr(route, "routes", None)
        if sub:
            yield from _collect(sub, seen)


def api_routes() -> list[APIRoute]:
    """所有掛在 /api 底下的路由。"""
    return [r for r in _collect(app.routes) if r.path.startswith("/api")]


def route_id(route: APIRoute) -> str:
    methods = sorted((route.methods or set()) - {"HEAD", "OPTIONS"})
    return f"{methods[0] if methods else '?'} {route.path}"


def openapi_json_operations():
    """從 OpenAPI 規格取出 (method, path, 成功回應的 schema)。"""
    spec = app.openapi()
    for path, operations in spec.get("paths", {}).items():
        for method, operation in operations.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            responses = operation.get("responses", {})
            success = next(
                (responses[code] for code in ("200", "201") if code in responses),
                None,
            )
            schema = {}
            if success:
                schema = (
                    success.get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                )
            yield method.upper(), path, schema


# --------------------------------------------------------------------------
# 1. 路由層檢查：看每個 API 是怎麼宣告的
# --------------------------------------------------------------------------

def test_at_least_one_api_route_exists():
    """app 上至少要掛著一個 /api 路由。"""
    assert api_routes(), "找不到任何 /api 路由，是不是忘了在 main.py include_router？"


def test_route_walk_matches_openapi():
    """
    保險絲：確認遞迴走訪抓到的路由數量，跟 OpenAPI 上的一致。

    如果這條失敗，代表 FastAPI 又改了內部結構、_collect() 漏抓了路由，
    底下那些逐條檢查會變成假的通過。請先修 _collect()。
    """
    walked = {(m, r.path) for r in api_routes() for m in (r.methods or set())
              if m not in {"HEAD", "OPTIONS"}}
    documented = {(m, p) for m, p, _ in openapi_json_operations() if p.startswith("/api")}
    missing = documented - walked
    assert not missing, (
        f"這些路由出現在 OpenAPI 但沒被測試掃到：{sorted(missing)}\n"
        f"tests/contract/test_envelope.py 的 _collect() 需要更新。"
    )


@pytest.mark.parametrize("route", api_routes(), ids=route_id)
def test_route_uses_api_v1_prefix(route: APIRoute):
    """所有 API 一律掛在 /api/v1 底下。"""
    assert route.path.startswith("/api/v1/"), (
        f"`{route.path}` 的網址前綴不是 /api/v1。\n"
        f'請在 APIRouter 加上 prefix="/api/v1"。'
    )


@pytest.mark.parametrize("route", api_routes(), ids=route_id)
def test_route_declares_shared_envelope(route: APIRoute):
    """所有 API 一律用共同回應格式，不可以自己發明。"""
    model = route.response_model

    assert model is not None, (
        f"`{route.path}` 沒有指定 response_model。\n"
        f'請改成：@router.post("...", response_model=SuccessEnvelope)'
    )

    assert isinstance(model, type) and issubclass(model, ALLOWED_ENVELOPES), (
        f"`{route.path}` 用了自訂的回應格式 `{getattr(model, '__name__', model)}`。\n"
        f"只能用 app/common/schemas.py 裡的 SuccessEnvelope 或 ErrorEnvelope，\n"
        f"你自己的欄位請放在 SuccessEnvelope 的 data 裡面。"
    )


# --------------------------------------------------------------------------
# 2. OpenAPI 層檢查：就算上面的走訪失效，這層仍然擋得住
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "method,path,schema",
    [t for t in openapi_json_operations() if t[1].startswith("/api")],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_openapi_success_response_uses_shared_envelope(method, path, schema):
    """OpenAPI 上的成功回應必須指向 SuccessEnvelope 或 ErrorEnvelope。"""
    ref = schema.get("$ref", "")
    name = ref.rsplit("/", 1)[-1] if ref else ""
    assert name in ALLOWED_ENVELOPE_NAMES, (
        f"{method} {path} 的成功回應是 `{name or schema or '(未指定)'}`，"
        f"不是共同回應格式。\n"
        f"請加上 response_model=SuccessEnvelope。"
    )


# --------------------------------------------------------------------------
# 3. 實際呼叫：確認回傳的內容真的符合格式
# --------------------------------------------------------------------------

def test_health_returns_valid_envelope():
    """共用的健康檢查端點要能回傳合法的 SuccessEnvelope。"""
    response = client.get("/api/v1/health")
    assert response.status_code == 200, f"health 回了 {response.status_code}"

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.module == "common"
    assert envelope.model_version, "model_version 不可以空白，規則 baseline 也要填"


def test_mock_fault_analysis_returns_valid_envelope():
    """M3 範例端點：確認範本本身是合格的，組員照抄才不會錯。"""
    case_id = "11111111-1111-4111-8111-111111111111"
    response = client.post(f"/api/v1/cases/{case_id}/fault-analyses")
    assert response.status_code == 200, f"回了 {response.status_code}：{response.text}"

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == case_id, "回傳的 case_id 必須等於網址裡的 case_id"
    assert envelope.module == "rtu_fault_analysis"
    assert envelope.confidence is None or 0.0 <= envelope.confidence <= 1.0, (
        "confidence 必須介於 0 到 1 之間，不適用時請填 None"
    )


# --------------------------------------------------------------------------
# 4. 必備端點：模組接上 main.py 後就要到齊；還沒接上的只提醒
# --------------------------------------------------------------------------

# docs/06_共同整合契約.md 第 5.1 節「跨模組最小端點」。
# 路徑參數名稱（{case_id} 等）也是契約的一部分，要一字不差。
REQUIRED_ENDPOINTS = {
    "M1 報修受理": [
        ("POST", "/api/v1/cases"),
        ("POST", "/api/v1/cases/{case_id}/intake/messages"),
        ("POST", "/api/v1/cases/{case_id}/intake/submit"),
    ],
    "M2 影像 OCR": [
        ("POST", "/api/v1/cases/{case_id}/evidence/images"),
        ("POST", "/api/v1/evidence/{evidence_id}/ocr"),
        ("PATCH", "/api/v1/evidence/{evidence_id}/review"),
    ],
    "M3 故障分析": [
        ("POST", "/api/v1/cases/{case_id}/fault-analyses"),
    ],
    "M4 維修知識": [
        ("POST", "/api/v1/cases/{case_id}/knowledge-queries"),
    ],
    "M5 工單": [
        ("POST", "/api/v1/cases/{case_id}/decision-suggestions"),
        ("POST", "/api/v1/cases/{case_id}/work-order-drafts"),
        ("PATCH", "/api/v1/work-orders/{work_order_id}/draft"),
        ("POST", "/api/v1/work-orders/{work_order_id}/actions"),
    ],
    "共用（組長）": [
        ("GET", "/api/v1/cases/{case_id}"),
        ("GET", "/api/v1/health"),
    ],
}

# 各模組的程式放在哪個資料夾，用來判斷「這個模組接上 main.py 了沒」。
# 「共用（組長）」不屬於任何模組資料夾，一律只提醒、不擋。
MODULE_PACKAGES = {
    "M1 報修受理": "app.modules.intake",
    "M2 影像 OCR": "app.modules.evidence_ocr",
    "M3 故障分析": "app.modules.fault_analysis",
    "M4 維修知識": "app.modules.knowledge",
    "M5 工單": "app.modules.work_order",
}


def mounted_modules() -> set[str]:
    """已經接上 main.py 的模組：至少有一條 API 的程式來自該模組的資料夾。"""
    sources = {route.endpoint.__module__ for route in api_routes()}
    return {
        owner
        for owner, package in MODULE_PACKAGES.items()
        if any(source == package or source.startswith(package + ".") for source in sources)
    }


def missing_required_endpoints() -> dict[str, list[str]]:
    """各模組還沒建立的必備端點；全部都在就回傳空字典。"""
    existing = {(method, route.path) for route in api_routes() for method in (route.methods or set())}
    missing = {}
    for owner, endpoints in REQUIRED_ENDPOINTS.items():
        gaps = [f"{method} {path}" for method, path in endpoints if (method, path) not in existing]
        if gaps:
            missing[owner] = gaps
    return missing


def format_missing(missing: dict[str, list[str]]) -> str:
    total = sum(len(gaps) for gaps in missing.values())
    lines = [f"【必備端點】還缺 {total} 條（docs/06 第 5.1 節）："]
    for owner, gaps in missing.items():
        lines.append(f"  {owner}：")
        lines.extend(f"    - {gap}" for gap in gaps)
    return "\n".join(lines)


@pytest.mark.parametrize(
    "owner",
    list(REQUIRED_ENDPOINTS),
    ids=lambda owner: owner.split()[0] if owner.startswith("M") else "shared",
)
def test_required_endpoints(owner: str):
    """
    每個模組各自檢查，不會連坐：
    - 模組已接上 main.py → 它自己的必備端點要全部到齊，缺了就失敗
    - 還沒接上，或屬於共用 → 只提醒、不擋
    """
    gaps = missing_required_endpoints().get(owner)
    if not gaps:
        return

    message = format_missing({owner: gaps})
    if owner in mounted_modules():
        pytest.fail(message + "\n這個模組已經接上 main.py，缺的端點要補齊。")
    warnings.warn(message + "\n還沒接上，只提醒不擋。先做只回假資料的版本即可。", UserWarning)


def print_github_annotation() -> None:
    """給 GitHub Actions 用：還沒接上的模組缺哪些端點，印成黃色提醒顯示在執行頁面上方。"""
    mounted = mounted_modules()
    pending = {owner: gaps for owner, gaps in missing_required_endpoints().items() if owner not in mounted}
    if not pending:
        return
    total = sum(len(gaps) for gaps in pending.values())
    body = format_missing(pending).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::warning title=必備端點提醒：還缺 {total} 條::{body}")

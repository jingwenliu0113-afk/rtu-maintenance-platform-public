"""
契約測試｜共同回應格式

檢查所有模組的 API 是否遵守 docs/06_共同整合契約.md 第 5 節的規定。

這支測試不需要各模組自己維護——只要你把 router 掛上 app，
它就會自動被檢查。測試失敗代表你的 API 不符合共同契約。

在本機執行：
    pytest -v
"""

import importlib
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import app as app_package
from app.common import db
from app.common.errors import ApiError, register_error_handlers
from app.common.schemas import ErrorEnvelope, Evidence, SuccessEnvelope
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
    """已經接上 main.py、掛在 /api 底下的路由。"""
    return [r for r in _collect(app.routes) if r.path.startswith("/api")]


MODULES_DIR = Path(app_package.__file__).parent / "modules"


def module_router_files() -> list[Path]:
    """每個模組資料夾裡的 router.py（不管有沒有接上 main.py）。"""
    return sorted(MODULES_DIR.glob("*/router.py"))


def module_routers() -> list[APIRouter]:
    """載入每個模組的 router。載入失敗的先略過，test_module_router_imports 會報出來。"""
    routers = []
    for path in module_router_files():
        try:
            module = importlib.import_module(f"app.modules.{path.parent.name}.router")
        except Exception:
            continue
        if isinstance(getattr(module, "router", None), APIRouter):
            routers.append(module.router)
    return routers


def all_api_routes() -> list[APIRoute]:
    """
    格式檢查用的路由清單：已接上的 API＋各模組 router.py 裡的全部路由。

    組員不能改 main.py，所以他的 router 在組長接上之前，只有這裡掃得到。
    router.py 裡的路由一律視為 API（頁面請寫在 pages.py），不管網址長怎樣都要檢查。
    """
    candidates = [*api_routes(), *(r for router in module_routers() for r in _collect(router.routes))]
    seen, routes = set(), []
    for route in candidates:
        key = (tuple(sorted(route.methods or ())), route.path)
        if key not in seen:
            seen.add(key)
            routes.append(route)
    return routes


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


@pytest.mark.parametrize("path", module_router_files(), ids=lambda path: path.parent.name)
def test_module_router_imports(path: Path):
    """每個模組的 router.py 都要能正常載入，而且裡面要有 router = APIRouter(...)。"""
    module = importlib.import_module(f"app.modules.{path.parent.name}.router")
    assert isinstance(getattr(module, "router", None), APIRouter), (
        f"{path.relative_to(MODULES_DIR.parent.parent)} 裡找不到 router = APIRouter(...)。"
    )


@pytest.mark.parametrize("route", all_api_routes(), ids=route_id)
def test_route_uses_api_v1_prefix(route: APIRoute):
    """所有 API 一律掛在 /api/v1 底下。"""
    assert route.path.startswith("/api/v1/"), (
        f"`{route.path}` 的網址前綴不是 /api/v1。\n"
        f'請在 APIRouter 加上 prefix="/api/v1"。'
    )


@pytest.mark.parametrize("route", all_api_routes(), ids=route_id)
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


CASE_ID = "11111111-1111-4111-8111-111111111111"

def _m3_window(rows: int = 120) -> dict:
    """docs/03 第 4.2 節的 canonical 欄位，每分鐘一筆、共 2 小時；M3 真實版本不會因為「時窗太短」拒答。"""
    start = datetime(2026, 9, 21, 9, 0, tzinfo=timezone(timedelta(hours=8)))
    return {
        "telemetry_dataset_id": "lbnl-rtu-experimental-v1",
        "telemetry_window_id": "exp_case_001_window_01",
        "observations": [
            {
                "timestamp": (start + timedelta(minutes=i)).isoformat(),
                "outdoor_air_temp_c": 30.2 + 0.01 * i,
                "return_air_temp_c": 25.1,
                "mixed_air_temp_c": 27.4 + 0.005 * i,
                "supply_air_temp_c": 15.8 + 0.01 * (i % 5),
                "oa_damper_command_pct": 42.0,
                "fan_status": 1,
                "cooling_call": 1,
                "economizer_enabled": 1,
            }
            for i in range(rows)
        ],
        "source_evidence_ids": [],
    }


def _as_supervisor() -> TestClient:
    """M3 執行分析只限主管（docs/06 第 3 節的寫入要登入）。假資料版不看登入，一樣會過。"""
    browser = TestClient(app)
    assert browser.post("/api/v1/demo/session", json={"account_id": "supervisor_a"}).status_code == 200
    return browser


def test_mock_fault_analysis_returns_valid_envelope(use_test_database):
    """M3 端點：假資料版和真實版都要回合格的 SuccessEnvelope，evidence 裡模組自己加的欄位不能被丟掉。"""
    case_id = str(uuid4())
    with db.connect() as conn:  # 真實版本會檢查案件存在（fault_analyses.case_id 參照 cases）
        conn.execute("INSERT INTO cases (case_id, state) VALUES (%s, 'PENDING_ANALYSIS')", (case_id,))
    response = _as_supervisor().post(f"/api/v1/cases/{case_id}/fault-analyses", json=_m3_window())
    assert response.status_code == 201, (
        f"建立型的 POST 成功要回 201 Created（docs/03 第 4.2 節），實際回了 {response.status_code}：{response.text}"
    )

    envelope = SuccessEnvelope.model_validate(response.json())
    assert envelope.case_id == case_id, "回傳的 case_id 必須等於網址裡的 case_id"
    assert envelope.module == "rtu_fault_analysis"
    assert envelope.confidence is None or 0.0 <= envelope.confidence <= 1.0, (
        "confidence 必須介於 0 到 1 之間，不適用時請填 None"
    )
    assert envelope.model_version, "model_version 不可以空白，規則版也要填"

    evidence = response.json()["evidence"]
    assert evidence, "至少要有一項可以追溯的證據"
    for item in evidence:
        assert item["type"] and item["id"]
        if item["type"] == "model_feature":
            # evidence 裡模組自己加的欄位（feature）要原樣出現在回應裡，不能被丟掉
            assert item.get("feature"), "model_feature 的 feature 欄位被丟掉了"


# --------------------------------------------------------------------------
# 3b. 錯誤一律回 ErrorEnvelope（docs/06 第 5.3 節）
# --------------------------------------------------------------------------

def test_evidence_keeps_module_specific_fields():
    """evidence 除了 type、id，模組可以加自己的欄位（例如 M4 的引用資訊），不可以被悄悄丟掉。"""
    evidence = Evidence(
        type="document_chunk", id="trane-doc-001-p42-c03",
        citation_id="C1", document_id="trane-doc-001", page=42,
        section="Outdoor Air Damper Inspection", chunk_id="trane-doc-001-p42-c03", excerpt="...",
    )
    dumped = SuccessEnvelope(module="common", evidence=[evidence], model_version="t").model_dump(mode="json")
    for field in ("citation_id", "document_id", "page", "section", "chunk_id", "excerpt"):
        assert field in dumped["evidence"][0], f"evidence 的 {field} 被丟掉了"


def test_missing_required_field_returns_error_envelope_400():
    """缺必填欄位要回 400 ErrorEnvelope（FastAPI 預設的 422 不符合 docs/06）。先登入主管，才會檢查到欄位。"""
    secret = "不應該出現在錯誤回應裡的使用者輸入"
    response = _as_supervisor().post(f"/api/v1/cases/{CASE_ID}/fault-analyses", json={"note": secret})
    assert response.status_code == 400, f"缺欄位應回 400，實際 {response.status_code}：{response.text}"

    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.case_id == CASE_ID
    assert envelope.error.code == "INVALID_REQUEST"
    fields = {item["field"] for item in envelope.error.details["fields"]}
    assert "body.telemetry_dataset_id" in fields, f"應指出缺哪個欄位，實際：{fields}"
    assert secret not in response.text, "錯誤回應不可以回傳使用者送來的原始內容"


def test_unknown_api_route_returns_error_envelope_404():
    """找不到的網址也要回 ErrorEnvelope，不是 FastAPI 預設的 {"detail": ...}。"""
    response = client.get("/api/v1/this-route-does-not-exist")
    assert response.status_code == 404
    envelope = ErrorEnvelope.model_validate(response.json())
    assert envelope.error.code == "NOT_FOUND"


def test_api_error_and_unexpected_error_use_error_envelope():
    """模組 raise ApiError、或程式出了沒預料的錯，都要回 ErrorEnvelope，且不洩漏內部細節。"""
    demo = FastAPI()
    register_error_handlers(demo)

    @demo.get("/api/v1/cases/{case_id}/raise-api-error")
    def raise_api_error(case_id: str):
        raise ApiError(409, "INVALID_TRANSITION", "目前狀態不能執行這個動作", module="work_order_decision")

    @demo.get("/api/v1/boom")
    def boom():
        raise RuntimeError("/Users/someone/secret/path token=abc123")

    demo_client = TestClient(demo, raise_server_exceptions=False)

    response = demo_client.get(f"/api/v1/cases/{CASE_ID}/raise-api-error")
    assert response.status_code == 409
    envelope = ErrorEnvelope.model_validate(response.json())
    assert (envelope.module, envelope.error.code, envelope.case_id) == ("work_order_decision", "INVALID_TRANSITION", CASE_ID)

    response = demo_client.get("/api/v1/boom")
    assert response.status_code == 500
    assert ErrorEnvelope.model_validate(response.json()).error.code == "INTERNAL_ERROR"
    assert "token" not in response.text and "/Users/" not in response.text, "500 錯誤不可以洩漏路徑或 token"


def test_demo_page_is_html_and_not_in_api_docs():
    """頁面（pages.py）回 HTML、網址不在 /api 底下，也不出現在 API 文件裡。"""
    response = client.get("/demo/fault-analysis")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "/demo/fault-analysis" not in app.openapi()["paths"]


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
        ("POST", "/api/v1/demo/session"),
        ("GET", "/api/v1/demo/session"),
        ("DELETE", "/api/v1/demo/session"),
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

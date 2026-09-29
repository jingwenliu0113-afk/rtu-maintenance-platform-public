"""
API 規格檔｜測試（docs/06 第 5.1 節：OpenAPI 檔是介面的唯一真相；docs/08 G1：OpenAPI 固定 /api/v1、共同 envelope、錯誤格式與五模組 endpoint）

- docs/openapi.json 跟主程式現在的 API 一致：網址或格式改了，要執行 python -m app.common.openapi 更新（要組長核准）
- 五個模組契約裡的網址都在規格檔裡；還沒做好的標成 planned，寫是哪個模組、契約第幾節
- 主程式上的網址都是契約裡有的（要新增網址先跟組長說）
- 建立新資源回 201，其他回 200（docs/06 第 5.2 節）；錯誤一律 ErrorEnvelope，格式錯誤回 400（不是 FastAPI 預設的 422）

不需要資料庫。
    pytest tests/contract/test_openapi_file.py -q
"""

import json
from pathlib import Path

from app.common import openapi
from app.main import app

ROOT = Path(__file__).resolve().parents[2]
SPEC_FILE = ROOT / "docs" / "openapi.json"
ERROR_REF = "#/components/schemas/ErrorEnvelope"
SUCCESS_REF = "#/components/schemas/SuccessEnvelope"


def spec():
    return json.loads(SPEC_FILE.read_text(encoding="utf-8"))


def operations(document):
    for path, methods in document["paths"].items():
        for method, operation in methods.items():
            yield method, path, operation


def mounted():
    return {(method, path) for path, methods in app.openapi()["paths"].items() for method in methods
            if path.startswith("/api/")}


def test_file_matches_the_app():
    """規格檔跟主程式一致。不一致代表 API 改了但規格檔沒更新。"""
    assert SPEC_FILE.read_text(encoding="utf-8") == openapi.render(openapi.build()), (
        "API 的網址或格式改了：執行 python -m app.common.openapi 更新 docs/openapi.json，"
        "一起提交，並在 PR 說明寫你改了什麼（要組長核准，docs/06 第 5.1 節）")


def test_every_contract_endpoint_is_in_the_file():
    """五個模組和共用的契約網址都在規格檔裡。"""
    paths = spec()["paths"]
    missing = [f"{method.upper()} {path}" for method, path, *_ in openapi.CONTRACT if method not in paths.get(path, {})]
    assert not missing, f"規格檔少了：{missing}"
    assert {entry[2] for entry in openapi.CONTRACT} == {"共用", "M1", "M2", "M3", "M4", "M5"}


def test_mounted_endpoints_are_all_in_the_contract():
    """主程式上的網址都是契約裡有的；要新增網址先跟組長說（改契約、規格檔、契約測試）。"""
    extra = sorted(mounted() - {(method, path) for method, path, *_ in openapi.CONTRACT})
    assert not extra, f"這些網址契約裡沒有：{extra}"


def test_planned_endpoints_say_who_and_where():
    """還沒做好的網址標成 planned，寫是哪個模組、契約第幾節；做好的不標。"""
    paths, done = spec()["paths"], mounted()
    for method, path, owner, _, _, source in openapi.CONTRACT:
        operation = paths[path][method]
        if (method, path) in done:
            assert "x-status" not in operation, (method, path)
        else:
            assert (operation["x-status"], operation["x-contract"], operation["tags"]) == ("planned", source, [owner])


def test_success_codes_follow_the_contract():
    """成功回應碼照契約：建立新資源 201，其他 200；成功一律 SuccessEnvelope。"""
    paths = spec()["paths"]
    for method, path, _, code, _, _ in openapi.CONTRACT:
        responses = paths[path][method]["responses"]
        assert [status for status in responses if status.startswith("2")] == [str(code)], (method, path)
        assert responses[str(code)]["content"]["application/json"]["schema"]["$ref"] == SUCCESS_REF, (method, path)


def test_errors_use_the_error_envelope():
    """每個網址都寫了錯誤格式 ErrorEnvelope；格式錯誤是 400，不是 422。"""
    document = spec()
    assert "ErrorEnvelope" in document["components"]["schemas"]
    for method, path, operation in operations(document):
        responses = operation["responses"]
        assert "422" not in responses, (method, path)
        assert responses["default"]["content"]["application/json"]["schema"]["$ref"] == ERROR_REF, (method, path)
        if "requestBody" in operation or operation.get("parameters"):
            assert responses["400"]["content"]["application/json"]["schema"]["$ref"] == ERROR_REF, (method, path)

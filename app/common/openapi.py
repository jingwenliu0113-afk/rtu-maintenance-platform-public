"""
API 規格檔 docs/openapi.json（docs/06 第 5.1 節：request／response schema 以 repo 中的 OpenAPI 檔案為準；共用，組長）

內容＝主程式現在的 API（FastAPI 自動產生）＋契約裡還沒做好的網址（標成 x-status: planned，寫是哪個模組、契約第幾節）。
另外照共同契約調整兩件事：每個網址都寫上錯誤格式 ErrorEnvelope；格式錯誤是 400（FastAPI 預設寫 422，docs/06 第 5.3 節）。

API 的網址或格式改了，要重新產生、一起提交，並在 PR 說明寫改了什麼（要組長核准）：

    python -m app.common.openapi

網站上的 /docs 只顯示已經做好的網址；契約的全貌看這個檔案。
"""

import copy
import json
import re
from pathlib import Path
from typing import Any

from app.common.schemas import ErrorEnvelope

ROOT = Path(__file__).resolve().parents[2]
SPEC_FILE = ROOT / "docs" / "openapi.json"
ERROR_REF = {"$ref": "#/components/schemas/ErrorEnvelope"}
SUCCESS_REF = {"$ref": "#/components/schemas/SuccessEnvelope"}

# 契約規定的網址：(方法, 路徑, 模組, 成功回應碼, 做什麼, 契約出處)
# 成功回應碼照 docs/06 第 5.2 節：建立新資源 201，對既有資源的動作與查詢 200。
CONTRACT: list[tuple[str, str, str, int, str, str]] = [
    ("get", "/api/v1/health", "共用", 200, "服務、資料庫、模型與資產的健康狀態", "docs/06 第 5.1 節"),
    ("post", "/api/v1/demo/session", "共用", 200, "登入（或換成）Demo 帳號", "docs/06 第 5.1 節"),
    ("get", "/api/v1/demo/session", "共用", 200, "查詢目前登入的 Demo 帳號", "docs/06 第 5.1 節"),
    ("delete", "/api/v1/demo/session", "共用", 200, "登出", "docs/06 第 5.1 節"),
    ("get", "/api/v1/cases/{case_id}", "共用", 200, "整合案件視圖", "docs/06 第 5.1 節"),
    ("post", "/api/v1/cases", "M1", 201, "建立案件：產生 case_id、intake_id 與不透明的 case_code", "docs/01 第 5.1 節"),
    ("post", "/api/v1/cases/{case_id}/intake/messages", "M1", 200, "接收新訊息，抽取欄位並回傳下一個必要追問", "docs/01 第 5.1 節"),
    ("get", "/api/v1/cases/{case_id}/intake", "M1", 200, "取得目前的報修草稿、來源證據、缺漏與警示", "docs/01 第 5.1 節"),
    ("patch", "/api/v1/cases/{case_id}/intake", "M1", 200, "儲存人工修正，留下修改稽核紀錄", "docs/01 第 5.1 節"),
    ("post", "/api/v1/cases/{case_id}/intake/submit", "M1", 200, "驗證必要欄位，向共用狀態機提出進入分析", "docs/01 第 5.1 節"),
    ("post", "/api/v1/integrations/line/webhook", "M1", 200, "真實 LINE webhook：驗證簽章、事件去重，只處理非敏感命令",
     "docs/01 第 5.1 節"),
    ("post", "/api/v1/integrations/line-simulator/events", "M1", 200, "本機 LINE 模擬事件：跟真實 webhook 走同一套處理",
     "docs/01 第 5.1 節"),
    ("post", "/api/v1/integrations/line/notifications/dispatch", "M1", 200,
     "把 notifications 裡待送的狀態通知經 M1 的 LINE 送出，記錄送達結果", "docs/01 第 5.1 節"),
    ("post", "/api/v1/cases/{case_id}/evidence/images", "M2", 201, "上傳圖片、驗證檔案、計算雜湊並建立 evidence_id",
     "docs/02 第 5.1 節"),
    ("post", "/api/v1/evidence/{evidence_id}/ocr", "M2", 200, "品質檢查、畫面校正、OCR 與結構化解析", "docs/02 第 5.1 節"),
    ("get", "/api/v1/evidence/{evidence_id}", "M2", 200, "取得原圖中繼資料、OCR 結果、信心與覆核狀態", "docs/02 第 5.1 節"),
    ("patch", "/api/v1/evidence/{evidence_id}/review", "M2", 200, "人工確認、修正、駁回或要求重拍", "docs/02 第 5.1 節"),
    ("get", "/api/v1/cases/{case_id}/evidence", "M2", 200, "列出案件的證據", "docs/02 第 5.1 節"),
    ("post", "/api/v1/cases/{case_id}/fault-analyses", "M3", 201, "判斷 RTU 狀態與三類故障", "docs/03 第 4.2 節"),
    ("post", "/api/v1/cases/{case_id}/fault-analyses/from-telemetry", "M3", 201,
     "依報修的設備和事發時間抓匯入的感測資料分析；找不到資料時留下 unknown 紀錄", "組長 2026-11 M3 計畫第 2、3 項"),
    ("post", "/api/v1/telemetry-readings/import", "M3", 201, "匯入一台設備的感測資料 CSV", "組長 2026-11 M3 計畫第 2 項"),
    ("get", "/api/v1/cases/{case_id}/fault-analyses/latest", "M3", 200, "取得案件最新的故障分析", "docs/03 第 4.3 節"),
    ("get", "/api/v1/fault-analyses/{fault_analysis_id}", "M3", 200, "取得一筆故障分析", "docs/03 第 4.3 節"),
    ("post", "/api/v1/fault-analyses/{fault_analysis_id}/reviews", "M3", 200, "主管人工覆核（保留原本的模型判斷）",
     "docs/03 第 4.3 節"),
    ("post", "/api/v1/cases/{case_id}/knowledge-queries", "M4", 201, "檢索、引用與拒答", "docs/04 第 4.2 節"),
    ("get", "/api/v1/knowledge-answers/{knowledge_answer_id}", "M4", 200, "取得一筆回答", "docs/04 第 4.3 節"),
    ("get", "/api/v1/knowledge/documents/{document_id}/chunks/{chunk_id}", "M4", 200, "開啟原文段落", "docs/04 第 4.3 節"),
    ("post", "/api/v1/knowledge/reindex", "M4", 201, "重建索引（只限管理角色）", "docs/04 第 4.3 節"),
    ("post", "/api/v1/cases/{case_id}/decision-suggestions", "M5", 200, "產生無副作用的決策建議", "docs/05 第 5.2 節"),
    ("post", "/api/v1/cases/{case_id}/decision-suggestions/{decision_suggestion_id}/reviews", "M5", 201,
     "主管逐案審核決策建議：記下真的改了哪些欄位和理由（只有主管；比較規則版和 AI 版用）", "docs/05 第 9 節"),
    ("post", "/api/v1/cases/{case_id}/work-order-drafts", "M5", 201, "建立待主管核准的工單草稿（更新同一張回 200）",
     "docs/05 第 5.3 節"),
    ("patch", "/api/v1/work-orders/{work_order_id}/draft", "M5", 200, "主管修改待核准的草稿（樂觀鎖）", "docs/05 第 5.4 節"),
    ("post", "/api/v1/work-orders/{work_order_id}/actions", "M5", 200, "依角色與狀態機執行核准、指派、作業與結案",
     "docs/05 第 5.5 節"),
    ("get", "/api/v1/cases/{case_id}/work-orders", "M5", 200, "列出案件的工單", "docs/05 第 5.6 節"),
    ("get", "/api/v1/work-orders/{work_order_id}", "M5", 200, "取得一張工單", "docs/05 第 5.6 節"),
    ("get", "/api/v1/work-orders/{work_order_id}/audit-events", "M5", 200, "工單的稽核紀錄", "docs/05 第 5.6 節"),
    ("get", "/api/v1/work-orders", "M5", 200, "依案件狀態列出工單", "docs/05 第 5.6 節"),
]


def _json(schema: dict[str, Any], description: str) -> dict[str, Any]:
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def _add_error_envelope(spec: dict[str, Any]) -> None:
    """把 ErrorEnvelope（和它用到的 ErrorDetail）放進 components。"""
    schemas = spec.setdefault("components", {}).setdefault("schemas", {})
    schema = ErrorEnvelope.model_json_schema(ref_template="#/components/schemas/{model}")
    for name, definition in schema.pop("$defs", {}).items():
        schemas.setdefault(name, definition)
    schemas.setdefault("ErrorEnvelope", schema)
    for name in ("HTTPValidationError", "ValidationError"):  # 我們不回 422，用不到
        schemas.pop(name, None)


def _planned(path: str, owner: str, code: int, summary: str, source: str) -> dict[str, Any]:
    """還沒做好的網址：只寫契約規定的部分。"""
    operation: dict[str, Any] = {
        "summary": summary,
        "tags": [owner],
        "x-status": "planned",
        "x-contract": source,
        "responses": {str(code): _json(SUCCESS_REF, "成功")},
    }
    names = re.findall(r"{(\w+)}", path)
    if names:
        operation["parameters"] = [{"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
                                   for name in names]
    return operation


def build() -> dict[str, Any]:
    """產生規格檔的內容。"""
    from app.main import app

    spec = copy.deepcopy(app.openapi())
    _add_error_envelope(spec)
    for method, path, owner, code, summary, source in CONTRACT:
        spec["paths"].setdefault(path, {}).setdefault(method, _planned(path, owner, code, summary, source))
    for methods in spec["paths"].values():
        for operation in methods.values():
            responses = operation["responses"]
            responses.pop("422", None)
            if "requestBody" in operation or operation.get("parameters"):
                responses["400"] = _json(ERROR_REF, "輸入格式錯誤或缺少必要欄位（docs/06 第 5.3 節）")
            responses["default"] = _json(ERROR_REF, "其他錯誤，一律用共同錯誤格式（docs/06 第 5.3 節）")
    spec["info"]["description"] = ("五個模組與共用的 API。x-status 是 planned 的網址還沒做好，照 x-contract 寫的契約做。"
                                   "更新方式：python -m app.common.openapi")
    return spec


def render(spec: dict[str, Any]) -> str:
    """固定的寫法（排序、縮排、LF），每台電腦產出來都一樣。"""
    return json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write() -> Path:
    SPEC_FILE.write_text(render(build()), encoding="utf-8", newline="\n")
    return SPEC_FILE


if __name__ == "__main__":
    print(f"已更新 {write().relative_to(ROOT).as_posix()}")

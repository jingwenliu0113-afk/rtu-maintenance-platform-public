"""
主程式有接上各模組｜測試（docs/06 第 2.1 節：各模組的 router.py 由組長接進 app/main.py，owner 不改 main.py）

組員做完第 1 步、PR 合併後，組長把那個模組接進主程式，/docs 頁面就看得到它的網址。
每接一個模組，就在 MOUNTED 加一段。

不需要資料庫。
    pytest tests/common/test_modules_mounted.py -q
"""

import pytest

from app.main import app

# 模組 → 契約規定的網址（方法, 路徑）
MOUNTED = {
    "M1 報修受理（docs/01 第 5.1 節）": [
        ("post", "/api/v1/cases"),
        ("post", "/api/v1/cases/{case_id}/intake/messages"),
        ("get", "/api/v1/cases/{case_id}/intake"),
        ("patch", "/api/v1/cases/{case_id}/intake"),
        ("post", "/api/v1/cases/{case_id}/intake/submit"),
        ("post", "/api/v1/integrations/line/webhook"),
        ("post", "/api/v1/integrations/line-simulator/events"),
    ],
    "M2 照片辨識（docs/02 第 5.1 節）": [
        ("post", "/api/v1/cases/{case_id}/evidence/images"),
        ("post", "/api/v1/evidence/{evidence_id}/ocr"),
        ("get", "/api/v1/evidence/{evidence_id}"),
        ("patch", "/api/v1/evidence/{evidence_id}/review"),
        ("get", "/api/v1/cases/{case_id}/evidence"),
    ],
    "M3 故障分析（docs/03 第 4.2、4.3 節）": [
        ("post", "/api/v1/cases/{case_id}/fault-analyses"),
        ("get", "/api/v1/cases/{case_id}/fault-analyses/latest"),
        ("get", "/api/v1/fault-analyses/{fault_analysis_id}"),
        ("post", "/api/v1/fault-analyses/{fault_analysis_id}/reviews"),
    ],
    "M4 查手冊（docs/04 第 4.2、4.3 節）": [
        ("post", "/api/v1/cases/{case_id}/knowledge-queries"),
        ("get", "/api/v1/knowledge-answers/{knowledge_answer_id}"),
        ("get", "/api/v1/knowledge/documents/{document_id}/chunks/{chunk_id}"),
        ("post", "/api/v1/knowledge/reindex"),
    ],
}


@pytest.mark.parametrize("module", list(MOUNTED))
def test_module_is_mounted_on_the_main_app(module):
    """這個模組的網址都掛在主程式上（出現在 /docs 的 API 說明裡）。"""
    paths = app.openapi()["paths"]
    missing = [f"{method.upper()} {path}" for method, path in MOUNTED[module]
               if method not in paths.get(path, {})]
    assert not missing, f"{module} 還沒接進 app/main.py：{missing}"

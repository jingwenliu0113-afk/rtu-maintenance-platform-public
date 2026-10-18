"""
共用模型介面｜測試（app/common/llm.py；docs/11 第 5、8 節、docs/05 第 7 節）

- 只用選型決定的唯一模型 gemma4:12b-it-q4_K_M，digest 要跟選型時一樣；不自動換成別的模型
- 呼叫設定跟選型時一樣（temperature 0、固定 seed、context 8192、不開 thinking、用 JSON Schema 限制輸出）
- 只連這台電腦（127.0.0.1），案件內容不會送出去
- 模型沒開、連不上、沒安裝、版本不對、.env 的 OLLAMA_URL 格式寫錯 → LLMUnavailable（模組改用固定規則／模板）；
  錯誤訊息不帶網址原文
- 輸出不是 JSON、不符合 schema、想呼叫工具 → LLMOutputInvalid；只做一次「外觀修復」，不補欄位
- M1 選型後正式流程走規則版，module="m1" 不能用模型；M1 AI 對照展示頁（組長 2026-10-10，獨立頁、不是正式流程）
  用 module="m1_demo"：同一個模型與設定，輸出上限是 M1 選型時的 512

平常用「假的 Ollama」測，不用真的開模型。要在正式 Mac 上試真的模型：
    先開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh
    再執行：LLM_LIVE_TEST=1 pytest tests/common/test_llm.py -q
"""

import json
import os
import socket
import traceback
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.common import llm

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {"answer": {"type": "string", "minLength": 1}},
}


class FakeOllama:
    """假的 Ollama：記住收到的請求，回傳事先設定好的內容。"""

    def __init__(self, content='{"answer": "檢查外氣風門"}', digest=llm.ACTIVE_DIGEST, installed=True,
                 tool_calls=None):
        self.content, self.digest, self.installed, self.tool_calls = content, digest, installed, tool_calls
        self.requests = []

    def get(self, path, timeout):
        self.requests.append(("GET", path, None))
        assert path == "/api/tags"
        models = [{"name": "qwen3.5:9b-q4_K_M", "digest": "6488c96f"}]
        if self.installed:
            models.append({"name": llm.ACTIVE_MODEL, "model": llm.ACTIVE_MODEL, "digest": self.digest})
        return {"models": models}

    def post(self, path, payload, timeout):
        self.requests.append(("POST", path, payload))
        assert path == "/api/chat"
        message = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            message["tool_calls"] = self.tool_calls
        return {"model": payload["model"], "message": message, "done_reason": "stop",
                "prompt_eval_count": 40, "eval_count": 12}

    def chat_payloads(self):
        return [payload for method, _, payload in self.requests if method == "POST"]


def generate(fake, **changes):
    arguments = {"module": "m5", "system": "只輸出符合 schema 的 JSON。", "prompt": "案件內容", "schema": SCHEMA,
                 "transport": fake, **changes}
    return llm.generate_json(**arguments)


def closed_local_port():
    """找一個這台電腦上沒人在用的 port（用來模擬 Ollama 沒開）。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------- 用哪個模型、怎麼呼叫 ----------

def test_uses_only_the_selected_model_with_the_frozen_settings():
    """只用選型決定的模型，設定跟選型時一模一樣；不給模型任何工具（docs/11 第 5 節、docs/05 第 7 節）。"""
    fake = FakeOllama()
    generate(fake)
    [payload] = fake.chat_payloads()
    assert payload["model"] == "gemma4:12b-it-q4_K_M"
    assert payload["messages"] == [{"role": "system", "content": "只輸出符合 schema 的 JSON。"},
                                   {"role": "user", "content": "案件內容"}]
    assert payload["format"] == SCHEMA
    assert (payload["stream"], payload["think"], payload["keep_alive"]) == (False, False, -1)
    assert payload["options"] == {"temperature": 0, "seed": 20260927, "num_ctx": 8192, "num_predict": 768}
    assert "tools" not in payload


def test_returns_checked_json_and_the_model_version():
    """回傳照 schema 檢查過的 JSON；model_version 是「模型名稱@完整 digest」（docs/05 第 5.2 節）。"""
    result = generate(FakeOllama())
    assert result.data == {"answer": "檢查外氣風門"}
    assert result.model_version == ("gemma4:12b-it-q4_K_M@"
                                    "4eb23ef187e2c5462566d6a1d3bbbc2f1346d0b4327cbb66d58fffbcc9b2b05c")
    assert result.raw_output == '{"answer": "檢查外氣風門"}'  # 原始輸出保留，給模組寫進紀錄
    assert result.repaired is False
    assert isinstance(result.processing_ms, int) and result.processing_ms >= 0
    assert (result.prompt_tokens, result.output_tokens) == (40, 12)


def test_m1_does_not_use_the_model():
    """M1 選型後正式流程走規則版，不能用模型（docs/11 第 8.1 節）；展示頁另有 m1_demo，見下一個測試。"""
    with pytest.raises(ValueError):
        generate(FakeOllama(), module="m1")


def test_m1_demo_page_uses_the_same_model_with_the_m1_selection_limit():
    """M1 AI 對照展示頁（組長 2026-10-10 定案；獨立頁，不是正式流程）：同一個模型和設定，輸出上限是 M1 選型時的 512。"""
    fake = FakeOllama()
    generate(fake, module="m1_demo")
    [payload] = fake.chat_payloads()
    assert payload["model"] == "gemma4:12b-it-q4_K_M"
    assert payload["options"] == {"temperature": 0, "seed": 20260927, "num_ctx": 8192, "num_predict": 512}
    assert (payload["stream"], payload["think"], payload["keep_alive"]) == (False, False, -1)
    assert "tools" not in payload


# ---------- 模型不能用：改用 fallback ----------

def test_digest_must_match_the_selection():
    """裝的模型跟選型時的版本（digest）不一樣：不能用，也不會送出案件內容。"""
    fake = FakeOllama(digest="0" * 64)
    with pytest.raises(llm.LLMUnavailable) as error:
        generate(fake)
    assert error.value.code == "MODEL_DIGEST_MISMATCH"
    assert fake.chat_payloads() == []


def test_model_not_installed():
    """沒裝選定的模型：不能用；也不會自動改用別的模型（例如 qwen3.5）。"""
    fake = FakeOllama(installed=False)
    with pytest.raises(llm.LLMUnavailable) as error:
        generate(fake)
    assert error.value.code == "MODEL_NOT_INSTALLED"
    assert fake.chat_payloads() == []


def test_ollama_not_running_raises_unavailable():
    """Ollama 沒開（連不上）：丟出 LLMUnavailable，讓模組改用固定規則／模板。"""
    transport = llm.OllamaTransport(f"http://127.0.0.1:{closed_local_port()}")
    with pytest.raises(llm.LLMUnavailable) as error:
        generate(transport)
    assert error.value.code == "LLM_UNAVAILABLE"
    assert error.value.retryable is True


def test_only_this_computer_is_allowed():
    """只准連這台電腦的 Ollama：別台電腦、網址名稱、帳密都拒絕（案件內容不送出去）。"""
    for url in ("http://192.168.1.5:11434", "http://example.com:11434", "https://127.0.0.1:11434",
                "http://user:pw@127.0.0.1:11434", "http://localhost:11434"):
        with pytest.raises(ValueError):
            llm.OllamaTransport(url)
    assert llm.OllamaTransport("http://127.0.0.1:11434").base_url == "http://127.0.0.1:11434"


def test_ollama_url_setting_must_also_be_local(monkeypatch):
    """.env 的 OLLAMA_URL 設成別台電腦：一樣拒絕。"""
    monkeypatch.setenv("OLLAMA_URL", "http://10.0.0.8:11434")
    with pytest.raises(ValueError):
        llm.OllamaTransport()


# ---------- .env 的 OLLAMA_URL 寫錯（10/18 P2：#121 觀察）：當成模型不能用，錯誤內容不帶網址 ----------

# (寫錯的網址, 只會出現在網址裡的那一段)：都是假的網址，不會連到真的模型
BAD_OLLAMA_URLS = [
    ("http://127.0.0.1:11x34", "11x34"),                         # 埠號不是數字
    ("http://127.0.0.1:11434 x", "11434 x"),                     # 埠號後面多打了字
    ("http://127.0.0.1:11434/ollama api", "ollama api"),         # 網址裡有空白
]


def not_in_error(error, marker):
    """錯誤訊息和整段錯誤紀錄（伺服器紀錄會印的樣子）都不能帶到網址原文。"""
    assert marker not in str(error) and marker not in error.message
    assert marker not in "".join(traceback.format_exception(error)), "錯誤紀錄不能帶到 .env 的設定值"


@pytest.mark.parametrize("url, marker", BAD_OLLAMA_URLS)
def test_bad_ollama_url_setting_raises_unavailable(monkeypatch, url, marker):
    """OLLAMA_URL 格式寫錯：跟連不上一樣丟 LLMUnavailable（模組改用固定規則／模板），不是其他意外的錯誤。"""
    monkeypatch.setenv("OLLAMA_URL", url)
    with pytest.raises(llm.LLMUnavailable) as error:
        generate(None)
    assert error.value.code == "LLM_UNAVAILABLE"
    assert error.value.retryable is True
    not_in_error(error.value, marker)


@pytest.mark.parametrize("url, marker", BAD_OLLAMA_URLS)
def test_bad_ollama_url_setting_health_says_unavailable(monkeypatch, url, marker):
    """OLLAMA_URL 格式寫錯：健康檢查不出錯，模型狀態是 unavailable，回應也不帶網址。"""
    from app.main import app

    monkeypatch.setenv("OLLAMA_URL", url)
    assert llm.status() == "unavailable"
    response = TestClient(app).get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["data"]["model"] == "unavailable"
    assert marker not in response.text


@pytest.mark.parametrize("url, marker", BAD_OLLAMA_URLS)
def test_bad_ollama_url_setting_m5_uses_the_rule_template(monkeypatch, url, marker):
    """M5（真的走共用介面，不用假的模型）：改用規則版的固定模板，標示「AI 無法使用」；紀錄裡不帶網址。"""
    from app.modules.work_order import agent

    def record(record_type, version, data):
        return {"record_type": record_type, "id": str(uuid4()), "version": version, "data": data}

    monkeypatch.setenv("OLLAMA_URL", url)
    suggestion = agent.suggest(
        record("intake", "intake-v1", {"site_code": "TPE-01", "asset_id": "RTU-03", "asset_description": None,
                                       "symptom_summary": "二樓出風口的風是熱的", "impact_level": "medium",
                                       "safety_concern": False}),
        record("fault_analysis", "rtu-fault-v1.0.0", {"label": "oa_damper_stuck", "confidence": 0.87,
                                                       "low_confidence": False}),
        record("knowledge_answer", "rtu-kb-v1.0.0", {"answer": None, "answer_status": "insufficient_evidence",
                                                     "refusal_reason": "找不到核准文件"}))
    assert (suggestion["method"], suggestion["fallback_used"]) == ("rule_baseline", True)
    assert suggestion["warning_codes"][-1] == "llm_unavailable"
    assert [attempt["error"] for attempt in suggestion["agent_trace"]] == ["LLM_UNAVAILABLE"] * 2
    assert marker not in json.dumps(suggestion, ensure_ascii=False)


@pytest.mark.parametrize("url, marker", BAD_OLLAMA_URLS)
def test_bad_ollama_url_setting_m4_uses_the_template(monkeypatch, url, marker):
    """M4（真的走共用介面，不用假的模型）：沒有模型整理的答案，改成固定說明＋原文段落；紀錄裡不帶網址。"""
    from app.modules.knowledge import rag
    from app.modules.knowledge.retrieval import Hit

    hit = Hit(chunk_id="DOC-p001-c01", document_id="DOC", document_title="測試手冊", document_version="v1",
              page=1, printed_page=1, section="Damper", excerpt="", score=0.9)
    retrieved = rag.Retrieved(phrases=[], hint_phrases=[], hits=[hit], texts={hit.chunk_id: "Damper check"},
                              top_score=0.9, candidates=1)
    monkeypatch.setenv("OLLAMA_URL", url)
    result = rag.answer("風門要檢查什麼？", retrieved, "rtu-kb-v2-test")
    assert (result["answer_status"], result["answer"]) == ("insufficient_evidence", None)
    assert (result["data"]["fallback_used"], result["data"]["fallback_reason"]) == (True, "llm_unavailable")
    assert result["data"]["llm"]["error_code"] == "LLM_UNAVAILABLE"
    assert [item["id"] for item in result["evidence"]] == ["DOC-p001-c01"]
    assert marker not in json.dumps(result, ensure_ascii=False)


# ---------- 輸出不合格 ----------

def test_one_syntax_only_repair():
    """模型把 JSON 包在 ``` 裡：只做一次外觀修復（拿掉 ```），內容不改。"""
    result = generate(FakeOllama(content='```json\n{"answer": "檢查外氣風門"}\n```'))
    assert result.data == {"answer": "檢查外氣風門"}
    assert result.repaired is True


@pytest.mark.parametrize("content, code", [
    ("我覺得是風門卡住", "OUTPUT_NOT_JSON"),
    ('{"answer": ""}', "OUTPUT_SCHEMA_INVALID"),
    ('{"answer": "檢查外氣風門", "approve": true}', "OUTPUT_SCHEMA_INVALID"),
    ("[]", "OUTPUT_SCHEMA_INVALID"),
])
def test_invalid_output_is_rejected_and_kept(content, code):
    """不是 JSON、欄位不對、多出 schema 沒有的欄位：不合格；原始輸出留著，給模組寫進紀錄。"""
    with pytest.raises(llm.LLMOutputInvalid) as error:
        generate(FakeOllama(content=content))
    assert error.value.code == code
    assert error.value.raw_output == content
    assert error.value.retryable is False


def test_schema_errors_say_which_field():
    """schema 不合格時，說明是哪個欄位出問題（模組重寫時可以參考）。"""
    with pytest.raises(llm.LLMOutputInvalid) as error:
        generate(FakeOllama(content='{"reason": "x"}'))
    assert any("answer" in problem for problem in error.value.errors)


def test_tool_calls_are_not_allowed():
    """模型想呼叫工具（例如核准）：當成不合格輸出，什麼都不執行（docs/05 第 7 節）。"""
    tool_calls = [{"function": {"name": "approve_work_order", "arguments": {}}}]
    with pytest.raises(llm.LLMOutputInvalid) as error:
        generate(FakeOllama(tool_calls=tool_calls))
    assert error.value.code == "TOOL_CALLS_NOT_ALLOWED"


def test_validate_schema_covers_the_selection_schemas():
    """檢查 JSON 用的規則，涵蓋選型時的 schema 用到的寫法（型別、enum、const、長度、必填、不准多欄位、不重複）。"""
    schema = {
        "type": "object", "additionalProperties": False, "required": ["priority", "refs"],
        "properties": {
            "priority": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
            "refs": {"type": "array", "uniqueItems": True, "maxItems": 2,
                     "items": {"type": "object", "required": ["type"], "properties": {"type": {"const": "record"}}}},
        },
    }
    assert llm.validate_schema({"priority": "high", "refs": [{"type": "record"}]}, schema) == []
    problems = llm.validate_schema({"priority": "urgent", "refs": [{"type": "x"}, {"type": "x"}, {"type": "x"}],
                                    "extra": 1}, schema)
    assert problems == [
        "$.priority：'urgent' 不在允許的值裡",
        "$.refs：項目太多",
        "$.refs：項目重複",
        "$.refs[0].type：應該是 'record'",
        "$.refs[1].type：應該是 'record'",
        "$.refs[2].type：應該是 'record'",
        "$.extra：不能有這個欄位",
    ]
    assert llm.validate_schema({"refs": []}, schema) == ["$：缺少必填欄位 'priority'"]
    assert llm.validate_schema("文字", schema) == ["$：應該是 object，實際是 str"]


# ---------- 健康檢查 ----------

def test_status_reports_model_health():
    """給健康檢查用：ok／model_missing／digest_mismatch／unavailable。"""
    assert llm.status(FakeOllama()) == "ok"
    assert llm.status(FakeOllama(installed=False)) == "model_missing"
    assert llm.status(FakeOllama(digest="0" * 64)) == "digest_mismatch"
    assert llm.status(llm.OllamaTransport(f"http://127.0.0.1:{closed_local_port()}")) == "unavailable"


def test_health_endpoint_reports_model_status(monkeypatch):
    """/api/v1/health 的 model 欄位顯示模型狀態（docs/06 第 5.1 節）。"""
    from app.main import app

    monkeypatch.setattr(llm, "status", lambda transport=None: "ok")
    body = TestClient(app).get("/api/v1/health").json()
    assert body["data"]["model"] == "ok"


# ---------- 真的模型（只在正式 Mac 上、手動開啟） ----------

@pytest.mark.skipif(not os.environ.get("LLM_LIVE_TEST"), reason="要試真的模型：先開 Ollama，再設 LLM_LIVE_TEST=1")
def test_live_model_answers_in_json():
    """真的呼叫本機的 Gemma 4：digest 對得上，而且照 schema 回 JSON。"""
    schema = {"type": "object", "additionalProperties": False, "required": ["ready"],
              "properties": {"ready": {"type": "boolean"}}}
    result = llm.generate_json(module="m5", system="只輸出符合指定 schema 的 JSON。", prompt="回傳 ready=true。",
                               schema=schema)
    assert result.data == {"ready": True}
    assert result.model_version == llm.MODEL_VERSION
    print(json.dumps({"processing_ms": result.processing_ms, "output_tokens": result.output_tokens}))

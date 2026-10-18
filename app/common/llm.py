"""
共用模型介面（docs/06 第 11.1 節：組長負責；模型是 docs/11 第 8 節選型的結果）

用模型的有 M4、M5、整合頁的案件 AI 摘要（web），以及 **M1 AI 對照展示頁**（m1_demo，組長 2026-10-10 定案）。
M1 選型後**正式報修流程走規則版**，不能用模型（module="m1" 會被擋）；m1_demo 只給獨立的展示頁
（app/modules/intake/experiments/ai_demo.py），結果不寫進正式報修草稿、case_inputs 或 M5。
要叫模型時一律呼叫這裡，不要自己直接呼叫 Ollama：

    from app.common import llm

    try:
        result = llm.generate_json(module="m5", system=系統提示詞, prompt=這次的輸入, schema=輸出的 JSON Schema)
    except llm.LLMUnavailable:
        ...  # 模型沒開、連不上、版本不對：改用自己模組的固定規則或模板（fallback），並標示 fallback
    except llm.LLMOutputInvalid as error:
        ...  # 模型有回答但輸出不合格：可以叫模型重寫一次（docs/05 第 7 節），還是不行就 fallback
    result.data           # 模型輸出的 JSON（已經照 schema 檢查過）
    result.model_version  # 放進回應的 model_version，例如 gemma4:12b-it-q4_K_M@4eb23ef1…

這裡保證的事：
- 只用選型決定的唯一模型，而且 digest 要跟選型時一樣；不會自動換成別的模型（docs/11 第 8.1 節）。
  要換模型必須由組長依選型紀錄修改這個檔案。
- 只連這台電腦上的 Ollama（127.0.0.1），案件內容不會送出去（docs/06 第 2 節）。
- 呼叫設定跟選型時一樣（temperature 0、固定 seed、context 8192、不開 thinking），結果才能跟選型比較（docs/11 第 5 節）。
- 不給模型任何工具；模型如果還是想呼叫工具，當成不合格輸出（docs/05 第 7 節：受保護的動作不能交給 Agent）。
- 輸出只做一次「外觀修復」（拿掉 ``` 或 JSON 前後多餘的字），不補欄位、不改內容（docs/11 第 5 節）。

在正式 Mac 上試真的模型：
    先開 Ollama：sh evaluation/llm_bakeoff/serve_ollama_local.sh
    再執行：LLM_LIVE_TEST=1 pytest tests/common/test_llm.py -q
"""

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

# 選型決定的唯一 active model（docs/11 第 8.1 節）
ACTIVE_MODEL = "gemma4:12b-it-q4_K_M"
ACTIVE_DIGEST = "4eb23ef187e2c5462566d6a1d3bbbc2f1346d0b4327cbb66d58fffbcc9b2b05c"
MODEL_VERSION = f"{ACTIVE_MODEL}@{ACTIVE_DIGEST}"

# 選型時凍結的呼叫設定（evaluation/llm_bakeoff/models.json），不要自己改
OPTIONS = {"temperature": 0, "seed": 20260927, "num_ctx": 8192}
# 可以用模型的模組，和各自最多輸出多少 token
NUM_PREDICT = {"m4": 768, "m5": 768,
               "web": 512,       # 整合頁的案件 AI 摘要（組長 2026-10-10 決定），最多 6 句
               "m1_demo": 512}   # M1 AI 對照展示頁（組長 2026-10-10 定案）：M1 選型時的上限，正式報修流程不用

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT = 60  # 秒；選型時 M5 最慢約 21.5 秒，留一些餘裕


# ---------- 出錯的時候 ----------

class LLMError(Exception):
    """模型相關的錯誤。code 給程式判斷，message 給人看。"""

    retryable = False

    def __init__(self, message: str, *, code: str, raw_output: str | None = None,
                 errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.message, self.code = message, code
        self.raw_output, self.errors = raw_output, errors or []


class LLMUnavailable(LLMError):
    """模型不能用（Ollama 沒開、連不上、逾時、網址格式寫錯、沒裝選定的模型、版本不對）：請改用 fallback。"""

    retryable = True


class LLMOutputInvalid(LLMError):
    """模型有回答，但輸出不合格（不是 JSON、不符合 schema、想呼叫工具）。原始輸出在 raw_output。"""


@dataclass(frozen=True)
class LLMResult:
    """一次成功的呼叫。"""
    data: Any                     # 照 schema 檢查過的 JSON
    raw_output: str               # 模型原始輸出（給模組寫進紀錄）
    repaired: bool                # 有沒有用到那一次「外觀修復」
    model_version: str            # 模型名稱@digest
    processing_ms: int            # 這次呼叫花了多久（毫秒）
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    done_reason: str | None = None


# ---------- 連到本機的 Ollama ----------

class Transport(Protocol):
    """怎麼跟 Ollama 講話。平常用 OllamaTransport；測試用假的。"""

    def get(self, path: str, timeout: float) -> dict[str, Any]: ...

    def post(self, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟著轉址走，免得請求被轉到別台電腦。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(newurl, code, "不允許轉址", headers, fp)


# 不走 proxy、不跟隨轉址
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def require_local_url(url: str) -> str:
    """只准 http://127.0.0.1 或 http://[::1]：不接受網址名稱（連 localhost 也不行）、別台電腦或帳密。"""
    parsed = urllib.parse.urlparse(url)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"} or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("模型只能連這台電腦的 Ollama（http://127.0.0.1:port），不接受其他網址")
    return url.rstrip("/")


class OllamaTransport:
    """真的連到本機 Ollama。網址用 .env 的 OLLAMA_URL（沒設定就是 http://127.0.0.1:11434）。"""

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = require_local_url(base_url or os.environ.get("OLLAMA_URL") or DEFAULT_URL)

    def _send(self, request: urllib.request.Request | str, timeout: float) -> dict[str, Any]:
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError) as error:  # 連不上、逾時、HTTP 錯誤、回的不是 JSON
            raise LLMUnavailable("連不上本機的模型服務（Ollama）", code="LLM_UNAVAILABLE") from error
        except http.client.InvalidURL:  # .env 的 OLLAMA_URL 格式寫錯（例如埠號不是數字）
            # 原本的錯誤內容會帶到網址（設定值），不接在後面，免得印進伺服器紀錄（10/18 P2）
            raise LLMUnavailable("本機模型服務（Ollama）的網址格式不對，請檢查 .env 的 OLLAMA_URL",
                                 code="LLM_UNAVAILABLE") from None

    def get(self, path: str, timeout: float) -> dict[str, Any]:
        return self._send(self.base_url + path, timeout)

    def post(self, path: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base_url + path, data=data, headers={"Content-Type": "application/json"})
        return self._send(request, timeout)


# ---------- 檢查輸出 ----------

_TYPES = {
    "null": lambda value: value is None,
    "boolean": lambda value: isinstance(value, bool),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "string": lambda value: isinstance(value, str),
    "array": lambda value: isinstance(value, list),
    "object": lambda value: isinstance(value, dict),
}


def validate_schema(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """
    照 JSON Schema 檢查，回傳問題清單（空的代表合格）。
    支援選型時的 schema 用到的寫法：type、const、enum、minLength／maxLength、minItems／maxItems、
    uniqueItems、items、required、properties、additionalProperties。
    """
    problems: list[str] = []
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_TYPES.get(name, lambda _: True)(value) for name in types):
            return [f"{path}：應該是 {'／'.join(types)}，實際是 {type(value).__name__}"]

    if "const" in schema and value != schema["const"]:
        problems.append(f"{path}：應該是 {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}：{value!r} 不在允許的值裡")

    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            problems.append(f"{path}：字串太短")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            problems.append(f"{path}：字串太長")

    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            problems.append(f"{path}：項目太少")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            problems.append(f"{path}：項目太多")
        if schema.get("uniqueItems"):
            frozen = [json.dumps(item, ensure_ascii=False, sort_keys=True) for item in value]
            if len(frozen) != len(set(frozen)):
                problems.append(f"{path}：項目重複")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(value):
                problems += validate_schema(item, schema["items"], f"{path}[{index}]")

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        problems += [f"{path}：缺少必填欄位 {name!r}" for name in schema.get("required", []) if name not in value]
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                problems += validate_schema(item, properties[key], f"{path}.{key}")
            elif additional is False:
                problems.append(f"{path}.{key}：不能有這個欄位")
            elif isinstance(additional, dict):
                problems += validate_schema(item, additional, f"{path}.{key}")
    return problems


def _parse_json(raw: str) -> tuple[Any, bool]:
    """讀出模型輸出的 JSON。讀不出來時只做一次外觀修復（拿掉 ``` 或前後多餘的字），回傳 (JSON, 有沒有修復)。"""
    stripped = raw.strip()
    try:
        return json.loads(stripped), False
    except json.JSONDecodeError:
        pass
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL | re.IGNORECASE)
    first, last = stripped.find("{"), stripped.rfind("}")
    if fence:
        repaired = fence.group(1).strip()
    elif 0 <= first < last:
        repaired = stripped[first:last + 1]
    else:
        repaired = None
    if repaired is not None:
        try:
            return json.loads(repaired), True
        except json.JSONDecodeError:
            pass
    raise LLMOutputInvalid("模型的輸出不是 JSON", code="OUTPUT_NOT_JSON", raw_output=raw)


# ---------- 對外的函式 ----------

def _check_model(transport: Transport, timeout: float) -> None:
    """確認 Ollama 開著、裝了選定的模型、digest 跟選型時一樣；不對就丟 LLMUnavailable。"""
    tags = transport.get("/api/tags", timeout)
    installed = next((item for item in tags.get("models", [])
                      if ACTIVE_MODEL in (item.get("name"), item.get("model"))), None)
    if installed is None:
        raise LLMUnavailable(f"這台電腦沒有安裝選定的模型 {ACTIVE_MODEL}", code="MODEL_NOT_INSTALLED")
    if installed.get("digest") != ACTIVE_DIGEST:
        raise LLMUnavailable("模型版本跟選型時不一樣（digest 不符），不能使用", code="MODEL_DIGEST_MISMATCH")


def generate_json(*, module: str, system: str, prompt: str, schema: dict[str, Any],
                  timeout: float = DEFAULT_TIMEOUT, transport: Transport | None = None) -> LLMResult:
    """
    叫選定的模型照 schema 回 JSON。
    module：只能是 "m4"、"m5"、"web"（整合頁摘要）或 "m1_demo"（M1 AI 對照展示頁；M1 正式流程走規則版）。
    system：系統提示詞。prompt：這次的輸入。schema：輸出的 JSON Schema。
    模型不能用 → LLMUnavailable；輸出不合格 → LLMOutputInvalid（原始輸出在 raw_output）。
    """
    if module not in NUM_PREDICT:
        raise ValueError(f"{module} 不能用模型：選型後只有 M4、M5、整合頁摘要和 M1 AI 對照展示頁（m1_demo）用 "
                         f"{ACTIVE_MODEL}（M1 正式報修流程走規則版）")
    transport = transport or OllamaTransport()
    started = time.perf_counter()
    _check_model(transport, timeout)

    response = transport.post("/api/chat", {
        "model": ACTIVE_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "format": schema,
        "options": {**OPTIONS, "num_predict": NUM_PREDICT[module]},
        "keep_alive": -1,
    }, timeout)
    message = response.get("message") or {}
    raw = message.get("content") or ""
    if message.get("tool_calls"):
        raise LLMOutputInvalid("模型想呼叫工具，但這裡不提供任何工具", code="TOOL_CALLS_NOT_ALLOWED", raw_output=raw)

    data, repaired = _parse_json(raw)
    problems = validate_schema(data, schema)
    if problems:
        raise LLMOutputInvalid("模型的輸出不符合 schema", code="OUTPUT_SCHEMA_INVALID", raw_output=raw,
                               errors=problems)
    return LLMResult(
        data=data,
        raw_output=raw,
        repaired=repaired,
        model_version=MODEL_VERSION,
        processing_ms=int((time.perf_counter() - started) * 1000),
        prompt_tokens=response.get("prompt_eval_count"),
        output_tokens=response.get("eval_count"),
        done_reason=response.get("done_reason"),
    )


def status(transport: Transport | None = None) -> str:
    """給健康檢查用：ok、unavailable（Ollama 沒開或連不上）、model_missing（沒裝選定的模型）、digest_mismatch（版本不對）。"""
    try:
        _check_model(transport or OllamaTransport(), timeout=2)
    except ValueError:  # OLLAMA_URL 設成別台電腦
        return "unavailable"
    except LLMUnavailable as error:
        return {"MODEL_NOT_INSTALLED": "model_missing", "MODEL_DIGEST_MISMATCH": "digest_mismatch"}.get(
            error.code, "unavailable")
    return "ok"

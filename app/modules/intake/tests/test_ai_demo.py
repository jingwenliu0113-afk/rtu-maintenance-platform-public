"""
M1 AI 對照展示（組長 2026-10-10 定案；獨立展示頁，不是正式報修流程）｜測試

- 同一段報修文字，規則版（正式流程用的）和 Gemma（展示）各抽一次，並排回傳給展示頁
- Gemma 走共用的 llm.generate_json(module="m1_demo")：同一個模型、digest、呼叫設定，輸出上限是 M1 選型時的 512；
  提示詞、輸出格式、輸出檢查跟離線比較（experiments/gemma_offline.py）一樣
- 模型沒開、輸出不合格：照樣回傳規則版結果，AI 那一欄標示原因，不補值
- 不寫任何資料：不連資料庫（正式報修草稿、case_inputs、M5 都不會多東西）
- 正式報修流程還是規則版：M1 正式程式不 import 共用模型介面；module="m1" 照樣被擋，只有這支展示用 m1_demo

不需要資料庫、不用真的模型。
    pytest app/modules/intake/tests/test_ai_demo.py -q
"""

import ast
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest

from app.common import llm
from app.modules.intake.draft import RULE_VERSION
from app.modules.intake.experiments import ai_demo, gemma_offline

ROOT = Path(__file__).resolve().parents[4]
INTAKE = ROOT / "app" / "modules" / "intake"
SENT_AT = datetime(2026, 10, 17, 9, 30, tzinfo=ZoneInfo("Asia/Taipei"))
TEXT = "桃園一廠的 RTU-03 從昨天晚上開始送風不冷。"


def ai_output(**fields) -> dict:
    """一份符合 M1 輸出格式（evaluation/llm_bakeoff/schemas/m1.json）的假模型輸出。"""
    values = {"site_code": "TY-PLANT-01", "asset_id": "RTU-03", "asset_description": None, "symptom_summary": "送風不冷",
              "observed_at": "2026-10-16T19:00:00+08:00", "observed_at_unknown": False, "impact_level": "unknown",
              "safety_concern": None, "reporter_id": "demo", **fields}
    return {"fields": values, "missing_fields": ["impact_level", "safety_concern"], "conflicts": [],
            "next_question": "請問有沒有冒煙、焦味或異常聲響？",
            "field_sources": {"site_code": [{"quote": "桃園一廠"}], "asset_id": [{"quote": "RTU-03"}],
                              "symptom_summary": [{"quote": "送風不冷"}], "observed_at": [{"quote": "昨天晚上"}]},
            "warnings": []}


class FakeOllama:
    """假的本機 Ollama：記下收到的請求和逾時，回傳設定好的內容；down=True 表示沒開。"""

    def __init__(self, content: str | None = None, down: bool = False):
        self.content = json.dumps(ai_output(), ensure_ascii=False) if content is None else content
        self.down = down
        self.posts: list[tuple[dict, float]] = []

    def get(self, path, timeout):
        if self.down:
            raise llm.LLMUnavailable("連不上本機的模型服務（Ollama）", code="LLM_UNAVAILABLE")
        return {"models": [{"name": llm.ACTIVE_MODEL, "model": llm.ACTIVE_MODEL, "digest": llm.ACTIVE_DIGEST}]}

    def post(self, path, payload, timeout):
        self.posts.append((payload, timeout))
        return {"message": {"role": "assistant", "content": self.content}, "done_reason": "stop",
                "prompt_eval_count": 900, "eval_count": 180}


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    """展示不能寫任何資料：有人想連資料庫就直接失敗。"""
    def refuse(*args, **kwargs):
        raise AssertionError("AI 對照展示不能連資料庫（不寫正式草稿、case_inputs、M5）")
    monkeypatch.setattr(psycopg, "connect", refuse)


def compare(fake: FakeOllama, **options):
    return ai_demo.compare(TEXT, sent_at=SENT_AT, transport=fake, **options)


# ---------- 並排結果 ----------

def test_rule_and_ai_results_side_by_side():
    result = compare(FakeOllama())
    rule, ai = result["rule"], result["ai"]
    assert rule["version"] == RULE_VERSION
    assert (rule["fields"]["site_code"], rule["fields"]["asset_id"]) == ("TY-PLANT-01", "RTU-03")
    assert ai["status"] == "ok" and ai["model_version"] == llm.MODEL_VERSION and ai["prompt"] == "v2"
    assert (ai["fields"]["site_code"], ai["fields"]["asset_id"]) == ("TY-PLANT-01", "RTU-03")
    assert ai["next_question"] == "請問有沒有冒煙、焦味或異常聲響？"
    assert set(result["differences"]) <= set(gemma_offline.FIELDS)
    assert "不寫入" in result["notice"] and "規則版" in result["notice"]


def test_ai_call_reuses_the_shared_model_settings_and_the_m1_limit():
    fake = FakeOllama()
    compare(fake)
    [(payload, timeout)] = fake.posts
    assert payload["model"] == llm.ACTIVE_MODEL
    assert payload["options"] == {**llm.OPTIONS, "num_predict": 512} == {**llm.OPTIONS, "num_predict": gemma_offline.NUM_PREDICT}
    assert (payload["stream"], payload["think"]) == (False, False) and "tools" not in payload
    assert payload["format"] == json.loads(gemma_offline.SCHEMA_FILE.read_text(encoding="utf-8"))
    assert payload["messages"][0]["content"] == gemma_offline.load_prompt("v2")
    sent = json.loads(payload["messages"][1]["content"])
    assert sent["message"]["text"] == TEXT and sent["trusted_context"]["site_registry"] == gemma_offline.site_registry()
    assert timeout == gemma_offline.TIMEOUT_SECONDS, "逾時沿用離線比較的 120 秒"


def test_prompt_v1_can_be_chosen_and_unknown_versions_are_refused():
    fake = FakeOllama()
    assert compare(fake, prompt="v1")["ai"]["prompt"] == "v1"
    assert fake.posts[0][0]["messages"][0]["content"] == gemma_offline.load_prompt("v1")
    with pytest.raises(ValueError):
        compare(FakeOllama(), prompt="v3")


def test_ai_output_is_checked_like_the_offline_experiment():
    """名冊外的設備、沒有原文依據的值，跟離線比較一樣改成 null 並列出原因，不猜。"""
    data = ai_output(asset_id="RTU-99", impact_level="high")
    result = compare(FakeOllama(json.dumps(data, ensure_ascii=False)))
    ai = result["ai"]
    assert ai["fields"]["asset_id"] is None and ai["fields"]["impact_level"] is None
    assert any("asset_id" in note for note in ai["rejected"]) and any("impact_level" in note for note in ai["rejected"])
    assert "asset_id" in result["differences"]


# ---------- 模型不能用：規則版照樣有結果 ----------

def test_model_not_running_still_returns_the_rule_result():
    result = compare(FakeOllama(down=True))
    assert result["rule"]["fields"]["site_code"] == "TY-PLANT-01"
    ai = result["ai"]
    assert ai["status"] == "unavailable" and ai["fields"] is None and ai["error"]["code"] == "LLM_UNAVAILABLE"
    assert result["differences"] == []


def test_invalid_model_output_is_shown_not_used():
    result = compare(FakeOllama("我覺得是 RTU-03"))
    ai = result["ai"]
    assert ai["status"] == "invalid" and ai["fields"] is None and ai["raw_output"] == "我覺得是 RTU-03"
    assert ai["error"]["code"] == "OUTPUT_NOT_JSON"


def test_empty_or_too_long_text_is_refused_before_calling_the_model():
    fake = FakeOllama()
    for text in ("", "   ", "冷" * 2001):
        with pytest.raises(ValueError):
            ai_demo.compare(text, sent_at=SENT_AT, transport=fake)
    assert fake.posts == []


# ---------- 不寫正式資料、正式流程還是規則版 ----------

def test_demo_writes_nothing():
    """整支展示只回傳結果：不連資料庫（no_database 會擋），也不 import 存資料、案件、M5 的程式。"""
    compare(FakeOllama())
    tree = ast.parse((INTAKE / "experiments" / "ai_demo.py").read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} | {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    forbidden = {"app.common.db", "app.common.cases", "app.common.case_state", "app.modules.intake.store",
                 "app.modules.intake.router", "app.modules.work_order", "psycopg"}
    assert not {name for name in imported if any(name == bad or name.startswith(bad + ".") for bad in forbidden)}


def test_formal_intake_code_does_not_use_the_model():
    """正式報修流程維持規則版：M1 除了 experiments/ 以外的程式都不 import 共用模型介面。"""
    users = []
    for path in INTAKE.rglob("*.py"):
        if "tests" in path.parts or "experiments" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = ([f"{node.module}.{alias.name}" for alias in node.names] if isinstance(node, ast.ImportFrom)
                     else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            if any(name.startswith("app.common.llm") for name in names):
                users.append(path.relative_to(ROOT).as_posix())
    assert users == []


def test_only_the_demo_uses_the_m1_demo_module_name():
    """module="m1" 照樣不能用模型；m1_demo 只給展示用的這支（頁面呼叫 ai_demo.compare，不自己叫模型）。"""
    with pytest.raises(ValueError):
        llm.generate_json(module="m1", system="s", prompt="p", schema={"type": "object"}, transport=FakeOllama())
    users = sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "app").rglob("*.py")
                   if "tests" not in path.parts and '"m1_demo"' in path.read_text(encoding="utf-8"))
    assert users == ["app/common/llm.py", "app/modules/intake/experiments/ai_demo.py"]

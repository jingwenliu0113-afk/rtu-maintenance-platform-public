"""
M5 測試共用的設定：測試一律不連真的模型（Ollama 有沒有開都一樣）。

- 預設：模型「不能用」，跟沒開 Ollama 一樣，系統會改用固定模板（fallback）。
- 要測 AI 版時，用 fake_model 決定假的模型回什麼：
      model = fake_model(agree)                        # 回一份合格的建議
      model = fake_model({"suggested_title": ...})     # 回指定的內容
      model = fake_model(llm.LLMUnavailable(...), agree)  # 第一次失敗、第二次成功
"""

import json

import pytest

from app.common import llm
from app.modules.work_order import agent


def agree(agent_input):
    """跟規則一致的合格建議：優先級用規則的下限、處置只用手冊支持的、三筆上游紀錄都引用。"""
    upstream = agent_input["upstream"]
    return {
        "suggested_priority": agent_input["minimum_priority"],
        "suggested_title": "AI：檢查 RTU 設備狀況",
        "suggested_actions": list(upstream["knowledge_answer"]["supported_actions"]),
        "safety_notes": ["依現場核准 SOP 隔離設備後再檢查"],
        "evidence_refs": [{"type": "record", "record_type": name, "id": record["id"], "version": record["version"]}
                          for name, record in upstream.items()],
        "warnings": [],
    }


class FakeModel:
    """假的模型：依序用 replies 回答（用完就一直用最後一個），並記住每次收到的輸入和上一次的問題。"""

    def __init__(self, *replies):
        self.replies = list(replies) or [agree]
        self.calls = []

    def __call__(self, agent_input, problems=None):
        self.calls.append({"input": agent_input, "problems": problems})
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        data = reply(agent_input) if callable(reply) else reply
        return llm.LLMResult(data=data, raw_output=json.dumps(data, ensure_ascii=False), repaired=False,
                             model_version=llm.MODEL_VERSION, processing_ms=5)


@pytest.fixture(autouse=True)
def model_unavailable_by_default(monkeypatch):
    """預設模型不能用：測試不會去連真的 Ollama。"""
    monkeypatch.setattr(agent, "ask_model", FakeModel(llm.LLMUnavailable("測試不連真的模型", code="LLM_UNAVAILABLE")))


@pytest.fixture
def fake_model(monkeypatch):
    """換成指定回答的假模型，回傳它（可以查它收到了什麼）。"""
    def install(*replies):
        model = FakeModel(*replies)
        monkeypatch.setattr(agent, "ask_model", model)
        return model
    return install

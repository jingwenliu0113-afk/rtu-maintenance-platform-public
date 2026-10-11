"""
M4 測試共用的設定：預設「沒有 AI 模型」。

- embedding／reranker：預設當作沒裝（跟自動檢查一樣），就算這台電腦裝了真的模型也不會載入；
  要用的測試自己換成 fakes.py 的假模型。
- 語言模型：預設連不上（正式 Mac 上 Ollama 開著時，測試也不會去叫真的 Gemma）；要用的測試換成 FakeOllama。
"""

import pytest

from app.common import llm
from app.modules.knowledge import models


class _NoOllama:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def get(self, path, timeout):
        raise llm.LLMUnavailable("測試裡沒有語言模型", code="LLM_UNAVAILABLE")

    post = get


def _no_model():
    raise models.ModelUnavailable("測試裡預設沒有 embedding／reranker 模型", "MODEL_PACKAGES_MISSING")


@pytest.fixture(autouse=True)
def no_real_models(monkeypatch):
    monkeypatch.setattr(models, "embedder", _no_model)
    monkeypatch.setattr(models, "reranker", _no_model)
    monkeypatch.setattr(llm, "OllamaTransport", _NoOllama)

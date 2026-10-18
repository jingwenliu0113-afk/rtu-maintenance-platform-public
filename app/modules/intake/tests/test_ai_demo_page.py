"""
M1 AI 對照展示頁 /demo/intake/ai-demo（組長 2026-10-10 定案：獨立展示頁，不是正式報修流程）。

- 同一段文字，規則版和 Gemma 並排；頁面只呼叫 experiments/ai_demo.compare，不自己叫模型
- 頁面上一定有說明：展示用、不寫入正式報修草稿／case_inputs／M5，正式報修流程仍是規則版
- 模型沒開顯示「AI 未啟動」、輸出不合格顯示原因，規則版照樣有結果
- 整頁不連資料庫（no_database 會擋）；使用者輸入一律轉成文字
用假的 Ollama，不需要真的模型：
    pytest app/modules/intake/tests/test_ai_demo_page.py -q
"""

import functools
import http.client
import json

import psycopg
import pytest

from app.modules.intake.experiments import ai_demo
from app.modules.intake.tests.test_ai_demo import FakeOllama, ai_output
from app.modules.intake.tests.test_pages import login

PAGE = "/demo/intake/ai-demo"
TEXT = "桃園一廠的 RTU-03 從昨天晚上開始送風不冷。"


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    """展示頁不能寫任何資料：有人想連資料庫就直接失敗。"""
    def refuse(*args, **kwargs):
        raise AssertionError("AI 對照展示頁不能連資料庫")
    monkeypatch.setattr(psycopg, "connect", refuse)


REAL_COMPARE = ai_demo.compare


@pytest.fixture
def model(monkeypatch):
    """把頁面呼叫的 ai_demo.compare 接到假的 Ollama（其他都用真的程式）。"""
    def use(fake: FakeOllama) -> FakeOllama:
        monkeypatch.setattr(ai_demo, "compare", functools.partial(REAL_COMPARE, transport=fake))
        return fake
    return use


def run(browser, text=TEXT, prompt="v2"):
    return browser.post(PAGE, data={"text": text, "prompt": prompt})


def test_page_needs_a_demo_login():
    assert login().get(PAGE).status_code == 401
    assert login("reporter_a").get(PAGE).status_code == 200


def test_page_says_it_is_a_demo_and_writes_nothing():
    html = login("supervisor_a").get(PAGE).text
    assert ai_demo.NOTICE in html
    assert 'name="text"' in html and 'name="prompt"' in html
    assert "自己編的例子" in html, "展示用自編的句子，不用資料集內容"


def test_rule_and_gemma_are_shown_side_by_side(model):
    fake = model(FakeOllama())
    html = run(login("reporter_a")).text
    assert len(fake.posts) == 1, "按一次只叫一次模型"
    section = html.split('id="ai-demo-result"')[1]
    assert "規則版" in section and "Gemma" in section and "TY-PLANT-01" in section
    assert ai_demo.NOTICE in html
    assert 'data-different="true"' in section, "兩邊不一樣的欄位要標出來"
    assert "v2" in section


def test_model_not_running_shows_ai_not_started_and_keeps_the_rule_result(model):
    model(FakeOllama(down=True))
    html = run(login("reporter_a")).text
    assert "AI 未啟動" in html
    assert "TY-PLANT-01" in html.split('id="ai-demo-result"')[1], "規則版照樣有結果"


def test_invalid_model_output_is_shown_not_used(model):
    model(FakeOllama(content="這不是 JSON"))
    html = run(login("reporter_a")).text
    assert "輸出不合格" in html
    assert 'data-ai-fields="true"' not in html, "不合格的輸出不當成欄位顯示"


def test_rejected_values_are_listed(model):
    model(FakeOllama(content=json.dumps(ai_output(asset_id="RTU-99"), ensure_ascii=False)))
    html = run(login("reporter_a")).text
    assert "asset_id: 不在名冊" in html


def test_prompt_v1_can_be_chosen(model):
    fake = model(FakeOllama())
    html = run(login("reporter_a"), prompt="v1").text
    assert fake.posts[0][0]["messages"][0]["content"].startswith("你是企業內部報修平台")
    assert "提示詞 v1" in html


@pytest.mark.parametrize("text", ["", "   ", "字" * (ai_demo.MAX_TEXT_CHARS + 1)], ids=["empty", "spaces", "too_long"])
def test_empty_or_too_long_text_is_refused_without_calling_the_model(model, text):
    fake = model(FakeOllama())
    response = run(login("reporter_a"), text=text)
    assert response.status_code == 400
    assert "請輸入報修文字" in response.text or f"最多 {ai_demo.MAX_TEXT_CHARS} 字" in response.text
    assert fake.posts == []


def test_unknown_prompt_version_is_refused(model):
    fake = model(FakeOllama())
    assert run(login("reporter_a"), prompt="v9").status_code == 400
    assert fake.posts == []


def test_user_input_is_escaped(model):
    model(FakeOllama())
    html = run(login("reporter_a"), text="<script>alert(1)</script> 桃園一廠 RTU-03 不冷").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_page_is_not_in_api_docs():
    from app.modules.intake.tests.test_pages import app
    assert PAGE not in app.openapi()["paths"]


# ---------- 意外的錯誤（10/17 實測：.env 的 OLLAMA_URL 打錯，錯誤內容帶到設定值）：只顯示錯誤種類 ----------

@pytest.mark.parametrize("error", [http.client.InvalidURL("nonnumeric port: 'SETTING-VALUE'"),
                                   ValueError("not a local url: http://SETTING-VALUE:11434")], ids=["invalid_url", "value_error"])
def test_unexpected_error_shows_only_the_error_type(monkeypatch, error):
    def broken(*args, **kwargs):
        raise error
    monkeypatch.setattr(ai_demo, "compare", broken)
    response = run(login("reporter_a"))
    assert response.status_code == 500
    assert type(error).__name__ in response.text
    assert "SETTING-VALUE" not in response.text, "錯誤內容可能帶到設定值，頁面不能顯示"

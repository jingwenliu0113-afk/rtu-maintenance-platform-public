"""
M1 審查頁（review_app.py）：用自己做的小資料，不碰真的 cases.jsonl。

    pytest app/modules/intake/tests/test_review_app.py -q
"""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from data_factory.common import read_jsonl, write_jsonl

from app.modules.intake import review_app
from app.modules.intake.review_sheet import FIELD_LABELS, LABEL_FIELDS, to_sheet_row
from app.modules.intake.tests.test_review_sheet import FULL_EVIDENCE, make_case


@pytest.fixture
def cases(tmp_path: Path) -> Path:
    path = tmp_path / "cases.jsonl"
    write_jsonl(path, [make_case("M1-001", "development"), make_case("M1-002", "validation"),
                       make_case("M1-003", "validation")])
    return path


@pytest.fixture
def client(cases: Path) -> TestClient:
    return TestClient(review_app.create_app(cases, "validation"))


def row_of(cases: Path, case_id: str) -> dict:
    return next(r for r in read_jsonl(cases) if r["evaluation_case_id"] == case_id)


def form_for(cases: Path, case_id: str, **changes: str) -> dict:
    """頁面送出的表單：欄位名稱跟審查表一樣。勾選框沒勾就不會送出。"""
    data = {k: v for k, v in to_sheet_row(row_of(cases, case_id)).items() if v != ""}
    data.update(changes)
    return {k: v for k, v in data.items() if v is not None}


def test_list_shows_only_the_chosen_split(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "M1-002" in page.text and "M1-003" in page.text
    assert "M1-001" not in page.text, "只列這次指定的 split"


def test_case_page_shows_conversation_and_current_answer(client):
    page = client.get("/case/M1-002")
    assert page.status_code == 200
    assert "一廠 RTU-01 送風不冷" in page.text
    assert 'value="送風不冷，室內變得很悶"' in page.text


def test_case_from_another_split_cannot_be_opened(client):
    assert client.get("/case/M1-001").status_code == 404


def test_confirming_writes_approved_and_goes_to_the_next_pending_case(client, cases):
    response = client.post("/case/M1-002", data=form_for(cases, "M1-002", 已確認="V", 核對者="士軒",
                                                         證據片段=FULL_EVIDENCE),
                           follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/case/M1-003"
    review = row_of(cases, "M1-002")["manual_review"]
    assert (review["status"], review["reviewer"]) == ("approved", "士軒")


def test_checkbox_lists_are_joined(client, cases):
    """缺漏欄位、有矛盾是勾選框：同一個名字送好幾個值。"""
    data = form_for(cases, "M1-002")
    data["缺漏欄位"] = ["開始時間", "安全疑慮"]
    client.post("/case/M1-002", data=data, follow_redirects=False)
    assert row_of(cases, "M1-002")["ground_truth"]["missing_fields"] == ["observed_at", "safety_concern"]


def test_problem_is_shown_and_nothing_is_written(client, cases):
    before = cases.read_bytes()
    response = client.post("/case/M1-002", data=form_for(cases, "M1-002", 已確認="V"))
    assert response.status_code == 422
    assert "要填核對者" in response.text
    assert cases.read_bytes() == before


def test_split_cannot_be_changed_from_the_form(client, cases):
    before = cases.read_bytes()
    response = client.post("/case/M1-002", data=form_for(cases, "M1-002", split="development"))
    assert response.status_code == 422 and "不能改" in response.text
    assert cases.read_bytes() == before


def test_saving_without_confirming_keeps_it_pending(client, cases):
    client.post("/case/M1-002", data=form_for(cases, "M1-002", 影響程度="medium"), follow_redirects=False)
    row = row_of(cases, "M1-002")
    assert row["ground_truth"]["fields"]["impact_level"] == "medium"
    assert row["manual_review"]["status"] == "pending"


def test_reporter_words_can_be_picked_without_the_role_label(client):
    """
    證據要逐字是報修人講的話：報修人那幾句另外包起來給「選取 → 加入證據」用，
    「報修人：」這幾個字不在裡面（選整句也不會被選進去）；客服講的不能選。
    """
    page = client.get("/case/M1-002").text
    assert '<span class="said" data-said>一廠 RTU-01 送風不冷，今天早上開始的，還可以忍受</span>' in page
    assert "data-said>現場有焦味嗎？" not in page, "客服講的不能當證據"


def test_every_evidence_field_has_a_pick_button(client):
    page = client.get("/case/M1-002").text
    for label in FIELD_LABELS.values():
        assert f'data-evidence-label="{label}"' in page


def test_page_checks_evidence_with_the_same_field_names_as_saving(client):
    """頁面上的即時檢查認得的欄位名稱，要跟存檔時（review_sheet.LABEL_FIELDS）一樣，不然會說對卻存不進去。"""
    page = client.get("/case/M1-002").text
    raw = re.search(r'<script type="application/json" id="evidence-labels">(.*?)</script>', page, re.S).group(1)
    assert json.loads(raw) == sorted(LABEL_FIELDS)


def test_lines_made_by_the_pick_buttons_are_accepted(client, cases):
    """按鈕加的一行是「欄位：選取的字」：選報修人一句裡的一段，存檔時要過得了證據檢查。"""
    said = make_case()["generation"]["conversation"][0]["text"]
    picks = {"地點": "一廠", "設備編號": "RTU-01", "症狀": "送風不冷", "影響程度": "還可以忍受"}
    assert all(text in said for text in picks.values())
    evidence = "\n".join(f"{label}：{text}" for label, text in picks.items())
    response = client.post("/case/M1-002", data=form_for(cases, "M1-002", 已確認="V", 核對者="士軒", 證據片段=evidence),
                           follow_redirects=False)
    assert response.status_code == 303
    assert row_of(cases, "M1-002")["ground_truth"]["evidence"]["symptom_summary"] == ["送風不冷"]


def test_listens_only_on_this_computer():
    """只在本機開：展示用的伺服器、別人的電腦都看不到 holdout。"""
    assert review_app.HOST == "127.0.0.1"

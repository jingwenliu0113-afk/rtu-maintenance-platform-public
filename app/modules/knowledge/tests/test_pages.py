"""
M4 第 5 步｜頁面測試（契約 docs/04 第 7 節）

- /demo/knowledge：只有主管、技師能用；看得到文件與索引版本、範例問題、上游資料標「尚未人工確認」、之前的查詢；
  一般使用者頁面沒有上傳或重新索引的按鈕；技師只選得到指派給自己的案件
- 原文段落頁：完整原文、PDF 頁碼、章節，連到 PDF 的那一頁（不是文件首頁）
- 原文段落頁帶 index_version 時只開那個版本的段落（引用固定在回答建立時的索引版本）
- PDF：只開核准的文件，而且檔案的 SHA-256 要跟清冊一樣；這台電腦沒有 PDF、或檔案換過時說明原因

用合成的迷你手冊，不是真的手冊。需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest app/modules/knowledge -q
"""

import csv
import hashlib
from uuid import uuid4

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import web
from app.common import db
from app.common.auth import install_demo_login
from app.common.auth import router as login_router
from app.common.errors import register_error_handlers
from app.modules.knowledge import index, pages
from app.modules.knowledge.pages import pages as knowledge_pages
from app.modules.knowledge.router import router
from app.modules.knowledge.tests.synthetic_corpus import GUIDE, write_corpus

m4_app = FastAPI()
register_error_handlers(m4_app)
install_demo_login(m4_app)
web.install_web(m4_app)
m4_app.include_router(login_router)
m4_app.include_router(router)
m4_app.include_router(knowledge_pages)

CHUNK = f"{GUIDE}-p010-c01"
PDF_BYTES = b"%PDF-1.4 synthetic"
PDF_SHA256 = hashlib.sha256(PDF_BYTES).hexdigest()


@pytest.fixture(autouse=True)
def corpus(use_test_database, tmp_path, monkeypatch):
    """合成迷你手冊建好索引；清冊和 PDF 資料夾都指到暫存資料夾。"""
    chunks_path, release_dir = write_corpus(tmp_path / "corpus")
    monkeypatch.setattr(index, "DEFAULT_CHUNKS", chunks_path)
    monkeypatch.setattr(index, "RELEASE_DIR", release_dir)
    monkeypatch.setattr(pages, "SOURCES_DIR", tmp_path / "pdfs")
    index.build_index("test")
    return release_dir


def login(account_id):
    browser = TestClient(m4_app)
    assert browser.post("/api/v1/demo/session", json={"account_id": account_id}).status_code == 200
    return browser


def new_case(state="PENDING_ANALYSIS", assignee=None):
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id) VALUES (%s, %s, 'reporter_a')", (case_id, state))
        conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, model_version) "
                     "VALUES (%s, %s, 'oa_damper_stuck', 0.87, 'test-model')", (str(uuid4()), case_id))
        if assignee:
            conn.execute("INSERT INTO work_orders (work_order_id, case_id, created_by, data) "
                         "VALUES (%s, %s, 'supervisor_a', jsonb_build_object('assignee_id', %s::text))",
                         (str(uuid4()), case_id, assignee))
    return case_id


def test_page_needs_supervisor_or_technician():
    assert TestClient(m4_app).get("/demo/knowledge").status_code == 401
    for account_id in ("reporter_a", "auditor", "admin"):
        assert login(account_id).get("/demo/knowledge").status_code == 403


def test_page_shows_versions_examples_and_no_admin_buttons():
    html = login("supervisor_a").get("/demo/knowledge").text
    version = yaml.safe_load((index.RELEASE_DIR / "rag_manifest.yaml").read_text(encoding="utf-8"))["index_version"]
    assert version in html
    assert "Synthetic RTU Service Guide (test only)" in html and "2026-01" in html
    assert "先在左邊選擇案件" in html
    # 一般使用者頁面不能有上傳或重新索引（docs/04 第 7 節）
    assert 'type="file"' not in html and "/knowledge/reindex" not in html


def test_selected_case_shows_upstream_marked_unconfirmed_and_previous_answers():
    browser = login("supervisor_a")
    case_id = new_case()
    browser.post(f"/api/v1/cases/{case_id}/knowledge-queries", json={"query": "外氣風門卡住要檢查什麼？"})
    html = browser.get(f"/demo/knowledge?case_id={case_id}").text
    assert "尚未人工確認" in html
    assert "oa_damper_stuck" in html and "0.87" in html
    assert 'id="query-form"' in html
    assert "外氣風門卡住時，依手冊要檢查哪些項目？" in html  # 範例問題
    assert "js-load-answer" in html  # 之前的查詢可以再打開
    assert "AI 版（混合檢索＋重新排序＋Gemma 4）" in html


def test_hidden_or_unknown_case_shows_message_not_data():
    hidden = new_case()
    html = login("technician_a").get(f"/demo/knowledge?case_id={hidden}").text
    assert "找不到這個案件" in html
    assert 'id="query-form"' not in html and "oa_damper_stuck" not in html


def test_technician_only_sees_assigned_cases():
    mine, other = new_case("IN_PROGRESS", assignee="technician_a"), new_case("IN_PROGRESS", assignee="technician_b")
    html = login("technician_a").get("/demo/knowledge").text
    assert mine[:8] in html and other[:8] not in html


def test_user_text_is_not_rendered_as_html():
    browser = login("supervisor_a")
    case_id = new_case()
    browser.post(f"/api/v1/cases/{case_id}/knowledge-queries", json={"query": "<script>alert(1)</script> 外氣風門"})
    html = browser.get(f"/demo/knowledge?case_id={case_id}").text
    assert "<script>alert(1)</script>" not in html


def test_chunk_page_shows_text_page_and_section():
    html = login("technician_a").get(f"/demo/knowledge/chunks/{GUIDE}/{CHUNK}").text
    assert "The controller compares the commanded outdoor air damper position" in html
    assert "PDF 第 10 頁" in html and "Outdoor Air Damper Fault Detection" in html
    assert "這台電腦沒有這份手冊的 PDF" in html  # 暫存資料夾裡沒有 PDF


def test_chunk_page_links_to_the_pdf_page(tmp_path, corpus):
    (tmp_path / "pdfs").mkdir()
    (tmp_path / "pdfs" / "guide.pdf").write_bytes(PDF_BYTES)
    set_local_filename(corpus, GUIDE, "guide.pdf", PDF_SHA256)
    html = login("auditor").get(f"/demo/knowledge/chunks/{GUIDE}/{CHUNK}").text
    assert f"/demo/knowledge/documents/{GUIDE}/pdf#page=10" in html


def test_unknown_chunk_page_is_404():
    assert login("supervisor_a").get(f"/demo/knowledge/chunks/{GUIDE}/{GUIDE}-p999-c01").status_code == 404


def test_chunk_page_opens_the_index_version_in_the_link():
    browser = login("supervisor_a")
    with db.connect() as conn:
        version = index.active_version(conn)
    pinned = browser.get(f"/demo/knowledge/chunks/{GUIDE}/{CHUNK}?index_version={version}")
    assert pinned.status_code == 200 and version in pinned.text
    other = browser.get(f"/demo/knowledge/chunks/{GUIDE}/{CHUNK}?index_version=rtu-kb-v1-00000000")
    assert other.status_code == 404  # 那個版本沒有這段，不會改開別的版本


def set_local_filename(release_dir, document_id, filename, sha256=None):
    """把合成清冊裡某份文件的 PDF 檔名改成 filename（有給 sha256 就一起改），其他文件指到不存在的檔案。"""
    path = release_dir / "document_manifest.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        row["local_filename"] = filename if row["document_id"] == document_id else "missing.pdf"
        if sha256 and row["document_id"] == document_id:
            row["sha256"] = sha256
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def test_pdf_opens_inline_for_approved_document(tmp_path, corpus):
    (tmp_path / "pdfs").mkdir()
    (tmp_path / "pdfs" / "guide.pdf").write_bytes(PDF_BYTES)
    set_local_filename(corpus, GUIDE, "guide.pdf", PDF_SHA256)
    response = login("technician_a").get(f"/demo/knowledge/documents/{GUIDE}/pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline")


def test_pdf_missing_or_unapproved_explains_why(corpus):
    set_local_filename(corpus, GUIDE, "guide.pdf")  # 清冊有，但這台電腦沒有檔案
    browser = login("supervisor_a")
    missing = browser.get(f"/demo/knowledge/documents/{GUIDE}/pdf")
    assert missing.status_code == 404 and "這台電腦上沒有這份手冊的 PDF" in missing.text
    assert browser.get("/demo/knowledge/documents/NOT-IN-MANIFEST/pdf").status_code == 404


def test_pdf_with_different_sha256_is_not_offered(tmp_path, corpus):
    """檔案在，但 SHA-256 跟清冊不一樣（換過檔案，頁碼可能對不上引用）：不提供 PDF 連結、也不給開。"""
    (tmp_path / "pdfs").mkdir()
    (tmp_path / "pdfs" / "guide.pdf").write_bytes(PDF_BYTES)
    set_local_filename(corpus, GUIDE, "guide.pdf")  # 清冊還是合成的 a…a，對不上
    browser = login("supervisor_a")
    assert browser.get(f"/demo/knowledge/documents/{GUIDE}/pdf").status_code == 404
    chunk_html = browser.get(f"/demo/knowledge/chunks/{GUIDE}/{CHUNK}").text
    assert "/pdf#page=" not in chunk_html and "檔案跟清冊記的不一樣" in chunk_html
    assert GUIDE not in browser.get("/demo/knowledge").text.split('id="knowledge-config"')[1].split("</script>")[0]


def test_pdf_needs_login():
    assert TestClient(m4_app).get(f"/demo/knowledge/documents/{GUIDE}/pdf").status_code == 401

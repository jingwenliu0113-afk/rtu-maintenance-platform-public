"""
M4 第 4 步｜建索引與術語對照的測試

建索引前的核對：文件沒核准、切段落用的 PDF 跟清冊不一樣、段落被改過，都要擋下，不寫進資料庫。
版本：同一組段落只有一個版本號；段落一變就是新版本，舊版本留著（舊回答的引用開得回原文）。
術語對照：中文問題轉成手冊用的英文說法，長的詞先比對。

建索引的測試需要資料庫在跑（docker compose up -d）；用的是 _test 資料庫。
    pytest app/modules/knowledge -q
"""

import json

import pytest

from app.common import db
from app.modules.knowledge import glossary, index, store
from app.modules.knowledge.tests.synthetic_corpus import GUIDE, PASSAGES, write_corpus


# ---------- 術語對照（不需要資料庫） ----------

def test_longer_chinese_terms_win():
    """「外氣風門」整個比對到，不會再多算一次「風門」「外氣」。"""
    phrases = glossary.expand("外氣風門卡住")
    assert phrases[:3] == ["outdoor air damper", "outside air damper", "OA damper"]
    assert "stuck" in phrases
    assert "damper" not in phrases and "outdoor air" not in phrases


def test_codes_and_english_in_query_are_kept():
    phrases = glossary.expand("RTRM 顯示 E-15，J6-10 量到 PULSING")
    assert {"RTRM", "E-15", "J6-10", "PULSING"} <= set(phrases)


def test_query_without_manual_terms_expands_to_nothing():
    assert glossary.expand("今天天氣如何？") == []


def test_every_glossary_entry_has_chinese_and_english():
    for chinese, english in glossary.TERMS:
        assert chinese and english
        assert all(word.strip() for word in chinese + english)


# ---------- 建索引（需要資料庫） ----------

@pytest.fixture
def clean(use_test_database):
    """每個測試都從空的測試資料庫開始。"""


def versions():
    with db.connect() as conn:
        return conn.execute("SELECT index_version, is_active, chunk_count FROM knowledge_index_versions "
                            "ORDER BY created_at").fetchall()


def test_build_writes_documents_and_chunks(clean, tmp_path):
    chunks_path, release_dir = write_corpus(tmp_path)
    result = index.build_index("test", chunks_path, release_dir)
    assert result["created"] and result["chunk_count"] == len(PASSAGES)
    with db.connect() as conn:
        assert index.active_version(conn) == result["index_version"]
        titles = dict(conn.execute("SELECT document_id, document_version FROM knowledge_documents").fetchall())
        chunk = store.read_chunk(conn, GUIDE, f"{GUIDE}-p010-c01")
    assert titles[GUIDE] == "2026-01"
    assert chunk["page"] == 10 and chunk["index_active"]


def test_same_chunks_twice_keep_one_version(clean, tmp_path):
    chunks_path, release_dir = write_corpus(tmp_path)
    first = index.build_index("test", chunks_path, release_dir)
    again = index.build_index("test", chunks_path, release_dir)
    assert (first["created"], again["created"]) == (True, False)
    assert versions() == [(first["index_version"], True, len(PASSAGES))]


def test_changed_chunks_make_new_version_and_keep_old_one(clean, tmp_path):
    """段落一變就是新版本；舊版本的段落留著，但只有新版本在使用中。"""
    old = index.build_index("test", *write_corpus(tmp_path / "old"))["index_version"]
    changed = PASSAGES[:-1] + [(PASSAGES[-1][0], 4, "Another Section", "Another Section\nA different synthetic note.")]
    new = index.build_index("test", *write_corpus(tmp_path / "new", changed))["index_version"]
    assert old != new
    assert [(version, active) for version, active, _ in versions()] == [(old, False), (new, True)]
    with db.connect() as conn:
        old_only = store.read_chunk(conn, PASSAGES[-1][0], f"{PASSAGES[-1][0]}-p003-c01")
        shared = store.read_chunk(conn, GUIDE, f"{GUIDE}-p010-c01")
    assert (old_only["index_version"], old_only["index_active"]) == (old, False)  # 舊回答引用的段落還開得到
    assert (shared["index_version"], shared["index_active"]) == (new, True)       # 兩版都有時用使用中的


def test_unapproved_document_is_refused(clean, tmp_path):
    with pytest.raises(index.IndexSourceError, match="還沒核准"):
        index.build_index("test", *write_corpus(tmp_path, approved=False))
    assert versions() == []


def test_pdf_changed_after_chunking_is_refused(clean, tmp_path):
    chunked_from = {GUIDE: "c" * 64, "TEST-DATASET-NOTE": "b" * 64}
    with pytest.raises(index.IndexSourceError, match="切段落時用的 PDF"):
        index.build_index("test", *write_corpus(tmp_path, chunked_from=chunked_from))
    assert versions() == []


def test_edited_chunk_text_is_refused(clean, tmp_path):
    chunks_path, release_dir = write_corpus(tmp_path)
    lines = chunks_path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["text"] += " (edited)"
    chunks_path.write_text("\n".join([json.dumps(tampered)] + lines[1:]) + "\n", encoding="utf-8")
    with pytest.raises(index.IndexSourceError, match="雜湊對不上"):
        index.build_index("test", chunks_path, release_dir)


def test_chunks_not_matching_rag_manifest_are_refused(clean, tmp_path):
    chunks_path, release_dir = write_corpus(tmp_path)
    lines = chunks_path.read_text(encoding="utf-8").splitlines()
    chunks_path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")  # 少了一段
    with pytest.raises(index.IndexSourceError, match="rag_manifest"):
        index.build_index("test", chunks_path, release_dir)


def test_missing_chunk_file_explains_what_to_run(tmp_path):
    with pytest.raises(index.IndexSourceError, match="build_chunks"):
        index.load_sources(tmp_path / "missing.jsonl", tmp_path)

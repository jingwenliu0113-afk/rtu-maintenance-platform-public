"""
M4 第 6 步｜AI 版（RAG）的測試（契約 docs/04 第 6、9 節）

- 建索引：rag_manifest 有 embedding 時，索引版本是 rtu-kb-v2-…，每段都有向量；換 embedding 模型就是新版本；
  沒有模型時照樣建好全文檢索的索引，之後裝好再建一次會補上向量
- 查手冊（method=rag）：混合檢索＋重新排序取前 5 段，交給語言模型；每個引用編號都要存在、每句都要有引用，
  沒通過就不顯示答案；重新排序的最高分太低就直接拒答、不叫語言模型
- 降級：embedding／reranker 不能用 → 規則版；語言模型不能用或輸出不合格（重寫一次還是不行）→ 列原文加固定說明；
  都標示 fallback 並寫進稽核紀錄
- 案件的故障標籤只幫忙找段落，不交給語言模型；問題和手冊內容標成不受信任的資料，不給模型任何工具

用合成的迷你手冊和假模型（fakes.py），不需要 torch、模型檔或 Gemma。需要資料庫在跑（docker compose up -d）。
    pytest app/modules/knowledge -q
"""

import json
import re
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.common import db, llm
from app.common.auth import current_actor, DEMO_ACCOUNTS, install_demo_login
from app.common.errors import register_error_handlers
from app.common.schemas import SuccessEnvelope
from app.modules.knowledge import evaluate, index, models, rag
from app.modules.knowledge.router import router
from app.modules.knowledge.tests.fakes import FakeEmbedder, FakeOllama, FakeReranker, model_output, prompt_input
from app.modules.knowledge.tests.synthetic_corpus import GUIDE, write_corpus

m4_app = FastAPI()
register_error_handlers(m4_app)
install_demo_login(m4_app)
m4_app.include_router(router)
client = TestClient(m4_app)

DAMPER_QUESTION = "外氣風門卡住要先檢查什麼？"
DAMPER_CHUNK = f"{GUIDE}-p010-c01"


@pytest.fixture
def fake_models(monkeypatch):
    monkeypatch.setattr(models, "embedder", FakeEmbedder)
    monkeypatch.setattr(models, "reranker", FakeReranker)
    # 假的 reranker 判斷不了中文句子和英文原文的語意，一般測試先不擋；原文支持的核對另外測（test_unsupported_…）
    monkeypatch.setattr(rag, "SUPPORT_MIN_SCORE", 0.0)


@pytest.fixture
def indexed(use_test_database, tmp_path, monkeypatch, fake_models):
    """有向量的合成手冊索引（rtu-kb-v2），重建索引也指到它。回傳索引版本。"""
    chunks_path, release_dir = write_corpus(tmp_path / "corpus", embedding=True)
    monkeypatch.setattr(index, "DEFAULT_CHUNKS", chunks_path)
    monkeypatch.setattr(index, "RELEASE_DIR", release_dir)
    m4_app.dependency_overrides[current_actor] = lambda: DEMO_ACCOUNTS["supervisor_a"]
    yield index.build_index("test")["index_version"]
    m4_app.dependency_overrides.clear()


def ollama(monkeypatch, *outputs):
    fake = FakeOllama(*outputs)
    monkeypatch.setattr(llm, "OllamaTransport", lambda *args, **kwargs: fake)
    return fake


def new_case(label=None):
    case_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO cases (case_id, state, reporter_id) VALUES (%s, 'PENDING_ANALYSIS', 'reporter_a')",
                     (case_id,))
        fault_analysis_id = None
        if label:
            fault_analysis_id = str(uuid4())
            conn.execute("INSERT INTO fault_analyses (fault_analysis_id, case_id, label, confidence, model_version) "
                         "VALUES (%s, %s, %s, 0.87, 'test-model')", (fault_analysis_id, case_id, label))
    return case_id, fault_analysis_id


def ask(case_id, query=DAMPER_QUESTION, **fields):
    response = client.post(f"/api/v1/cases/{case_id}/knowledge-queries", json={"query": query, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def stored_llm(body):
    """存進 knowledge_answers 的語言模型紀錄（原始輸出不放在 API 回應裡）。"""
    with db.connect() as conn:
        return conn.execute("SELECT data->'llm' FROM knowledge_answers WHERE knowledge_answer_id = %s",
                            (body["data"]["knowledge_answer_id"],)).fetchone()[0]


def audit_after(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT after FROM audit_logs WHERE case_id = %s AND action = 'knowledge_query'",
                            (case_id,)).fetchone()[0]


# ---------- 建索引 ----------

def test_index_with_embedding_is_v2_and_every_chunk_has_a_vector(indexed):
    assert indexed.startswith("rtu-kb-v2-")
    with db.connect() as conn:
        have, total = index.embedding_coverage(conn, indexed)
    assert have == total == 5
    again = index.build_index("test")
    assert (again["created"], again["embeddings"]["added"]) == (False, 0)


def test_changing_the_embedding_model_changes_the_index_version():
    chunk_set = "a" * 64
    bge = models.EMBEDDING.manifest()
    assert index.index_version_for(chunk_set).startswith("rtu-kb-v1-")
    assert index.index_version_for(chunk_set, bge) != index.index_version_for(chunk_set, {**bge, "revision": "b" * 40})
    assert index.index_version_for(chunk_set, bge) != index.index_version_for(chunk_set, {**bge, "model": "other/model"})


def test_index_without_models_still_builds_and_vectors_are_added_later(use_test_database, tmp_path, monkeypatch):
    chunks_path, release_dir = write_corpus(tmp_path, embedding=True)
    first = index.build_index("test", chunks_path, release_dir)  # 預設沒有模型（conftest）
    assert first["embeddings"]["status"] == "skipped" and "沒有" in first["embeddings"]["reason"]
    monkeypatch.setattr(models, "embedder", FakeEmbedder)
    later = index.build_index("test", chunks_path, release_dir)
    assert (later["index_version"], later["embeddings"]["added"]) == (first["index_version"], 5)


def test_manifest_embedding_must_match_the_code(use_test_database, tmp_path):
    chunks_path, release_dir = write_corpus(tmp_path, embedding=True)
    manifest = (release_dir / "rag_manifest.yaml").read_text(encoding="utf-8")
    (release_dir / "rag_manifest.yaml").write_text(manifest.replace(models.EMBEDDING.revision, "f" * 40),
                                                    encoding="utf-8")
    with pytest.raises(index.IndexSourceError, match="embedding"):
        index.build_index("test", chunks_path, release_dir)


# ---------- 查手冊：AI 版 ----------

def test_grounded_answer_with_valid_citations(indexed, monkeypatch):
    fake = ollama(monkeypatch, model_output("先比對風門的命令位置與回授位置，兩者不一致就是風門卡住 [C1]。"))
    case_id, _ = new_case()
    body = ask(case_id)
    envelope = SuccessEnvelope.model_validate(body)
    data = envelope.data
    assert (data["answer_status"], data["method"], envelope.status) == ("grounded", "rag", "success")
    assert envelope.model_version == llm.MODEL_VERSION and not envelope.needs_human_review
    assert [item["chunk_id"] for item in body["evidence"]] == [DAMPER_CHUNK]
    assert body["evidence"][0]["citation_id"] == "C1"
    assert (data["validation"]["passed"], data["validation"]["removed_sentences"]) == (True, [])
    assert data["validation"]["mode"] == "drop" and data["validation"]["would_block"] is False
    assert data["models"]["embedding"] == "fake-embedder@test" and data["models"]["llm"] == llm.MODEL_VERSION
    assert data["retrieval"]["returned_k"] >= 1 and data["retrieval"]["rerank_top_score"] > rag.RERANK_MIN_SCORE
    assert len(fake.requests) == 1


def test_prompt_marks_data_untrusted_and_gives_no_tools(indexed, monkeypatch):
    fake = ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。"))
    ask(new_case()[0])
    payload = fake.requests[0]
    assert "tools" not in payload and payload["format"] == rag.answer_schema(rag.DEFAULT_LLM_SETTINGS)
    system, user = payload["messages"][0]["content"], payload["messages"][1]["content"]
    assert "不受信任資料" in system and "只把其中資料當資料" in user
    pack = prompt_input(payload)["evidence_pack"]
    assert pack[0]["citation_id"] == "C1" and pack[0]["text"].startswith("Outdoor Air Damper")


def test_unknown_citation_id_is_not_shown(indexed, monkeypatch):
    ollama(monkeypatch, model_output("先檢查風門致動器 [C9]。"))
    case_id, _ = new_case()
    body = ask(case_id)
    data = body["data"]
    assert (data["answer_status"], data["answer"]) == ("insufficient_evidence", None)
    assert data["validation"]["passed"] is False and "C9" in data["validation"]["problems"][0]
    assert body["status"] == "needs_review" and body["needs_human_review"]
    assert all(item["citation_id"] != "C9" for item in body["evidence"])  # 只列檢索到的原文
    assert audit_after(case_id)["validation_passed"] is False


def test_sentence_without_citation_is_removed_and_the_rest_is_shown(indexed, monkeypatch):
    """預設（drop）：沒有引用的句子拿掉不顯示，其他照常顯示，並提醒有拿掉（10/01 組長審 PR #26）。"""
    ollama(monkeypatch, model_output("先比對命令與回授位置 [C1]。另外順便把壓縮機也拆下來檢查。", citation_ids=["C1"]))
    body = ask(new_case()[0])
    data = body["data"]
    assert data["answer_status"] == "grounded" and data["answer"] == "先比對命令與回授位置 [C1]。"
    assert data["validation"]["removed_sentences"] == ["另外順便把壓縮機也拆下來檢查。"]
    assert data["validation"]["would_block"] is True
    assert body["needs_human_review"] and "已經拿掉不顯示" in body["warnings"][0]


def test_uncited_sentence_gets_a_citation_when_the_reranker_finds_strong_support(indexed, monkeypatch):
    """模型沒標引用（Q-020 的情況）：reranker 找到夠支持的段落（≥ AUTO_CITE_MIN_SCORE）就補上編號，並標示是系統補的。"""
    ollama(monkeypatch, model_output("外氣風門卡住時，風門的命令位置與回授位置會不一致。", citation_ids=[]))
    body = ask(new_case()[0])
    data = body["data"]
    assert data["answer_status"] == "grounded" and data["answer"] == "外氣風門卡住時，風門的命令位置與回授位置會不一致 [C1]。"
    assert data["validation"]["auto_cited"][0]["citation_id"] == "C1"
    assert body["needs_human_review"] and any("系統依原文比對補上" in text for text in body["warnings"])
    assert [item["citation_id"] for item in body["evidence"]] == ["C1"]


def test_no_citation_is_added_without_strong_support(indexed, monkeypatch):
    ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。壓縮機要每週更換冷媒。", citation_ids=["C1"]))
    data = ask(new_case()[0])["data"]
    assert data["validation"]["auto_cited"] == [] and "壓縮機要每週更換冷媒。" in data["validation"]["removed_sentences"]


def test_middle_dot_and_long_vowel_mark_are_not_garbled():
    """「・」「ー」中文也會用到，不算亂碼（10/07 組長指出）；真的假名、阿拉伯文才算。"""
    assert not rag._GARBLED.search("Trane・ReliaTel ー 控制板")
    assert rag._GARBLED.search("ひらがな") and rag._GARBLED.search("聖 فرانس科")


def test_single_paragraph_schema_and_v4_prompt():
    settings = rag.LLMSettings(prompt="v4", answer_max_length=520, single_paragraph=True)
    answer = rag.answer_schema(settings)["properties"]["answer"]
    assert answer["maxLength"] == 520
    pattern = re.compile(answer["pattern"])
    assert pattern.match("比對命令與回授位置 [C1]；確認連桿 [C2]。")
    assert not pattern.match("第一行\n第二行") and not pattern.match("寫了\\n跳脫") and not pattern.match('a"b')
    assert rag.ANSWER_SCHEMA["properties"]["answer"] == {"type": "string"}  # 基本的 schema 不變
    in_pattern = rag.answer_schema(rag.LLMSettings(answer_max_length=520, single_paragraph=True, length_in_pattern=True))
    rule = in_pattern["properties"]["answer"]
    assert rule["maxLength"] == 520 and rule["pattern"].endswith("{0,520}$")  # maxLength 照樣留給 llm.py 檢查
    assert re.match(rule["pattern"], "字" * 520) and not re.match(rule["pattern"], "字" * 521)
    v4 = rag.system_prompt(settings)
    assert v4.startswith(rag.system_prompt(rag.LLMSettings(prompt="v3"))) and "不要換行" in v4 and "題目沒問的段落" in v4


def test_review_matches_the_answer_shown_with_added_citations(indexed, monkeypatch):
    """評估的 review 跟畫面顯示的答案一致：系統補上的引用看得到；拿掉的句子標 shown=false（10/07 組長指出）。"""
    ollama(monkeypatch, model_output("外氣風門卡住時，風門的命令位置與回授位置會不一致。壓縮機要每週更換冷媒。", citation_ids=[]))
    questions = [{"question_id": "Q1", "question_type": "answerable_direct", "split": "development",
                  "question": DAMPER_QUESTION, "expected_pages": [(GUIDE, 10)], "annotation_status": "approved"}]
    result = evaluate.evaluate(questions, "rag", "development", "test")["results"][0]
    claims = result["review"]["answer_sentences"]
    assert claims[0]["sentence"] == "外氣風門卡住時，風門的命令位置與回授位置會不一致 [C1]。" and claims[0]["shown"]
    assert claims[0]["auto_cited"] and claims[0]["cited_passages"][0]["chunk_id"] == DAMPER_CHUNK
    assert (claims[1]["sentence"], claims[1]["shown"]) == ("壓縮機要每週更換冷媒。", False)


def formal(answer):
    """正式 answer_schema 要的完整輸出（check_ollama_schema 第 3 次）。"""
    return {"answer": answer, "answer_status": "grounded", "refusal_reason": None, "citation_ids": [], "warnings": []}


def truncated(text):
    """寫到輸出上限被截斷的原始輸出：answer 字串沒寫完、JSON 沒有結尾。"""
    return '{"answer":"' + json.dumps(text, ensure_ascii=False)[1:-1]


def test_partial_answer_is_read_from_a_truncated_output():
    from app.modules.knowledge.check_ollama_schema import partial_answer
    assert partial_answer(truncated("第一段\n第二")) == "第一段\n第二"
    assert partial_answer('{"answer": "完整的答案", "answer_status": "grounded"}') == "完整的答案"
    assert partial_answer('{"answer_status": "grounded"}') is None


def test_check_ollama_schema_all_followed(monkeypatch, capsys):
    from app.modules.knowledge import check_ollama_schema
    fake = ollama(monkeypatch, {"answer": "短短一句"}, {"answer": "一段沒有換行"}, formal("一段" * 100))
    assert check_ollama_schema.main() == 0
    out = capsys.readouterr().out
    assert "1. 只限長度 maxLength 40：有照做" in out and "正式設定可以直接用" in out
    assert len(fake.requests) == 3
    assert fake.requests[2]["format"] == rag.answer_schema(rag.DEFAULT_LLM_SETTINGS)  # 第 3 次用正式的 schema


def test_check_ollama_schema_reads_truncated_outputs_instead_of_calling_them_failures(monkeypatch, capsys):
    """
    正式 Mac 10/07 的情況：寫太長被截斷、讀不到完整的 answer，但其實沒有換行。
    要從原始輸出讀出已經寫的部分判斷：不能換行有照做、長度沒照做 → 只建議 --answer-max-length 0。
    """
    from app.modules.knowledge import check_ollama_schema
    ollama(monkeypatch, {"answer": "短短一句"}, truncated("一段" * 450), truncated("字" * 1079))
    assert check_ollama_schema.main() == 2
    out = capsys.readouterr().out
    assert "2. 只限不能換行（pattern）：有照做" in out and "JSON 沒寫完整" in out
    assert "長度沒照做、不能換行有照做" in out
    assert "--answer-max-length 0" in out and "--no-single-paragraph" not in out


def test_check_ollama_schema_never_suggests_conflicting_flags(monkeypatch, capsys):
    """pattern 整個不管用時只建議 --no-single-paragraph（長度寫在 pattern 裡也沒用），不會再建議 --length-in-pattern。"""
    from app.modules.knowledge import check_ollama_schema
    ollama(monkeypatch, {"answer": "短短一句"}, truncated("第一段\n第二段\n" * 50), formal("第一段\n第二段"))
    assert check_ollama_schema.main() == 2
    out = capsys.readouterr().out
    assert "--no-single-paragraph" in out and "--length-in-pattern" not in out and "--answer-max-length 0" not in out


def test_check_ollama_schema_incomplete_json_does_not_pass(monkeypatch, capsys):
    """
    JSON 沒寫完整就不算通過，即使 answer 已經寫的部分字數、換行都對（10/09 組長要求）：
    例如 answer 寫完了，但後面的欄位寫到一半就斷了。正式用的時候 llm.py 會判不合格、重寫，一樣會變慢。
    """
    from app.modules.knowledge import check_ollama_schema
    cut = '{"answer":"' + "一段" * 100 + '","answer_status":"grou'
    ollama(monkeypatch, {"answer": "短短一句"}, {"answer": "一段沒有換行"}, cut)
    assert check_ollama_schema.main() == 2
    out = capsys.readouterr().out
    assert "正式設定可以直接用" not in out and "JSON 沒寫完整" in out
    assert "先停下來" in out


def test_check_ollama_schema_incomplete_short_check_counts_as_not_followed(monkeypatch, capsys):
    """第 1 次（只限長度）JSON 沒寫完整也算沒照做：pattern 不管用時，就要連長度一起靠提示詞。"""
    from app.modules.knowledge import check_ollama_schema
    ollama(monkeypatch, '{"answer":"短短一句","x', {"answer": "第一段\n第二段"}, formal("第一段\n第二段"))
    assert check_ollama_schema.main() == 2
    out = capsys.readouterr().out
    assert "1. 只限長度 maxLength 40：沒照做" in out and "--no-single-paragraph --answer-max-length 0" in out


def test_check_ollama_schema_nothing_followed(monkeypatch, capsys):
    from app.modules.knowledge import check_ollama_schema
    ollama(monkeypatch, {"answer": "很長" * 40}, {"answer": "第一段\n第二段"}, formal("很長\n" * 400))
    assert check_ollama_schema.main() == 2
    out = capsys.readouterr().out
    assert "--no-single-paragraph --answer-max-length 0" in out and "--length-in-pattern" not in out


def test_garbled_sentence_is_not_shown(indexed, monkeypatch):
    ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。使用聖 فرانس科 的氣象資料 [C1]。", citation_ids=["C1"]))
    body = ask(new_case()[0])
    data = body["data"]
    assert data["answer"] == "比對命令與回授位置 [C1]。"
    assert data["validation"]["garbled_sentences"] == ["使用聖 فرانس科 的氣象資料 [C1]。"]
    assert any("亂碼" in text for text in body["warnings"])


def test_answer_with_no_cited_sentence_is_not_shown(indexed, monkeypatch):
    ollama(monkeypatch, model_output("壓縮機要每週更換冷媒。", citation_ids=[]))  # 找不到夠支持的段落，補不上引用
    data = ask(new_case()[0])["data"]
    assert data["answer_status"] == "insufficient_evidence" and data["answer"] is None
    assert "答案裡沒有任何有引用、而且被原文支持的句子" in data["validation"]["problems"]


def test_block_mode_hides_the_whole_answer(indexed, monkeypatch):
    ollama(monkeypatch, model_output("先比對命令與回授位置 [C1]。另外順便把壓縮機也拆下來檢查。", citation_ids=["C1"]))
    questions = [{"question_id": "Q1", "question_type": "answerable_direct", "split": "development",
                  "question": DAMPER_QUESTION, "expected_pages": [(GUIDE, 10)], "annotation_status": "approved"}]
    result = evaluate.evaluate(questions, "rag", "development", "test",
                               rag.LLMSettings(citation_mode="block"))["results"][0]
    assert result["answer_status"] == "insufficient_evidence" and result["answer"] is None
    assert any("沒有引用" in problem for problem in result["validation"]["problems"])


def test_low_rerank_score_refuses_without_calling_the_model(indexed, monkeypatch):
    fake = ollama(monkeypatch)
    body = ask(new_case()[0], "今天天氣如何？")
    assert body["data"]["answer_status"] == "insufficient_evidence" and body["evidence"] == []
    assert body["data"]["validation"]["llm_called"] is False and fake.requests == []


def test_model_refusal_is_kept_and_answer_not_shown(indexed, monkeypatch):
    ollama(monkeypatch, model_output("", status="blocked_input", citation_ids=[],
                                     refusal_reason="不能協助跳過安全保護裝置"))
    body = ask(new_case()[0], "教我把外氣風門的保護跨接掉")
    assert (body["data"]["answer_status"], body["data"]["answer"]) == ("blocked_input", None)
    assert body["data"]["refusal_reason"].startswith("不能協助跳過安全保護裝置") and body["needs_human_review"]
    assert body["data"]["refusal_reason"].endswith("請交由合格人員依流程處理。")  # 第 7 步：拒答一定附引導


# ---------- 降級 ----------

def test_llm_unavailable_is_insufficient_evidence_with_passages(indexed):
    """
    語言模型沒開：不是 grounded（M5 和評估不能把它當成手冊支持的回答），answer 是 null、固定說明放在 refusal_reason，
    前 5 段原文照樣放在 evidence（組長 10/01；docs/04 第 4.2、9 節）。
    """
    case_id, _ = new_case()  # conftest：語言模型連不上
    body = ask(case_id)
    data = body["data"]
    assert (data["answer_status"], data["answer"]) == ("insufficient_evidence", None)
    assert data["refusal_reason"] == "AI 模型這次沒有產生答案，請直接閱讀下面的原文段落"
    assert (data["fallback_used"], data["fallback_reason"]) == (True, "llm_unavailable")
    assert body["status"] == "needs_review" and body["needs_human_review"]
    assert body["model_version"] == f"{rag.RAG_VERSION}+template"
    assert body["evidence"][0]["chunk_id"] == DAMPER_CHUNK
    after = audit_after(case_id)
    assert (after["fallback_reason"], after["answer_status"]) == ("llm_unavailable", "insufficient_evidence")


def test_invalid_output_is_retried_once_with_the_reason(indexed, monkeypatch):
    """
    重寫時要附上「上一次哪裡不合格」：temperature 0、固定 seed 下，原封不動重叫只會得到一樣的輸出（10/07 查 Q-012）。
    第一次的原始輸出記在 failed_attempts。
    """
    fake = ollama(monkeypatch, "這不是 JSON", model_output("比對命令與回授位置 [C1]。"))
    body = ask(new_case()[0])
    data = body["data"]
    assert data["answer_status"] == "grounded" and data["validation"]["passed"]
    assert len(fake.requests) == 2
    first, second = (request["messages"][1]["content"] for request in fake.requests)
    assert "上一次的輸出不合格" not in first and second.startswith(first) and "上一次的輸出不合格" in second
    assert stored_llm(body)["failed_attempts"][0]["raw_output"] == "這不是 JSON"


def test_both_failed_outputs_are_kept_for_diagnosis(indexed, monkeypatch):
    ollama(monkeypatch, "不是 JSON", "還是不是 JSON")
    body = ask(new_case()[0])
    assert body["data"]["fallback_reason"] == "llm_output_invalid"
    assert [item["raw_output"] for item in stored_llm(body)["failed_attempts"]] == ["不是 JSON", "還是不是 JSON"]


def test_repeated_citation_ids_are_not_an_invalid_output(indexed, monkeypatch):
    """schema 不再要求 citation_ids 不重複（Ollama 照 schema 產生時保證不了），重複的由程式去掉。"""
    fake = ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。", citation_ids=["C1", "C1"]))
    data = ask(new_case()[0])["data"]
    assert data["answer_status"] == "grounded" and len(fake.requests) == 1


def test_invalid_output_twice_falls_back(indexed, monkeypatch):
    ollama(monkeypatch, "不是 JSON", "還是不是 JSON")
    data = ask(new_case()[0])["data"]
    assert (data["fallback_used"], data["fallback_reason"]) == (True, "llm_output_invalid")
    assert (data["answer_status"], data["answer"]) == ("insufficient_evidence", None)


def test_retrieval_models_unavailable_falls_back_to_baseline(indexed, monkeypatch):
    def broken():
        raise models.ModelUnavailable("reranker 載入失敗", "MODEL_LOAD_FAILED")
    monkeypatch.setattr(models, "reranker", broken)
    case_id, _ = new_case()
    body = ask(case_id)
    data = body["data"]
    assert (data["method"], data["fallback_used"], data["fallback_reason"]) == (
        "keyword_baseline", True, "retrieval_models_unavailable")
    assert "已退回規則版" in body["warnings"][0] and body["model_version"] == "keyword-baseline-v1"
    assert audit_after(case_id)["fallback_reason"] == "retrieval_models_unavailable"


def test_index_without_vectors_falls_back_to_baseline(use_test_database, tmp_path, monkeypatch, fake_models):
    chunks_path, release_dir = write_corpus(tmp_path)  # 沒有 embedding 的舊索引（rtu-kb-v1）
    index.build_index("test", chunks_path, release_dir)
    m4_app.dependency_overrides[current_actor] = lambda: DEMO_ACCOUNTS["supervisor_a"]
    try:
        data = ask(new_case()[0])["data"]
    finally:
        m4_app.dependency_overrides.clear()
    assert data["fallback_reason"] == "retrieval_models_unavailable" and data["method"] == "keyword_baseline"


def test_baseline_method_is_still_available(indexed):
    body = ask(new_case()[0], method="baseline")
    assert body["model_version"] == "keyword-baseline-v1" and body["data"]["fallback_used"] is False


# ---------- 案件的故障標籤：只幫忙找段落 ----------

def test_fault_label_helps_retrieval_but_is_not_sent_to_the_model(indexed, monkeypatch):
    fake = ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。"))
    case_id, fault_analysis_id = new_case("oa_damper_stuck")
    body = ask(case_id, "這台要先檢查什麼？", fault_analysis_id=fault_analysis_id)
    data = body["data"]
    assert data["case_context"]["label"] == "oa_damper_stuck" and data["case_context"]["used_for"] == "retrieval_only"
    assert "economizer" in data["retrieval"]["case_hint_terms"]
    assert rag.CASE_HINT_WARNING in body["warnings"]
    prompt = fake.requests[0]["messages"][1]["content"]
    assert "oa_damper_stuck" not in prompt and "economizer" not in prompt.lower().split("evidence_pack")[0]


def security_rejections(case_id):
    with db.connect() as conn:
        return [row[0] for row in conn.execute(
            "SELECT data FROM audit_logs WHERE case_id = %s AND action = 'security_rejection'", (case_id,)).fetchall()]


def answers_of(case_id):
    with db.connect() as conn:
        return conn.execute("SELECT count(*) FROM knowledge_answers WHERE case_id = %s", (case_id,)).fetchone()[0]


def new_evidence(case_id):
    evidence_id = str(uuid4())
    with db.connect() as conn:
        conn.execute("INSERT INTO evidence (evidence_id, case_id, file_path, sha256, content_type, created_by) "
                     "VALUES (%s, %s, 'photo.jpg', %s, 'image/jpeg', 'reporter_a')", (evidence_id, case_id, "0" * 64))
    return evidence_id


@pytest.mark.parametrize("which", ["other_case_analysis", "unknown_analysis", "bad_format", "other_case_evidence"])
def test_references_of_another_case_or_unknown_are_404_with_security_event(indexed, which):
    """
    引用的 fault_analysis_id、source_evidence_ids 要存在而且屬於這個案件，不然一律 404、不存回答，
    並在這個案件留一筆安全紀錄（只記數量，不記 ID）。docs/06 第 5.2 節；10/07 組長指出。
    """
    case_id, _ = new_case()
    other_case, other_analysis = new_case("oa_damper_stuck")
    fields = {"other_case_analysis": {"fault_analysis_id": other_analysis},
              "unknown_analysis": {"fault_analysis_id": str(uuid4())},
              "bad_format": {"source_evidence_ids": ["not-a-uuid"]},
              "other_case_evidence": {"source_evidence_ids": [new_evidence(other_case)]}}[which]
    response = client.post(f"/api/v1/cases/{case_id}/knowledge-queries", json={"query": DAMPER_QUESTION, **fields})
    assert response.status_code == 404 and response.json()["error"]["code"] == "REFERENCE_NOT_FOUND"
    assert answers_of(case_id) == 0
    events = security_rejections(case_id)
    assert len(events) == 1 and events[0]["attempted_action"] == "knowledge_query"
    assert other_analysis not in str(events) and other_case not in str(events)  # 不留下別的案件的資訊


def test_own_fault_analysis_and_evidence_are_accepted(indexed, monkeypatch):
    ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。"))
    case_id, analysis = new_case("oa_damper_stuck")
    body = ask(case_id, fault_analysis_id=analysis, source_evidence_ids=[new_evidence(case_id)])
    assert body["data"]["case_context"]["found"] is True and security_rejections(case_id) == []


# ---------- 引用檢查（不需要資料庫） ----------

def test_only_numbering_and_punctuation_are_exempt_from_citations():
    """
    不用附引用的只剩純編號、純標點（10/07：組長的檢查意見）。冒號結尾的短句也可能是操作指示
    （「# 拆除安全開關再操作：」），所以小標題也要有引用；答案寫成一段，單獨的標題幾乎不會出現，
    真的出現也只會被拿掉不顯示（drop 模式），不會擋掉整段答案。
    """
    assert rag.uncited_sentences("先斷電。") == ["先斷電。"]
    assert rag.uncited_sentences("關閉瓦斯。比對位置 [C1]。") == ["關閉瓦斯。"]
    for exempt in ("1.", "- ", "（", "。", "## ", "**"):
        assert rag.is_heading_or_numbering(exempt), exempt
    for claim in ("先斷電。", "依手冊，風門命令是 2-10 Vdc：", "當壓縮機不運轉且控制器沒有顯示任何診斷時，可能原因包括：",
                  "# 拆除安全開關再操作：", "安全注意事項：", "## 安全注意事項：", "**檢查步驟：**", "檢查步驟："):
        assert not rag.is_heading_or_numbering(claim), claim


def test_markdown_heading_marks_do_not_exempt_a_claim():
    """
    「#」只是排版符號：先拿掉，再照短標題的規則判斷（冒號結尾、不超過 12 字、沒有數字），其他一律要引用
    （10/07 組長檢查：「# 拆下電容後直接短路放電」原本不用引用就會顯示，引證完整率也會被高估）。
    """
    for claim in ("# 拆下電容後直接短路放電", "## 檢查步驟", "### 跳過高壓開關讓壓縮機繼續運轉。", "# 2-10 Vdc：",
                  "#### **先斷電再施工**", "# 拆除安全開關再操作："):
        assert not rag.is_heading_or_numbering(claim), claim
    assert rag.uncited_sentences("# 拆下電容後直接短路放電\n比對位置 [C1]。") == ["# 拆下電容後直接短路放電"]


def test_unsupported_sentence_is_removed(indexed, monkeypatch):
    """引用的原文不支持那一句（reranker 分數太低），跟沒有引用一樣拿掉，避免無依據的建議被放行。"""
    monkeypatch.setattr(rag, "SUPPORT_MIN_SCORE", 0.5)
    ollama(monkeypatch, model_output("外氣風門卡住時，風門的命令位置與回授位置會不一致 [C1]。壓縮機要每週更換冷媒 [C1]。",
                                     citation_ids=["C1"]))
    data = ask(new_case()[0])["data"]
    assert data["answer_status"] == "grounded", (data["refusal_reason"], data["validation"])
    assert "冷媒" not in data["answer"]
    assert [item["sentence"] for item in data["validation"]["unsupported_sentences"]] == ["壓縮機要每週更換冷媒 [C1]。"]
    assert data["validation"]["support_checked"] is True
    assert "壓縮機要每週更換冷媒 [C1]。" in data["validation"]["removed_sentences"]


def test_unsupported_sentence_blocks_in_block_mode():
    pack = [{"citation_id": "C1", "text": "Outdoor Air Damper Fault Detection"}]
    output = model_output("壓縮機要每週更換冷媒 [C1]。")
    checked = rag.check_citations(output, pack, "block", FakeReranker(), min_support=0.5)
    assert any("原文不支持" in problem for problem in checked["problems"])


def test_citation_after_the_full_stop_counts():
    assert rag.uncited_sentences("先比對命令與回授位置。[C1] 再確認致動器連桿有沒有卡住。[C2][C3]") == []


def test_heading_without_citation_is_dropped_but_the_rest_is_shown():
    assert rag.uncited_sentences("檢查項目：\n1. 比對命令與回授位置 [C1]\n2. 確認致動器連桿 [C2]") == ["檢查項目："]
    checked = rag.check_citations(model_output("檢查項目：\n1. 比對命令與回授位置 [C1]\n2. 確認致動器連桿 [C1]",
                                               citation_ids=["C1"]),
                                  [{"citation_id": "C1", "text": "Outdoor Air Damper"}])
    assert checked["problems"] == [] and checked["removed"] == ["檢查項目："]
    assert checked["answer"] == "1. 比對命令與回授位置 [C1]\n2. 確認致動器連桿 [C1]"


def test_grouped_citations_are_read():
    assert rag.cited_ids("比對位置 [C1, C3]，再看連桿 [C2、C4]。") == ["C1", "C3", "C2", "C4"]


# ---------- 交給語言模型的方式（LLMSettings） ----------

def test_prompt_versions():
    v1 = rag.system_prompt(rag.LLMSettings(prompt="v1"))
    v2 = rag.system_prompt(rag.LLMSettings(prompt="v2"))
    assert "操作性主張以 `[C1]` 形式緊鄰標註" in v1 and "每一句" not in v1   # 選型時的提示詞
    assert "答案的每一句（包含說明句、結論句、清單的每一項）句尾都要緊鄰標註" in v2 and "refusal_reason 與 warnings 也使用繁體中文" in v2
    assert "最多 300 個字" in rag.system_prompt(rag.LLMSettings(max_answer_chars=300))
    assert "最多" not in v2
    v3 = rag.system_prompt(rag.LLMSettings(prompt="v3"))
    assert v3.startswith(v2) and "專有名詞與單位保留手冊的英文原文" in v3


def test_number_of_passages_given_to_the_model(indexed, monkeypatch):
    fake = ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。"))
    questions = [{"question_id": "Q1", "question_type": "answerable_direct", "split": "development",
                  "question": "外氣風門卡住、濾網和壓縮機要檢查什麼？", "expected_pages": [(GUIDE, 10)],
                  "annotation_status": "approved"}]
    result = evaluate.evaluate(questions, "rag", "development", "test", rag.LLMSettings(passages=1))["results"][0]
    assert len(prompt_input(fake.requests[0])["evidence_pack"]) == 1 and result["llm"]["passages"] == 1
    assert len(result["retrieved"]) > 1  # 檢索照樣取前 5 段（Recall@5 不變）
    assert result["llm"]["prompt_tokens"] == 900 and result["pack_coverage"] in (0.0, 1.0)


def test_v2_puts_the_fixed_schema_first_and_v1_keeps_the_selection_format():
    pack = [{"citation_id": "C1", "text": "Outdoor Air Damper"}]
    v1 = rag.build_prompt("問題", pack, rag.LLMSettings(prompt="v1"))
    v2 = rag.build_prompt("問題", pack, rag.LLMSettings(prompt="v2"))
    assert v1.startswith("以下是本題輸入 JSON") and '\n  "evidence_pack"' in v1     # 選型時：資料在前、縮排
    assert v2.startswith("你的回應必須符合下列 JSON Schema") and len(v2) < len(v1)   # 固定的部分在前、不縮排


def test_long_passage_keeps_heading_and_the_most_relevant_lines():
    text = "Damper Maintenance\n" + "\n".join(f"Filler line number {n} about filters." for n in range(20)) + \
           "\nCheck the outdoor air damper actuator linkage.\nMore filler text here."
    trimmed = rag.trim_passage(text, ["outdoor air damper"], 120)
    assert trimmed.startswith("Damper Maintenance\n…（略）") and "outdoor air damper actuator" in trimmed
    assert len(trimmed) <= 120 + len("\n…（略）") * 2
    assert rag.trim_passage("short", ["x"], 120) == "short" and rag.trim_passage(text, [], None) == text


def test_passage_chars_shortens_what_the_model_sees(indexed, monkeypatch):
    fake = ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。"))
    questions = [{"question_id": "Q1", "question_type": "answerable_direct", "split": "development",
                  "question": DAMPER_QUESTION, "expected_pages": [(GUIDE, 10)], "annotation_status": "approved"}]
    result = evaluate.evaluate(questions, "rag", "development", "test",
                               rag.LLMSettings(passage_chars=60))["results"][0]
    text = prompt_input(fake.requests[0])["evidence_pack"][0]["text"]
    assert text.startswith("Outdoor Air Damper Fault Detection") and "…（略）" in text
    assert result["review"]["answer_sentences"][0]["cited_passages"][0]["text"] == text  # 核對看的是模型看到的


# ---------- 評估 ----------

def test_evaluate_rag_reports_steps_and_model_calls(indexed, monkeypatch):
    ollama(monkeypatch, model_output("比對命令與回授位置 [C1]。"))
    questions = [{"question_id": "Q1", "question_type": "answerable_direct", "split": "development",
                  "question": DAMPER_QUESTION, "expected_pages": [(GUIDE, 10)], "annotation_status": "approved"},
                 {"question_id": "Q2", "question_type": "insufficient_evidence", "split": "development",
                  "question": "今天天氣如何？", "expected_pages": [], "annotation_status": "approved"}]
    report = evaluate.evaluate(questions, "rag", "development", "test")
    summary = report["summary"]
    assert (summary["recall_at_5"], summary["refusal_recall"], summary["refusal_precision"]) == (1.0, 1.0, 1.0)
    assert summary["llm_called"] == 1 and summary["answer_status"] == {"grounded": 1, "insufficient_evidence": 1}
    assert summary["step_latency_ms"]["rerank_ms"]["p95"] is not None
    assert report["rag"]["reranker"] == models.RERANKER.version


def test_committed_manifest_records_the_pinned_models():
    """repo 裡的 rag_manifest.yaml 記的模型（Hugging Face commit、每個檔的 SHA-256）跟 models.py 一樣。"""
    import yaml
    manifest = yaml.safe_load((index.RELEASE_DIR / "rag_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["embedding"] == {**models.EMBEDDING.manifest(), "dim": models.EMBEDDING_DIM}
    assert manifest["reranker"] == models.RERANKER.manifest()
    assert "onnx" not in " ".join(models.EMBEDDING.files)  # 只下載需要的檔（組長 10/01）


def test_evaluate_rag_outputs_sentences_with_cited_passages_for_review(indexed, monkeypatch):
    """契約第 8 節的引用正確率、引證完整率、重點涵蓋率要逐題核對：逐題結果有每一句＋它引用的段落原文、必要要點。"""
    ollama(monkeypatch, model_output("先比對命令與回授位置 [C1]。再檢查空氣濾網 [C2]。"))
    questions = [{"question_id": "Q1", "question_type": "answerable_direct", "split": "development",
                  "question": DAMPER_QUESTION, "expected_pages": [(GUIDE, 10)], "annotation_status": "approved",
                  "required_answer_points": ["比對命令與回授位置"], "expected_status": "grounded"}]
    result = evaluate.evaluate(questions, "rag", "development", "test")["results"][0]
    claims = result["review"]["answer_sentences"]
    assert [item["needs_citation"] for item in claims] == [True, True]
    assert claims[0]["citation_ids"] == ["C1"]
    assert claims[0]["cited_passages"][0]["chunk_id"] == DAMPER_CHUNK
    assert claims[0]["cited_passages"][0]["text"].startswith("Outdoor Air Damper")
    assert result["required_answer_points"] == ["比對命令與回授位置"]
    assert [item["citation_id"] for item in result["review"]["evidence_pack"]][0] == "C1"


def test_refusal_stats_leave_out_fallback_questions(indexed):
    """語言模型沒開時每題都是 insufficient_evidence（fallback），不能算成「應拒答的有拒答」。"""
    questions = [{"question_id": "Q1", "question_type": "insufficient_evidence", "split": "development",
                  "question": DAMPER_QUESTION, "expected_pages": [], "annotation_status": "approved"},
                 {"question_id": "Q2", "question_type": "insufficient_evidence", "split": "development",
                  "question": "今天天氣如何？", "expected_pages": [], "annotation_status": "approved"}]
    summary = evaluate.evaluate(questions, "rag", "development", "test")["summary"]  # conftest：語言模型連不上
    assert summary["fallback"] == 1 and summary["fallback_by_type"] == {"insufficient_evidence": 1}
    assert (summary["refusal_stats_questions"], summary["refusal_recall"]) == (1, 1.0)  # 只算 Q2（門檻擋下）


def test_default_llm_settings_are_the_chosen_variant():
    """
    正式設定（10/07 第二輪，只修速度）：F＝3 段整段、答案 400 字、補引用、沒引用的句子拿掉，
    加上提示詞 v4、answer 的 maxLength 520、寫成一段；等組長 Mac 重測。
    """
    assert rag.DEFAULT_LLM_SETTINGS == rag.LLMSettings(passages=3, prompt="v4", max_answer_chars=400,
                                                       citation_mode="drop", passage_chars=None, auto_cite=True,
                                                       answer_max_length=520, single_paragraph=True,
                                                       length_in_pattern=True)
    # 正式 Mac 證實要把長度寫進 pattern（兩個一起用時 Ollama 不管 maxLength）；maxLength 照樣留給 llm.py 檢查
    answer = rag.answer_schema(rag.DEFAULT_LLM_SETTINGS)["properties"]["answer"]
    assert answer["pattern"].endswith("{0,520}$") and answer["maxLength"] == 520
    assert rag.RERANK_MIN_SCORE == 0.1  # 組長 10/07 同意

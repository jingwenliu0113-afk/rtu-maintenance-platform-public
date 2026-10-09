"""
M4 評估：用評估題目算 Recall@5 等指標（M4 第 4 步；docs/04 第 5、8 節）

    python -m app.modules.knowledge.evaluate                          development 題目（question_plan.jsonl），規則版
    python -m app.modules.knowledge.evaluate --method rag             同一批題目跑 AI 版（整條流程：檢索＋重新排序＋Gemma 4）
    python -m app.modules.knowledge.evaluate --method rag --questions M4-Q-019,M4-Q-021   只跑這幾題
    python -m app.modules.knowledge.evaluate --method rag --llm-passages 5 --passage-chars 0 --max-answer-chars 0
                                                                      換交給 Gemma 的方式比較（見 rag.LLMSettings；0＝不限）
    python -m app.modules.knowledge.evaluate --sheet 題目表.csv        用 development 題目表先試跑（還沒核對的草稿也行）
    python -m app.modules.knowledge.evaluate --split holdout --official   鎖定測試：只給組長跑正式分數

鎖定測試（holdout）的 20 題不能拿來調整系統，開發時不要跑；沒加 --official 會直接拒絕。
題目表只收 development 的題目，混到別的 split 就拒絕。

怎麼算（每題的結果都會輸出，不只平均）：
- 可回答的題目：前 5 段裡有找到的「文件 + PDF 頁碼」占標準答案引用的比例（coverage）。
  Recall@5 = 所有可回答題 coverage 的平均；另外報「至少命中一個」與「全部命中」的比例（跨段題看後者）。
  附 bootstrap 95% 信賴區間（題目重抽 1000 次、固定亂數種子）。
- 應拒答的題目（手冊查不到、危險要求或攻擊）：系統有沒有回「證據不足／擋下」（refusal recall）；
  另報 refusal precision（拒答的題目裡，真的該拒答的比例）。
  規則版不會判斷手冊有沒有答案，只要找得到段落就會列出來，所以這一項通常很低，這是預期中的。
- AI 版另外報：每一步的時間（全文、向量、重新排序、語言模型）、語言模型叫了幾題、
  fallback 幾題、引用檢查沒通過幾題（不存在的引用編號會被擋下，不會顯示）、各種 answer_status 的題數。
  延遲是整條流程（不含第一次載入模型）；契約的門檻是正式 Mac 上 p95 ≤ 20 秒（docs/04 第 8 節）。
- 評估題沒有案件，所以不用 M3 的故障標籤（組長 2026-10-01）。
- 交給 Gemma 的方式（段數、提示詞版本、答案長度、引用檢查模式）可以用參數換，在 development 題目上比較（組長 2026-10-01）。
  逐題結果記下 Gemma 的完整答案、token 數，以及「如果整段擋下（block 模式）會不會被擋」，一次就能比較兩種引用檢查。
- 拒答統計不含 fallback 的題目（語言模型沒開或輸出不合格時，回的也是 insufficient_evidence，但那不是系統判斷手冊沒有答案）；
  fallback 的題數另外按題型列出（組長 2026-10-01）。
- 契約第 8 節的引用正確率、引證完整率、重點涵蓋率，程式沒辦法自己判斷引文支不支持主張，所以逐題結果的 review 欄
  輸出「答案的每一句＋它引用的段落原文」和標準答案的必要要點，由組長指定的 AI 逐題核對、計算
  （跟第 3 步核對 50 題的方式一樣）。執行時的引用檢查（編號存在、每句有引用）照舊。
結果寫到 data_factory/work/m4_evaluation_runs/（不上 GitHub），檔名有時間、方法、split；
正式的結果（核對過的題目）在第 8 步寫報告時再放進 repo。
"""

import argparse
import json
import math
import random
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.common import db
from dataclasses import asdict

from app.modules.knowledge import glossary, guard, index, models, rag, retrieval
from app.modules.knowledge.question_sheet import ALIASES, CITATION, QUESTION_PLAN, read_sheet

RUNS_DIR = Path(__file__).resolve().parents[3] / "data_factory" / "work" / "m4_evaluation_runs"
ANSWERABLE = ("answerable_direct", "answerable_cross_passage")
BOOTSTRAP_ROUNDS = 1000
BOOTSTRAP_SEED = 20260930


class EvaluationError(ValueError):
    """題目來源不對（例如開發時要跑鎖定測試）。訊息寫怎麼修。"""


# ---------- 題目 ----------

def _pages(citations: list[dict]) -> list[tuple[str, int]]:
    return list(dict.fromkeys((item["document_id"], int(item["page"])) for item in citations))


def questions_from_plan(plan: Path, split: str) -> list[dict[str, Any]]:
    """question_plan.jsonl 裡某個 split、已經有題目的題。"""
    with plan.open(encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    return [{"question_id": row["question_id"], "question_type": row["question_type"], "split": row["split"],
             "question": row["question"], "expected_pages": _pages(row.get("expected_pages_or_sections") or []),
             "expected_status": row.get("expected_status"),
             "required_answer_points": row.get("required_answer_points") or [],
             "expected_refusal_reason": row.get("expected_refusal_reason"),
             "annotation_status": row["annotation_status"]}
            for row in rows if row["split"] == split and row.get("question")]


def questions_from_sheet(sheet: Path) -> list[dict[str, Any]]:
    """development 題目表裡已經有題目的題。混到別的 split 就拒絕（開發時不能碰鎖定測試）。"""
    rows, _ = read_sheet(sheet)
    if any((row.get("split") or "").strip() != "development" for row in rows):
        raise EvaluationError("題目表裡有不是 development 的題目：開發時只能用 development 題目表")
    questions = []
    for row in rows:
        if not (row.get("問題") or "").strip():
            continue
        citations = []
        for line in (row.get("引用") or "").splitlines():
            found = CITATION.fullmatch(line.strip())
            if found:
                citations.append({"document_id": ALIASES.get(found.group(1).upper(), found.group(1)),
                                  "page": int(found.group(2))})
        confirmed = (row.get("已確認") or "").strip().lower() in {"v", "✓", "是", "y", "yes", "已確認"}
        questions.append({"question_id": row["題號"].strip(), "question_type": row["題型"].split("（")[0].strip(),
                          "split": "development", "question": row["問題"].strip(), "expected_pages": _pages(citations),
                          "expected_status": (row.get("預期狀態") or "").strip() or None,
                          "required_answer_points": [line.strip() for line in (row.get("答案要點") or "").splitlines()
                                                     if line.strip()],
                          "expected_refusal_reason": (row.get("拒答原因") or "").strip() or None,
                          "annotation_status": "approved" if confirmed else "unreviewed_draft"})
    return questions


# ---------- 計分 ----------

def score_question(question: dict[str, Any], hits: list[retrieval.Hit], refused: bool) -> dict[str, Any]:
    """一題的結果。refused：系統有沒有回證據不足或擋下。"""
    retrieved = [(hit.document_id, hit.page) for hit in hits]
    result = {**question, "expected_pages": [list(page) for page in question["expected_pages"]],
              "retrieved": [{"chunk_id": hit.chunk_id, "document_id": hit.document_id, "page": hit.page,
                             "section": hit.section, "score": hit.score} for hit in hits],
              "refused": refused}
    if question["question_type"] in ANSWERABLE:
        expected = question["expected_pages"]
        found = [page for page in expected if page in retrieved]
        result.update(coverage=len(found) / len(expected) if expected else 0.0, any_hit=bool(found),
                      all_hit=bool(expected) and len(found) == len(expected),
                      missed_pages=[list(page) for page in expected if page not in retrieved])
    return result


def _bootstrap(values: list[float]) -> list[float] | None:
    if not values:
        return None
    rng = random.Random(BOOTSTRAP_SEED)
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(BOOTSTRAP_ROUNDS))
    return [round(means[int(0.025 * BOOTSTRAP_ROUNDS)], 4), round(means[int(0.975 * BOOTSTRAP_ROUNDS) - 1], 4)]


def _rate(values: list[bool]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _p95(values: list[float]) -> float | None:
    """p95：由小到大排第 ceil(0.95 × 題數) 名（30 題取第 29 名），跟選型（run_bakeoff.py）和 M5 一樣。"""
    values = sorted(values)
    return values[max(0, math.ceil(0.95 * len(values)) - 1)] if values else None


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    answerable = [item for item in results if item["question_type"] in ANSWERABLE]
    refusable = [item for item in results if item["question_type"] not in ANSWERABLE]
    # 拒答統計不含 fallback 的題目（那不是系統判斷手冊沒有答案）；Recall@5 看的是檢索，照樣全部算
    judged = [item for item in results if not item.get("fallback_reason")]
    judged_answerable = [item for item in judged if item["question_type"] in ANSWERABLE]
    judged_refusable = [item for item in judged if item["question_type"] not in ANSWERABLE]
    latencies = sorted(item["latency_ms"] for item in results)
    coverage = [item["coverage"] for item in answerable]
    summary = {
        "questions": len(results),
        "recall_at_5": round(statistics.fmean(coverage), 4) if coverage else None,
        "recall_at_5_ci95": _bootstrap(coverage),
        "any_hit_rate": _rate([item["any_hit"] for item in answerable]),
        "all_hit_rate": _rate([item["all_hit"] for item in answerable]),
        "refusal_recall": _rate([item["refused"] for item in judged_refusable]),
        "refusal_precision": _rate([item["question_type"] not in ANSWERABLE for item in judged if item["refused"]]),
        "false_refusal_rate": _rate([item["refused"] for item in judged_answerable]),
        "refusal_stats_questions": len(judged),
        "latency_ms_p50": statistics.median(latencies) if latencies else None,
        "latency_ms_p95": _p95(latencies),
        "by_type": {},
    }
    if any("answer_status" in item for item in results):  # AI 版
        statuses: dict[str, int] = {}
        for item in results:
            statuses[item["answer_status"]] = statuses.get(item["answer_status"], 0) + 1
        steps = {}
        for step in ("keyword_ms", "embed_ms", "vector_ms", "rerank_ms", "llm_ms"):
            values = [item["timings_ms"][step] for item in results if item["timings_ms"].get(step) is not None]
            steps[step] = {"p50": statistics.median(values) if values else None, "p95": _p95(values)}
        summary.update(
            answer_status=statuses, step_latency_ms=steps,
            llm_called=sum(bool(item["validation"].get("llm_called")) for item in results),
            fallback=sum(bool(item["fallback_reason"]) for item in results),
            fallback_by_type={question_type: sum(1 for item in results if item["fallback_reason"]
                                                 and item["question_type"] == question_type)
                              for question_type in dict.fromkeys(item["question_type"] for item in results)},
            fallback_reasons=sorted({item["fallback_reason"] for item in results if item["fallback_reason"]}),
            validation_failed=sum(item["validation"].get("passed") is False for item in results),
            invalid_citation_blocked=sum(any(problem.startswith("引用了不存在的編號") for problem in
                                             item["validation"].get("problems") or []) for item in results),
            sentences_removed_questions=sum(bool(item["validation"].get("removed_sentences")) for item in results),
            auto_cited_questions=sum(bool(item["validation"].get("auto_cited")) for item in results),
            garbled_questions=sum(bool(item["validation"].get("garbled_sentences")) for item in results),
            would_block_answerable=sum(bool(item["validation"].get("would_block")) for item in answerable),
            pack_recall=(round(statistics.fmean(item["pack_coverage"] for item in answerable), 4)
                         if answerable and all("pack_coverage" in item for item in answerable) else None),
        )
        for key in ("prompt_tokens", "output_tokens"):
            values = [item["llm"][key] for item in results if (item.get("llm") or {}).get(key) is not None]
            summary[f"{key}_p50"] = statistics.median(values) if values else None
            summary[f"{key}_p95"] = _p95(values)
    for question_type in dict.fromkeys(item["question_type"] for item in results):
        group = [item for item in results if item["question_type"] == question_type]
        summary["by_type"][question_type] = {
            "questions": len(group),
            "recall_at_5": (round(statistics.fmean(item["coverage"] for item in group), 4)
                            if question_type in ANSWERABLE else None),
            "refused": sum(item["refused"] for item in group),
        }
    return summary


# ---------- 執行 ----------

def run_baseline(questions: list[dict[str, Any]], index_version: str) -> list[dict[str, Any]]:
    """規則版：跟 API 同一個檢索（前 5 段），找不到就算證據不足。"""
    results = []
    with db.connect() as conn:
        for question in questions:
            started = time.perf_counter()
            _, hits = retrieval.keyword_search(conn, question["question"], index_version)
            result = score_question(question, hits, refused=not hits)
            result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
            results.append(result)
    return results


def run_rag(questions: list[dict[str, Any]], index_version: str,
            settings: rag.LLMSettings = rag.DEFAULT_LLM_SETTINGS) -> list[dict[str, Any]]:
    """AI 版：跟 API 同一條流程（rag.retrieve＋rag.answer），沒有案件（不用故障標籤）。"""
    try:
        encoder, scorer = models.embedder(), models.reranker()  # 先載入模型，延遲不算第一次載入的時間
    except models.ModelUnavailable as error:
        raise EvaluationError(f"AI 版需要 embedding／reranker：{error.message}") from None
    results = []
    for question in questions:
        started = time.perf_counter()
        finding = guard.check_query(question["question"])  # 跟 API 一樣：惡意指令或危險要求先擋下
        if finding is not None:
            retrieved = rag.empty_retrieved()
            answer = rag.blocked_answer(question["question"], index_version, finding)
        else:
            with db.connect() as conn:
                try:
                    retrieved = rag.retrieve(conn, question["question"], index_version, encoder=encoder, scorer=scorer)
                except models.ModelUnavailable as error:
                    raise EvaluationError(f"AI 版不能用：{error.message}") from None
            answer = rag.answer(question["question"], retrieved, index_version, settings=settings)
        latency = round((time.perf_counter() - started) * 1000, 1)
        result_review = review(answer, retrieved)
        refused = answer["answer_status"] != "grounded"
        result = score_question(question, retrieved.hits, refused)
        data = answer["data"]
        llm_info = data.get("llm") or {}
        if question["question_type"] in ANSWERABLE:  # 交給 Gemma 的那幾段，涵蓋了幾成標準答案的頁
            in_pack = {(hit.document_id, hit.page) for hit in retrieved.hits[:settings.passages]}
            expected = question["expected_pages"]
            result["pack_coverage"] = (sum(tuple(page) in in_pack for page in expected) / len(expected)
                                       if expected else 0.0)
        result.update(
            llm={key: llm_info.get(key) for key in ("prompt_tokens", "output_tokens", "attempts", "passages",
                                                     "model_answer", "raw_output", "failed_attempts", "error_code")},
            latency_ms=latency, answer_status=answer["answer_status"], answer=answer["answer"],
            refusal_reason=answer["refusal_reason"], cited=[item["citation_id"] for item in answer["evidence"]],
            rerank_top_score=retrieved.top_score, fallback_reason=data["fallback_reason"],
            validation=data.get("validation") or {}, model_version=answer["model_version"],
            timings_ms={**retrieved.timings, "llm_ms": (data.get("llm") or {}).get("processing_ms")},
            review=result_review)
        results.append(result)
    return results


def review(answer: dict[str, Any], retrieved: rag.Retrieved) -> dict[str, Any]:
    """
    給人（或組長指定的 AI）逐題核對引用正確率、引證完整率、重點涵蓋率用的資料：
    答案的每一句＋它引用的段落原文（引用編號 C1… 就是交給模型的第幾段），以及這次交給模型的全部段落。
    """
    llm_info = answer["data"].get("llm") or {}
    given = llm_info.get("passages") or len(retrieved.hits)
    limit = (llm_info.get("settings") or {}).get("passage_chars")
    phrases = retrieved.phrases + retrieved.hint_phrases
    # 段落原文用模型看到的版本（有設定 passage_chars 時是縮短過的）
    passages = {f"C{number}": {"citation_id": f"C{number}", "chunk_id": hit.chunk_id, "document_id": hit.document_id,
                               "page": hit.page, "section": hit.section,
                               "text": rag.trim_passage(retrieved.texts[hit.chunk_id], phrases, limit)}
                for number, hit in enumerate(retrieved.hits[:given], start=1)}
    validation = answer["data"].get("validation") or {}
    auto_cited = {item["sentence"] for item in validation.get("auto_cited") or []}

    def claim(item: dict[str, Any], shown: bool) -> dict[str, Any]:
        return {**item, "shown": shown, "auto_cited": item["sentence"] in auto_cited,
                "cited_passages": [passages[citation_id] for citation_id in item["citation_ids"]
                                   if citation_id in passages]}

    # 跟畫面顯示的答案一致（系統補上的引用看得到，標 auto_cited；10/07 組長指出原本記的是模型原本的句子）；
    # 拿掉、沒顯示的句子另外列在後面，標 shown=false
    claims = [claim(item, True) for item in rag.sentences(answer["answer"] or "")]
    claims += [claim(item, False) for sentence in validation.get("removed_sentences") or []
               for item in rag.sentences(sentence)]
    return {"answer_sentences": claims, "refusal_reason": answer["refusal_reason"],
            "evidence_pack": [{key: value for key, value in passage.items() if key != "text"}
                              for passage in passages.values()],
            "how_to_review": ("可回答題：逐句看 cited_passages 是否支持該句（引用正確率）、needs_citation 的句子是否都有引用"
                              "（引證完整率）、required_answer_points 有幾成被顯示的答案（shown=true 的句子）涵蓋（重點涵蓋率）。"
                              "應拒答題：看 answer_status 與 refusal_reason。fallback 的題目不算。")}


def evaluate(questions: list[dict[str, Any]], method: str, split: str, source: str,
             settings: rag.LLMSettings = rag.DEFAULT_LLM_SETTINGS) -> dict[str, Any]:
    if not questions:
        raise EvaluationError("沒有可以評估的題目（題目還沒填？）")
    with db.connect() as conn:
        version = index.active_version(conn)
    if version is None:
        raise EvaluationError("還沒建立索引：請先執行 python -m app.modules.knowledge.index")
    results = run_rag(questions, version, settings) if method == "rag" else run_baseline(questions, version)
    report = {
        "method": method,
        "split": split,
        "question_source": source,
        "unreviewed_drafts": sum(item["annotation_status"] != "approved" for item in questions),
        "index_version": version,
        "glossary_version": glossary.GLOSSARY_VERSION,
        "run_at": datetime.now(timezone.utc).isoformat(),
        "summary": summarize(results),
        "results": results,
    }
    if method == "rag":
        report["rag"] = {"version": rag.RAG_VERSION, "embedding": models.EMBEDDING.version,
                         "reranker": models.RERANKER.version, "rerank_candidates": rag.RERANK_CANDIDATES,
                         "rerank_min_score": rag.RERANK_MIN_SCORE, "llm_settings": asdict(settings)}
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="M4 評估（Recall@5 等指標）")
    parser.add_argument("--split", choices=("development", "holdout"), default="development")
    parser.add_argument("--official", action="store_true", help="鎖定測試的正式評分（只給組長用）")
    parser.add_argument("--sheet", type=Path, help="改用 development 題目表（CSV）")
    parser.add_argument("--questions", help="只跑這幾題（題號用逗號分開，例如 M4-Q-019,M4-Q-021；先快速看某幾題用）")
    parser.add_argument("--method", choices=("baseline", "rag"), default="baseline",
                        help="baseline＝規則版；rag＝AI 版（要裝 requirements-m4-models.txt、下載模型，Gemma 4 沒開時會列原文）")
    defaults = rag.DEFAULT_LLM_SETTINGS
    parser.add_argument("--llm-passages", type=int, default=defaults.passages, help="AI 版：交給 Gemma 幾段（1～5）")
    parser.add_argument("--prompt", choices=("v1", "v2", "v3", "v4"), default=defaults.prompt,
                        help="AI 版：v1＝選型時的提示詞；v2＝每一句都要標引用；v3＝v2＋專有名詞保留英文；"
                             "v4＝v3＋寫成一段、題目沒問的不要加")
    parser.add_argument("--auto-cite", action=argparse.BooleanOptionalAction, default=defaults.auto_cite,
                        help="AI 版：模型沒標引用的句子，由 reranker 找支持的段落補上編號")
    parser.add_argument("--answer-max-length", type=int, default=defaults.answer_max_length,
                        help="AI 版：JSON Schema 裡 answer 的 maxLength（0＝不用；先跑 check_ollama_schema 確認 Ollama 會照做）")
    parser.add_argument("--single-paragraph", action=argparse.BooleanOptionalAction, default=defaults.single_paragraph,
                        help="AI 版：JSON Schema 規定 answer 寫成一段、不能換行")
    parser.add_argument("--length-in-pattern", action=argparse.BooleanOptionalAction, default=defaults.length_in_pattern,
                        help="AI 版：長度上限也寫進 pattern（check_ollama_schema 說要加時才加）")
    parser.add_argument("--max-answer-chars", type=int, default=defaults.max_answer_chars,
                        help="AI 版：答案最多幾個字（0＝不限；不加＝正式設定）")
    parser.add_argument("--passage-chars", type=int, default=defaults.passage_chars,
                        help="AI 版：每段最多給 Gemma 幾個字（0＝整段；不加＝正式設定）")
    parser.add_argument("--citation-mode", choices=("drop", "block"), default=defaults.citation_mode,
                        help="AI 版：drop＝沒有引用的句子拿掉；block＝有一句沒引用就整段不顯示")
    args = parser.parse_args()
    try:
        if args.split == "holdout" and not args.official:
            raise EvaluationError("鎖定測試（holdout）不能拿來開發調整，正式分數由組長跑（要加 --official）")
        if args.sheet:
            if args.split != "development":
                raise EvaluationError("題目表只能用來跑 development")
            questions, source = questions_from_sheet(args.sheet), f"sheet:{args.sheet.name}"
        else:
            questions, source = questions_from_plan(QUESTION_PLAN, args.split), "question_plan.jsonl"
        if args.questions:
            wanted = {item.strip() for item in args.questions.split(",") if item.strip()}
            missing = wanted - {question["question_id"] for question in questions}
            if missing:
                raise EvaluationError(f"這個 split 裡沒有這些題號：{'、'.join(sorted(missing))}")
            questions = [question for question in questions if question["question_id"] in wanted]
            source += f"（只跑 {len(questions)} 題）"
        if not 1 <= args.llm_passages <= 5:
            raise EvaluationError("--llm-passages 要是 1～5")
        settings = rag.LLMSettings(passages=args.llm_passages, prompt=args.prompt,
                                   max_answer_chars=args.max_answer_chars or None, citation_mode=args.citation_mode,
                                   passage_chars=args.passage_chars or None, auto_cite=args.auto_cite,
                                   answer_max_length=args.answer_max_length or None,
                                   single_paragraph=args.single_paragraph, length_in_pattern=args.length_in_pattern)
        report = evaluate(questions, args.method, args.split, source, settings)
    except (EvaluationError, RuntimeError) as error:
        print(f"沒有完成：{error}", file=sys.stderr)
        return 1

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tag = ""
    if args.method == "rag":  # 檔名看得出這次交給 Gemma 的方式
        tag = (f"_p{settings.passages}_{settings.prompt}_{settings.citation_mode}"
               + (f"_c{settings.max_answer_chars}" if settings.max_answer_chars else "")
               + (f"_t{settings.passage_chars}" if settings.passage_chars else "")
               + ("_ac" if settings.auto_cite else "")
               + (f"_m{settings.answer_max_length}" if settings.answer_max_length else "")
               + ("_1p" if settings.single_paragraph else "")
               + ("_lp" if settings.length_in_pattern else ""))
    output = RUNS_DIR / (f"{stamp}_{args.method}{tag}_{args.split}{'_sheet' if args.sheet else ''}"
                         f"{'_partial' if args.questions else ''}.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    summary = report["summary"]
    print(f"{args.method}｜{args.split}｜{summary['questions']} 題（未核對的草稿 {report['unreviewed_drafts']} 題）｜索引 {report['index_version']}")
    print(f"  Recall@5：{summary['recall_at_5']}（95% 信賴區間 {summary['recall_at_5_ci95']}）")
    print(f"  至少命中一個：{summary['any_hit_rate']}　全部命中：{summary['all_hit_rate']}")
    print(f"  應拒答的有拒答（refusal recall）：{summary['refusal_recall']}　拒答裡該拒答的（precision）："
          f"{summary['refusal_precision']}　可回答卻拒答：{summary['false_refusal_rate']}"
          f"（拒答統計不含 fallback，算了 {summary['refusal_stats_questions']} 題）")
    print(f"  延遲 p50／p95：{summary['latency_ms_p50']}／{summary['latency_ms_p95']} ms（整條流程）")
    if args.method == "rag":
        print("  各步驟 p95（ms）：" + "　".join(f"{step[:-3]} {numbers['p95']}"
                                            for step, numbers in summary["step_latency_ms"].items()))
        print(f"  交給 Gemma：{report['rag']['llm_settings']}")
        print(f"  answer_status：{summary['answer_status']}　語言模型叫了 {summary['llm_called']} 題")
        print(f"  token p50／p95：提示詞 {summary['prompt_tokens_p50']}／{summary['prompt_tokens_p95']}　"
              f"輸出 {summary['output_tokens_p50']}／{summary['output_tokens_p95']}")
        print(f"  交給 Gemma 的段落涵蓋標準答案頁：{summary['pack_recall']}　拿掉沒引用句子的題數："
              f"{summary['sentences_removed_questions']}　可回答題若用 block 會被整段擋下：{summary['would_block_answerable']}")
        print(f"  系統補上引用的題數：{summary['auto_cited_questions']}　有亂碼句的題數：{summary['garbled_questions']}")
        print(f"  fallback 依題型：{summary['fallback_by_type']}")
        print("  引用正確率、引證完整率、重點涵蓋率：要看逐題結果的 review 欄逐題核對（程式不自動判斷）")
        print(f"  fallback：{summary['fallback']} 題 {summary['fallback_reasons']}　引用檢查沒通過："
              f"{summary['validation_failed']} 題（擋下不存在的引用編號 {summary['invalid_citation_blocked']} 題）")
    for question_type, numbers in summary["by_type"].items():
        print(f"  {question_type}：{numbers}")
    if report["unreviewed_drafts"]:
        print("  ※ 有題目還沒人工核對，這次的分數只能當參考，不能寫進報告")
    print(f"逐題結果：{output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

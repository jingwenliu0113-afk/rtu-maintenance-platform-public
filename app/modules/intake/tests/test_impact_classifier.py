"""
M1 第 6 步 B：機器學習判斷影響程度（experiments/impact_classifier.py；docs/01 第 7.2 節第 7 點）。

用自己做的小資料，不讀真的 cases.jsonl，也不需要資料庫。
    pytest app/modules/intake/tests/test_impact_classifier.py -q
"""

from pathlib import Path

import pytest
from data_factory.common import write_jsonl

from app.modules.intake.experiments import impact_classifier as ic
from app.modules.intake.tests.test_review_sheet import make_case

INTAKE = Path(__file__).resolve().parents[1]

# 小資料：三種等級各 4 筆，用很明顯的說法（測的是流程，不是準確率）
TEXTS = ["整層都停了", "整層停擺", "產線停了不能生產", "全部停工",
         "大家很悶但還能做事", "多人覺得很熱", "好幾個區域都很悶", "辦公區多人不舒服",
         "還好影響不大", "只有我覺得有點熱", "影響很小", "還能正常用"]
LABELS = ["high"] * 4 + ["medium"] * 4 + ["low"] * 4


def case(case_id: str, split: str, approved: bool = True, conversation: list[dict] | None = None,
         impact: str | None = "low", missing: tuple[str, ...] = ()) -> dict:
    row = make_case(case_id, split)
    row["manual_review"]["status"] = "approved" if approved else "pending"
    if conversation is not None:
        row["generation"]["conversation"] = conversation
    row["ground_truth"]["fields"]["impact_level"] = impact
    row["ground_truth"]["missing_fields"] = list(missing)
    return row


# ---------- 資料：只用 development＋validation 已確認的，只用報修人的話 ----------

def test_reads_only_reviewed_development_and_validation(tmp_path):
    path = tmp_path / "cases.jsonl"
    write_jsonl(path, [case("M1-001", "development"), case("M1-002", "validation"),
                       case("M1-003", "selection_pool"), case("M1-004", "holdout"),
                       case("M1-005", "development", approved=False)])
    assert [c["evaluation_case_id"] for c in ic.load(path)] == ["M1-001", "M1-002"]


def test_uses_only_the_reporters_sentences_normalized():
    row = case("M1-001", "development", conversation=[
        {"role": "reporter", "text": "ＲＴＵ－０３ 不冷"},
        {"role": "assistant", "text": "客服自己說影響很大"},
        {"role": "reporter", "text": "整層 都很悶"},
    ])
    text = ic.reporter_text(row)
    assert "客服" not in text and "影響很大" not in text
    assert text == "rtu-03不冷整層都很悶", "照順序接起來，再用 textnorm.normalize 正規化（半形、小寫、拿掉空白）"


def test_missing_impact_counts_as_unknown():
    assert ic.truth_label(case("M1-001", "development", impact=None, missing=("impact_level",))) == "unknown"
    assert ic.truth_label(case("M1-002", "development", impact="high")) == "high"


# ---------- 模型：參數寫死、留一交叉驗證 ----------

def test_same_data_gives_the_same_predictions():
    first = ic.loo_predict(ic.make_model(), TEXTS, LABELS)
    again = ic.loo_predict(ic.make_model(), TEXTS, LABELS)
    assert first == again
    assert len(first) == len(TEXTS) and set(first) <= set(LABELS)


def test_vocabulary_comes_only_from_the_training_fold():
    """向量化放在 Pipeline 裡：拿第 1 筆當測試的那一輪，字典裡不會有只出現在第 1 筆的字。"""
    texts = ["龘整層都停了"] + TEXTS[1:]
    vocabularies = ic.fold_vocabularies(texts, LABELS)
    assert len(vocabularies) == len(texts), "留一交叉驗證：每一筆輪一次"
    assert not any("龘" in term for term in vocabularies[0])
    assert any("龘" in term for term in vocabularies[1]), "其他輪有看過第 1 筆，字典裡才會有"


def test_most_frequent_baseline_always_guesses_the_biggest_class():
    labels = ["low"] * 5 + ["high"] * 3 + ["medium"] * 4
    assert set(ic.loo_predict(ic.make_baseline(), TEXTS, labels)) <= {"low", "medium"}
    # 留一：拿掉一筆 low 之後 low 還是最多（4 對 4 時 scikit-learn 取排序最前面的 low）
    assert ic.loo_predict(ic.make_baseline(), TEXTS, labels)[0] == "low"


# ---------- 評分：跟 evaluate.FieldScore 同一套算法 ----------

def test_scores_follow_the_shared_field_rules():
    cases = [case("A", "development", impact="high"),
             case("B", "development", impact="low"),
             case("C", "development", impact="unknown", missing=("impact_level",)),
             case("D", "development", impact="unknown", missing=("impact_level",))]
    predicted = ["high", "medium", None, "low"]
    result = ic.score(cases, predicted)
    # F1：A 對（TP）；B 錯（FP＋FN）；C 答案列缺漏、留空算對；D 答案列缺漏卻填了 low（FP）
    assert result["field_f1"] == pytest.approx(2 * (1 / 3) * (1 / 2) / (1 / 3 + 1 / 2))
    assert result["accuracy"] == pytest.approx(2 / 4), "沒填當成 unknown：A、C 對"
    assert result["unknown_filled_rate"] == pytest.approx(1 / 2), "答案是 unknown 的 2 筆裡，D 硬填了等級"
    assert result["recall"]["high"] == 1.0 and result["recall"]["low"] == 0.0
    assert result["recall"]["unknown"] == pytest.approx(1 / 2)
    assert result["confusion"]["unknown"]["low"] == 1 and result["confusion"]["low"]["medium"] == 1


def test_scores_are_also_split_by_development_and_validation():
    """規則是看著 development 寫的：結果檔要分開列，報告才能照實寫「沒看過的資料上」的分數。"""
    cases = [case("A", "development", impact="high"), case("B", "validation", impact="low"),
             case("C", "validation", impact="high")]
    by_split = ic.score_by_split(cases, {"rule": ["high", "low", "low"], "gemma": None})
    assert set(by_split) == {"development", "validation"}
    assert by_split["development"]["cases"] == 1 and by_split["validation"]["cases"] == 2
    assert by_split["development"]["rule"]["accuracy"] == 1.0
    assert by_split["validation"]["rule"]["accuracy"] == 0.5
    assert by_split["validation"]["gemma"] is None


def test_gemma_prediction_is_read_from_its_errors():
    """Gemma 的結果檔只記錯的欄位：errors 裡沒有 impact_level 就是答對。"""
    cases = [case("A", "development", impact="high"),
             case("B", "validation", impact="low"),
             case("C", "development", impact="unknown", missing=("impact_level",))]
    ai_result = {"per_case": [
        {"case_id": "A", "errors": [{"field": "asset_id", "expected": "RTU-01", "got": None}]},
        {"case_id": "B", "errors": [{"field": "impact_level", "expected": "low", "got": "medium"}]},
        {"case_id": "C", "errors": []},
    ]}
    assert ic.gemma_predictions(ai_result, cases) == ["high", "medium", None]


def test_gemma_result_must_cover_the_same_cases():
    with pytest.raises(ValueError):
        ic.gemma_predictions({"per_case": [{"case_id": "A", "errors": []}]},
                             [case("A", "development"), case("B", "development")])


# ---------- 正式流程不能用這個模型（tasks/M1 第 6 步注意事項） ----------

@pytest.mark.parametrize("name", ["router.py", "pages.py"])
def test_official_api_and_pages_do_not_use_the_classifier(name):
    assert "impact_classifier" not in (INTAKE / name).read_text(encoding="utf-8")
